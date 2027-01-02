"""Tests for client-side export transport, hydration, and identity checks."""

import hashlib
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from psynet.export.client import (
    AssetTransferPlan,
    DashboardEndpoint,
    TransferError,
    choose_transport,
    extract_archive,
    fetch_preflight,
    hydrate_assets,
    plan_asset_transfer,
    private_staging,
    publish_export,
)
from psynet.export.identity import (
    ProjectIdentity,
    ProjectMismatch,
    confirm_project_identity,
    describe_identity_problems,
    identity_changed,
)
from psynet.utils import working_directory

_ISOLATED_DIR = Path(__file__).resolve().parent
if str(_ISOLATED_DIR) not in sys.path:
    sys.path.insert(0, str(_ISOLATED_DIR))
from export_test_helpers import (  # noqa: E402
    rsync_files_from_double,
    write_asset_manifest,
    write_remote_folder,
    write_remote_object,
    write_zip_with_duplicate_member,
)


@pytest.fixture()
def cache_root(tmp_path):
    return tmp_path / "cache"


def _write_remote_object(root: Path, payload: bytes) -> str:
    return write_remote_object(root, payload)


def _write_remote_folder(root: Path, files: dict[str, bytes]) -> str:
    return write_remote_folder(root, files)


def _rsync_double(remote_root: Path, calls: list):
    return rsync_files_from_double(remote_root, calls)


def _write_asset_manifest(export_dir: Path, rows: list[dict]) -> None:
    write_asset_manifest(export_dir, rows)


###############
#  transport  #
###############


def test_incremental_transfer_is_used_only_when_the_deployment_supports_it():
    eligible = ProjectIdentity(incremental_asset_modes=("none", "collected"))
    s3_backed = ProjectIdentity(incremental_asset_modes=("none",))

    assert (
        choose_transport(eligible, assets="collected", over_ssh=True) == "incremental"
    )
    assert choose_transport(s3_backed, assets="collected", over_ssh=True) == "archive"
    # No SSH access uses the complete archive.
    assert choose_transport(eligible, assets="collected", over_ssh=False) == "archive"
    with pytest.raises(TransferError, match="earlier version of PsyNet"):
        choose_transport(None, assets="collected", over_ssh=True)
    # --assets none never needs asset bytes, so the core snapshot suffices.
    assert choose_transport(s3_backed, assets="none", over_ssh=True) == "incremental"


def test_explicit_incremental_request_reports_an_unsupported_selection():
    identity = ProjectIdentity(incremental_asset_modes=("none",))

    assert (
        choose_transport(
            identity, assets="collected", over_ssh=True, requested="archive"
        )
        == "archive"
    )
    with pytest.raises(TransferError):
        choose_transport(
            identity, assets="collected", over_ssh=True, requested="incremental"
        )


def test_fetch_preflight_rejects_a_deployment_without_the_endpoint(monkeypatch):
    class _Missing:
        status_code = 404
        reason = "Not Found"

    monkeypatch.setattr("requests.get", lambda *args, **kwargs: _Missing())
    endpoint = DashboardEndpoint("https://example.test", ("admin", "secret"))

    with pytest.raises(TransferError, match="earlier version of PsyNet"):
        fetch_preflight(endpoint)


def test_fetch_preflight_reports_a_refused_login(monkeypatch):
    class _LoginPage:
        status_code = 200
        url = "https://example.test/dashboard/login?next=%2Fdashboard%2Fexport"

    monkeypatch.setattr("requests.get", lambda *args, **kwargs: _LoginPage())
    endpoint = DashboardEndpoint("https://example.test", ("admin", "wrong"))

    with pytest.raises(TransferError, match="did not accept the login"):
        fetch_preflight(endpoint)


def test_fetch_preflight_rejects_an_unreachable_endpoint(monkeypatch):
    import requests

    def raise_timeout(*args, **kwargs):
        raise requests.Timeout("timed out")

    monkeypatch.setattr("requests.get", raise_timeout)
    endpoint = DashboardEndpoint("https://example.test", ("admin", "secret"))

    with pytest.raises(TransferError, match="Could not reach"):
        fetch_preflight(endpoint)


def test_asset_plan_excludes_assets_rsync_cannot_supply(tmp_path):
    _write_asset_manifest(
        tmp_path,
        [
            {
                "id": 1,
                "type": "psynet.asset.FileAsset",
                "export_path": "a.wav",
                "sha256_contents": "a" * 64,
                "storage": "LocalStorage",
            },
            {
                "id": 2,
                "type": "psynet.asset.FileAsset",
                "export_path": "b.wav",
                "sha256_contents": "b" * 64,
                "storage": "S3Storage",
            },
        ],
    )

    plan = plan_asset_transfer(str(tmp_path))

    assert plan.digests == ["a" * 64]
    assert [row["id"] for row in plan.ineligible] == ["2"]
    assert not plan.eligible


def test_asset_plan_requires_the_incremental_manifest(tmp_path):
    with pytest.raises(TransferError, match="assets/manifest.csv"):
        plan_asset_transfer(str(tmp_path))


def test_hydration_reports_a_failed_rsync_as_a_transfer_error(
    tmp_path, cache_root, monkeypatch
):
    """A failed rsync must be recoverable, so the caller can fall back."""
    remote = tmp_path / "remote"
    digest = _write_remote_object(remote, b"recording-bytes")

    def run(cmd, check=False, **kwargs):
        # Exit 23 is what rsync returns when it cannot read some source files,
        # for example an asset folder the SSH user has no permission on.
        raise subprocess.CalledProcessError(23, cmd)

    monkeypatch.setattr("psynet.export.ssh_rsync.subprocess.run", run)

    export_dir = tmp_path / "export"
    _write_asset_manifest(
        export_dir,
        [
            {
                "id": 1,
                "type": "psynet.asset.FileAsset",
                "export_path": "a.wav",
                "sha256_contents": digest,
                "storage": "LocalStorage",
            }
        ],
    )

    with pytest.raises(TransferError, match="exit code 23"):
        hydrate_assets(
            str(export_dir),
            plan_asset_transfer(str(export_dir)),
            rsync_source=str(remote),
            cache_root=cache_root,
        )


def test_hydration_fetches_missing_objects_once_and_reuses_the_cache(
    tmp_path, cache_root, monkeypatch
):
    remote = tmp_path / "remote"
    file_digest = _write_remote_object(remote, b"recording-bytes")
    folder_digest = _write_remote_folder(remote, {"part.txt": b"folder-bytes"})

    calls = []
    monkeypatch.setattr(
        "psynet.export.ssh_rsync.subprocess.run", _rsync_double(remote, calls)
    )

    def build_export(name):
        export_dir = tmp_path / name
        _write_asset_manifest(
            export_dir,
            [
                {
                    "id": 1,
                    "type": "psynet.asset.FileAsset",
                    "export_path": "module/a.wav",
                    "sha256_contents": file_digest,
                    "storage": "LocalStorage",
                },
                {
                    "id": 2,
                    "type": "psynet.asset.FileAsset",
                    "export_path": "module/folder",
                    "sha256_contents": folder_digest,
                    "is_folder": "True",
                    "storage": "LocalStorage",
                },
            ],
        )
        return export_dir

    cold = build_export("cold")
    assert (
        hydrate_assets(
            str(cold),
            plan_asset_transfer(str(cold)),
            rsync_source=str(remote),
            cache_root=cache_root,
        )
        == 2
    )
    assert (cold / "assets" / "module" / "a.wav").read_bytes() == b"recording-bytes"
    assert (
        cold / "assets" / "module" / "folder" / "part.txt"
    ).read_bytes() == b"folder-bytes"
    assert len(calls) == 1

    warm = build_export("warm")
    assert (
        hydrate_assets(
            str(warm),
            plan_asset_transfer(str(warm)),
            rsync_source=str(remote),
            cache_root=cache_root,
        )
        == 2
    )
    # A warm cache transfers nothing.
    assert len(calls) == 1


def test_hydration_fails_when_transferred_bytes_do_not_match_their_digest(
    tmp_path, cache_root, monkeypatch
):
    remote = tmp_path / "remote"
    claimed_digest = hashlib.sha256(b"expected").hexdigest()
    dest = remote / "objects" / "sha256" / claimed_digest
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"tampered")

    monkeypatch.setattr(
        "psynet.export.ssh_rsync.subprocess.run", _rsync_double(remote, [])
    )
    export_dir = tmp_path / "export"
    _write_asset_manifest(
        export_dir,
        [
            {
                "id": 1,
                "type": "psynet.asset.FileAsset",
                "export_path": "a.wav",
                "sha256_contents": claimed_digest,
                "storage": "LocalStorage",
            }
        ],
    )

    with pytest.raises(TransferError, match="still missing"):
        hydrate_assets(
            str(export_dir),
            plan_asset_transfer(str(export_dir)),
            rsync_source=str(remote),
            cache_root=cache_root,
        )


def test_hydration_refuses_an_ineligible_plan(tmp_path):
    with pytest.raises(TransferError):
        hydrate_assets(
            str(tmp_path),
            AssetTransferPlan(rows=[], digests=[], ineligible=[{"id": 1}]),
            rsync_source="unused",
        )


################
#  publishing  #
################


def test_staging_is_private_and_always_deleted(tmp_path):
    with pytest.raises(KeyboardInterrupt):
        with private_staging(str(tmp_path / "data")) as staging:
            (private_folder,) = tmp_path.iterdir()
            assert private_folder.stat().st_mode & 0o777 == 0o700
            assert Path(staging).parent == private_folder
            read_only = Path(staging, "assets", "recordings")
            read_only.mkdir(parents=True)
            (read_only / "1.wav").touch()
            read_only.chmod(0o500)
            raise KeyboardInterrupt

    assert list(tmp_path.iterdir()) == []


def test_publishing_deletes_a_read_only_previous_export(tmp_path):
    staging = tmp_path / "staging"
    staging.mkdir()
    destination = tmp_path / "data"
    (destination / "database").mkdir(parents=True)
    (destination / "database" / "participant.csv").touch()
    (destination / "database").chmod(0o500)
    destination.chmod(0o500)

    publish_export(str(staging), str(destination), overwrite=True)

    assert list(tmp_path.iterdir()) == [destination]
    assert list(destination.iterdir()) == []


@pytest.fixture
def previous_export(tmp_path):
    """An export at ``data``, and a newer one to publish over it."""
    (tmp_path / "staging").mkdir()
    (tmp_path / "staging" / "manifest.json").write_text("new")
    database = tmp_path / "data" / "database"
    database.mkdir(parents=True)
    for name in ("a.csv", "b.csv", "c.csv"):
        (database / name).write_text("old")
    return tmp_path / "data"


def _fail_to_delete(name, error, times):
    """Patch ``os.unlink`` to raise ``error`` the first ``times`` times for ``name``."""
    unlink = os.unlink
    errors = [error] * times

    def fake_unlink(path, **kwargs):
        if os.path.basename(path) == name and errors:
            raise errors.pop()
        unlink(path, **kwargs)

    return patch("os.unlink", fake_unlink)


def test_a_file_that_cannot_be_deleted_is_reported_and_the_rest_deleted(
    tmp_path, caplog, previous_export
):
    with _fail_to_delete("b.csv", PermissionError, times=100):
        publish_export(str(tmp_path / "staging"), str(previous_export), overwrite=True)

    (displaced,) = tmp_path.glob(".data.superseded-*")
    assert [p.name for p in displaced.rglob("*.csv")] == ["b.csv"]
    assert f"Could not delete all of {displaced}" in caplog.text
    assert (previous_export / "manifest.json").read_text() == "new"


def test_files_that_vanish_while_being_deleted_are_ignored(
    tmp_path, caplog, previous_export
):
    # On exFAT drives, macOS deletes "._name" itself when "name" is deleted.
    unlink = os.unlink

    def unlink_twice(path, **kwargs):
        unlink(path, **kwargs)
        if str(path).endswith(".csv"):
            raise FileNotFoundError(path)

    with patch("os.unlink", unlink_twice):
        publish_export(str(tmp_path / "staging"), str(previous_export), overwrite=True)

    assert list(tmp_path.iterdir()) == [previous_export]
    assert "Could not delete" not in caplog.text


def test_interrupting_the_final_deletion_still_finishes_it(tmp_path, previous_export):
    with _fail_to_delete("b.csv", KeyboardInterrupt, times=1):
        with pytest.raises(KeyboardInterrupt):
            publish_export(
                str(tmp_path / "staging"), str(previous_export), overwrite=True
            )

    assert list(tmp_path.iterdir()) == [previous_export]
    assert (previous_export / "manifest.json").read_text() == "new"


@pytest.mark.parametrize(
    "before, same_group, after",
    [
        (0o750, True, 0o750),
        (0o750, False, 0o700),
        (0o755, False, 0o755),
        (0o705, False, 0o705),
    ],
)
def test_publishing_never_opens_an_export_to_another_group(
    tmp_path, previous_export, before, same_group, after
):
    staging = tmp_path / "staging"
    staging.chmod(0o755)
    group = staging.stat().st_gid
    if not same_group:
        others = {group + 1} if os.geteuid() == 0 else set(os.getgroups()) - {group}
        if not others:
            pytest.skip("Needs a second group.")
        group = min(others)
    os.chown(previous_export, -1, group)
    previous_export.chmod(before)

    publish_export(str(staging), str(previous_export), overwrite=True)

    assert previous_export.stat().st_mode & 0o777 == after


def test_publishing_replaces_the_destination_atomically(tmp_path):
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "manifest.json").write_text("new")
    destination = tmp_path / "exports" / "latest"
    destination.mkdir(parents=True, mode=0o700)
    (destination / "manifest.json").write_text("old")

    published = publish_export(str(staging), str(destination), overwrite=True)

    assert Path(published) == destination
    assert destination.stat().st_mode & 0o777 == 0o700
    assert (destination / "manifest.json").read_text() == "new"
    assert not staging.exists()
    assert list(tmp_path.joinpath("exports").iterdir()) == [destination]


def test_publishing_replaces_nothing_unless_asked_to(tmp_path):
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "manifest.json").write_text("new")
    folder = tmp_path / "thesis"
    folder.mkdir()
    (folder / "notes.txt").write_text("mine")
    file = tmp_path / "notes.txt"
    file.write_text("mine")

    for destination in (folder, file):
        with pytest.raises(TransferError, match="Could not publish"):
            publish_export(str(staging), str(destination))

    assert (folder / "notes.txt").read_text() == "mine"
    assert file.read_text() == "mine"
    assert (staging / "manifest.json").read_text() == "new"


def test_publishing_fills_an_empty_destination_folder(tmp_path):
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "manifest.json").write_text("new")
    destination = tmp_path / "empty"
    destination.mkdir(mode=0o700)
    (destination / ".DS_Store").touch()

    publish_export(str(staging), str(destination))

    assert (destination / "manifest.json").read_text() == "new"
    assert destination.stat().st_mode & 0o777 == 0o700


def test_publishing_uses_the_history_rotation_hook_when_provided(tmp_path):
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "manifest.json").write_text("new")
    destination = tmp_path / "latest"
    destination.mkdir()
    (destination / "manifest.json").write_text("old")
    archived = []

    def rotate(path):
        target = tmp_path / "history"
        Path(path).rename(target)
        archived.append(str(target))
        return str(target)

    publish_export(str(staging), str(destination), rotate_history=rotate)

    assert archived == [str(tmp_path / "history")]
    assert (tmp_path / "history" / "manifest.json").read_text() == "old"
    assert (destination / "manifest.json").read_text() == "new"


def test_publishing_restores_latest_when_interrupted(tmp_path):
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "manifest.json").write_text("new")
    destination = tmp_path / "latest"
    destination.mkdir()
    (destination / "manifest.json").write_text("old")
    history = tmp_path / "history"

    def rotate(path):
        Path(path).rename(history)
        return str(history)

    with patch("psynet.export.client.os.replace", side_effect=KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            publish_export(str(staging), str(destination), rotate_history=rotate)

    assert (destination / "manifest.json").read_text() == "old"
    assert not history.exists()
    assert (staging / "manifest.json").read_text() == "new"


def test_publishing_nothing_leaves_the_destination_untouched(tmp_path):
    destination = tmp_path / "latest"
    destination.mkdir()
    (destination / "manifest.json").write_text("old")

    with pytest.raises(TransferError):
        publish_export(str(tmp_path / "missing-staging"), str(destination))

    assert (destination / "manifest.json").read_text() == "old"


##############
#  identity  #
##############


def test_wrong_experiment_directory_blocks_before_any_transfer():
    local = ProjectIdentity(experiment_label="my-demo", export_format_version=1)
    remote = ProjectIdentity(experiment_label="other-demo", export_format_version=1)

    with pytest.raises(ProjectMismatch, match="wrong experiment folder"):
        confirm_project_identity(local, remote)


def test_unreadable_export_format_is_a_hard_error():
    local = ProjectIdentity(experiment_label="my-demo")
    remote = ProjectIdentity(experiment_label="my-demo", export_format_version=999)

    with pytest.raises(ProjectMismatch, match="Upgrade PsyNet"):
        confirm_project_identity(local, remote, allow_mismatch=True)


def test_out_of_sync_code_can_be_confirmed_or_overridden():
    local = ProjectIdentity(experiment_label="d", git_commit_sha="a" * 40)
    remote = ProjectIdentity(
        experiment_label="d", git_commit_sha="b" * 40, export_format_version=1
    )

    warnings = []
    confirm_project_identity(
        local, remote, confirm=lambda message: True, emit=warnings.append
    )
    assert any("runs code from Git commit" in message for message in warnings)

    with pytest.raises(ProjectMismatch, match="cancelled"):
        confirm_project_identity(
            local, remote, confirm=lambda message: False, emit=warnings.append
        )

    confirm_project_identity(local, remote, allow_mismatch=True, emit=warnings.append)


def test_commits_that_leave_the_directory_unchanged_are_not_a_mismatch(tmp_path):
    def git(*args):
        return subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@x", *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    (tmp_path / "experiment").mkdir()
    with working_directory(tmp_path):
        git("init", "--quiet")
        Path("experiment/experiment.py").write_text("v1")
        git("add", ".")
        git("commit", "--quiet", "-m", "deployed")
        deployed = git("rev-parse", "HEAD")
        Path("elsewhere.txt").write_text("unrelated")
        git("add", ".")
        git("commit", "--quiet", "-m", "elsewhere")
    with working_directory(tmp_path / "experiment"):
        local = ProjectIdentity(
            experiment_label="d", git_commit_sha=git("rev-parse", "HEAD")
        )
        remote = ProjectIdentity(experiment_label="d", git_commit_sha=deployed)
        assert describe_identity_problems(local, remote) == ([], [], [])

        Path("experiment.py").write_text("v2")
        git("commit", "--quiet", "-am", "changed")
        local = ProjectIdentity(
            experiment_label="d", git_commit_sha=git("rev-parse", "HEAD")
        )
        _, warnings, _ = describe_identity_problems(local, remote)
        assert "runs code from Git commit" in warnings[0]


def test_dirty_state_warnings_name_the_files():
    local = ProjectIdentity(
        experiment_label="d", git_dirty=True, git_dirty_paths=("experiment.py",)
    )
    remote = ProjectIdentity.from_dict(
        {
            "experiment_label": "d",
            "git_dirty": True,
            "git_dirty_paths": ["config.txt"],
            "export_format_version": 1,
        }
    )

    warnings = []
    confirm_project_identity(
        local, remote, confirm=lambda message: True, emit=warnings.append
    )
    assert any("uncommitted changes in:\n  config.txt" in m for m in warnings)
    assert any("uncommitted changes in:\n  experiment.py" in m for m in warnings)


def test_out_of_sync_code_fails_without_a_terminal(monkeypatch):
    local = ProjectIdentity(experiment_label="d", git_dirty=True)
    remote = ProjectIdentity(experiment_label="d", export_format_version=1)
    monkeypatch.setattr(
        "sys.stdin", type("NoTty", (), {"isatty": lambda self: False})()
    )

    with pytest.raises(ProjectMismatch, match="allow-project-mismatch"):
        confirm_project_identity(local, remote, emit=lambda message: None)


def test_out_of_sync_code_asks_in_a_terminal(monkeypatch):
    local = ProjectIdentity(experiment_label="d", git_dirty=True)
    remote = ProjectIdentity(experiment_label="d", export_format_version=1)
    monkeypatch.setattr("sys.stdin", type("Tty", (), {"isatty": lambda self: True})())
    questions = []
    monkeypatch.setattr(
        "psynet.command_line.user_confirms", lambda q: questions.append(q) or True
    )

    confirm_project_identity(local, remote, emit=lambda message: None)
    assert questions and "Export anyway?" in questions[0]


def test_matching_identity_requires_no_confirmation():
    identity = ProjectIdentity(
        experiment_label="d", git_commit_sha="a" * 40, export_format_version=1
    )

    def refuse(message):
        raise AssertionError("a matching identity must not prompt")

    confirm_project_identity(identity, identity, confirm=refuse, emit=refuse)


def test_publishing_keeps_the_previous_export_if_restore_also_fails(tmp_path):
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "manifest.json").write_text("new")
    destination = tmp_path / "latest"
    destination.mkdir()
    (destination / "manifest.json").write_text("old")

    def fail_replace(src, dst):
        raise OSError("publish failed")

    original_rename = Path.rename

    def fail_restore(self, target):
        if self.name.startswith(".latest.superseded"):
            raise OSError("restore failed")
        return original_rename(self, target)

    with (
        patch("psynet.export.client.os.replace", side_effect=fail_replace),
        patch.object(Path, "rename", fail_restore),
    ):
        with pytest.raises(TransferError, match="kept at") as exc:
            publish_export(str(staging), str(destination), overwrite=True)

    displaced = list(tmp_path.glob(".latest.superseded-*"))
    assert len(displaced) == 1
    assert (displaced[0] / "manifest.json").read_text() == "old"
    assert str(displaced[0]) in str(exc.value)
    # Publication never completed, so the incoming tree is still staging.
    assert (staging / "manifest.json").read_text() == "new"


def test_identity_changed_detects_a_post_preflight_mismatch():
    preflight = ProjectIdentity(
        experiment_label="demo", deployment_id="a", export_format_version=1
    )
    downloaded = ProjectIdentity(
        experiment_label="demo", deployment_id="b", export_format_version=1
    )
    assert identity_changed(preflight, downloaded)
    assert not identity_changed(preflight, preflight)


def test_identity_changed_detects_missing_downloaded_fields():
    preflight = ProjectIdentity(
        experiment_label="demo", deployment_id="a", export_format_version=1
    )

    assert identity_changed(preflight, ProjectIdentity())


def test_extract_archive_rejects_zip_slip(tmp_path):
    archive = tmp_path / "export.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr("manifest.json", '{"export_format_version": 1}')
        handle.writestr("../outside.txt", "nope")
    with pytest.raises(TransferError):
        extract_archive(str(archive), str(tmp_path / "staging"))
    assert not (tmp_path / "outside.txt").exists()


def test_extract_archive_rejects_mixed_layouts_before_unpack(tmp_path):
    archive = tmp_path / "export.zip"
    staging = tmp_path / "staging"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr("manifest.json", '{"export_format_version": 1}')
        handle.writestr("database/trial.csv", "id\n1\n")
        handle.writestr("data/participant.csv", "id\n2\n")
    with pytest.raises(TransferError, match="ambiguous layout"):
        extract_archive(str(archive), str(staging))
    assert not (staging / "database" / "trial.csv").exists()
    assert not (staging / "data" / "participant.csv").exists()


def test_extract_archive_rejects_duplicate_members_before_unpack(tmp_path):
    archive = tmp_path / "export.zip"
    staging = tmp_path / "staging"
    write_zip_with_duplicate_member(
        archive,
        [
            ("manifest.json", '{"export_format_version": 1}'),
            ("database/trial.csv", "id\n1\n"),
            ("database/trial.csv", "id\n2\n"),
        ],
    )
    with pytest.raises(TransferError, match="ambiguous layout"):
        extract_archive(str(archive), str(staging))
    assert not (staging / "database" / "trial.csv").exists()


def test_extract_archive_rejects_legacy_data_layout(tmp_path):
    archive = tmp_path / "export.zip"
    staging = tmp_path / "staging"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr("manifest.json", '{"export_format_version": 1}')
        handle.writestr("data/trial.csv", "id\n1\n")
    with pytest.raises(TransferError, match="under data/"):
        extract_archive(str(archive), str(staging))
    assert not (staging / "data" / "trial.csv").exists()


def test_hydration_rejects_an_escaping_export_path(tmp_path, cache_root):
    digest = write_remote_object(tmp_path / "remote", b"bytes")
    export_dir = tmp_path / "export"
    write_asset_manifest(
        export_dir,
        [
            {
                "id": 1,
                "type": "psynet.asset.FileAsset",
                "export_path": "../secret.wav",
                "sha256_contents": digest,
                "storage": "LocalStorage",
            }
        ],
    )
    with pytest.raises(TransferError, match="not contained"):
        hydrate_assets(
            str(export_dir),
            plan_asset_transfer(str(export_dir)),
            rsync_source=str(tmp_path / "remote"),
            cache_root=cache_root,
        )
