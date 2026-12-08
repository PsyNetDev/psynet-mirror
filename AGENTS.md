# Agent instructions

On Windows, develop in WSL (Ubuntu) using Linux commands. Native Windows is not supported.

Start by following `psynet/resources/experiment_scripts/AGENTS.md`.

Then act on the following PsyNet developer instructions:

## Source checkout setup

Install PsyNet in editable mode with `uv pip install -e '.[dev,demos]'`.

Demo directories contain only the authored experiment files; their unpinned
`requirements.txt` files and missing constraints are intentional. Running
`psynet debug local` or `psynet test local` in a bundled demo generates the
ignored boilerplate. Pytest scaffolds demos temporarily via the
`in_experiment_directory` fixture, which on teardown removes only paths that
were absent when it started.

If a user asks for the X demo, list the child directories of
`demos/experiments`, `demos/features` and `demos/pipelines` to see which they mean.

## Agent Skills authoring

The canonical skill format spec is `.cursor/skills/create-skill/SKILL.md`.
Experiment skills live under `.cursor/skills/experiment/`; repo meta skills
live under `.cursor/skills/`. After editing skills, run
`python scripts/validate_agent_skills.py` and refresh experiment copies with
`psynet scripts update`. Then reread the result using the "After writing"
section of that skill.

The PsyNetSkills workshop repository adds a thin `create-skill` addendum for
challenge/attempt workflows and `psynetsk-validate`.

## Sandbox reminder

When running PsyNet commands from Cursor, disable sandboxing by setting
`required_permissions: ["all"]` on the shell command.

## Dallinger repo

### Summary

When developing PsyNet, keep a local checkout of Dallinger at `~/Dallinger`.
If a change is needed in Dallinger, make it there and submit a PR .

### Dallinger repo instructions

Cloud Agents use the PAT `DALLINGER_GH_TOKEN` and a Dallinger fork at `DALLINGER_FORK_URL`.
When the token can push to `Dallinger/Dallinger`, push feature branches there instead of to
the fork: CI on PRs from a fork runs without the repository's secrets, so tests that call
live services (such as the Prolific tests) fail.
If these environment variables are not present, tell the user to follow these user instructions:

#### User instructions

1. Create a fine-grained GitHub PAT via the GitHub website, with these permissions and
   an expiry of 1 year or less (required for interacting with Dallinger organization):
   - Contents: Read and write
   - Pull requests: Read and write
   - Workflows: Read and write, only if agents may change `.github/workflows/`

   A fine-grained PAT has a single resource owner, so choose one of:
   - If you have write access to `Dallinger/Dallinger` (preferred): resource owner
     `Dallinger`, repository `Dallinger/Dallinger` only. An organization owner may need
     to approve the token; until then, pushes to `Dallinger/Dallinger` are refused.
   - Otherwise: resource owner your account, repository your Dallinger fork only.
2. Save this token as a Cloud Agent secret named `DALLINGER_GH_TOKEN` via the Cursor website.
3. Create a Dallinger fork on the GitHub website (e.g., `https://github.com/<your-username>/Dallinger`).
4. Save the fork URL as a Cloud Agent secret named `DALLINGER_FORK_URL` via the Cursor website.
   Agents clone the fork even when the token is owned by `Dallinger`, so both secrets are needed.

#### Cloud Agent instructions

Clone the fork at `DALLINGER_FORK_URL` to `~/Dallinger`.
If `~/Dallinger` already exists, remove it or reuse that checkout.

Authenticate GitHub CLI + git using the token (avoid printing the token):

- `printf "%s" "$DALLINGER_GH_TOKEN" | gh auth login --hostname github.com --git-protocol https --with-token`
- `gh auth setup-git`

Add the upstream remote:

- `cd ~/Dallinger`
- `git remote add upstream https://github.com/Dallinger/Dallinger.git`

Make sure it is up-to-date:

- `git fetch upstream master`
- `git merge upstream/master`

Create a feature branch:

- `git checkout -b <branch-name>`

Install it in editable mode: `uv pip install -e ~/Dallinger`.
If this fails with `pg_config executable not found`, install PostgreSQL
development headers (e.g. `libpq-dev`) and retry.

Make changes and commit locally.

Push to the main repository: `git push -u upstream <branch-name>`.
If GitHub refuses it with a permission error (HTTP 403), the token cannot write there,
so push to the fork instead: `git push -u origin <branch-name>`. Other push failures,
such as network errors, are not a reason to fall back to the fork. If the fork also
refuses the push, stop and tell the user: the token is still waiting for organization
approval or cannot write to either repository.

Open a PR to upstream, writing the description to a file first:

- branch on the main repository: `gh pr create --repo Dallinger/Dallinger --base master --head <branch-name> --title "<title>" --body-file <file>`
- branch on the fork: `gh pr create --repo Dallinger/Dallinger --base master --head <your-username>:<branch-name> --title "<title>" --body-file <file>`

If your PsyNet PR depends on this new unmerged change to Dallinger, first
make sure the Dallinger branch contains any Dallinger commit that the
PsyNet target branch already pins: merge that commit in if not (it may be
on Dallinger's `master` or on another unmerged branch), and push. Then,
once that Dallinger PR is open, replace the Dallinger entry in
`pyproject.toml` with a pin on the full commit SHA of the branch head, not
the branch name, and update the comment above it to say which unreleased
Dallinger changes the pin carries. PsyNet's bootstrap and CI tooling
accept only a `>=X.Y.Z` lower bound whose `vX.Y.Z` tag exists, or a full
40-character commit SHA on `github.com/Dallinger/Dallinger`. A commit on a
fork branch can be fetched from `Dallinger/Dallinger` once its PR is open,
so the URL is the same either way:

```toml
# In [project.optional-dependencies], under experiment
"dallinger[docker] @ git+https://github.com/Dallinger/Dallinger.git@<commit-sha>",
```

Then, from the PsyNet repository root, refresh the vendored CI constraints
with `psynet dev ci update-dallinger-constraints`. Update the pin and
refresh the constraints again after pushing new Dallinger commits that
PsyNet needs.

Return to a lower bound only once a Dallinger release contains every
commit PsyNet needs, using that release's version as the bound, and
refresh the constraints again.

Use the GitHub CLI to find and read Dallinger job logs.
Use the token `DALLINGER_GH_TOKEN` for all these commands (either via
`gh auth login --with-token` above or by setting `GH_TOKEN` in the command).

1. PR checks run on the canonical repo, including for PRs from a fork:
   - `gh pr checks <pr-number> --repo https://github.com/Dallinger/Dallinger`
2. Runs for a branch pushed to the main repository:
   - `gh run list --repo https://github.com/Dallinger/Dallinger --branch <branch-name> --limit 10`
3. View logs for a specific run:
   - `gh run view <run-id> --repo https://github.com/Dallinger/Dallinger --log-failed`
4. Runs triggered by pushing to the fork run on the fork:
   - `gh run list --repo "$DALLINGER_FORK_URL" --limit 10`
   - `gh run view <run-id> --repo "$DALLINGER_FORK_URL" --log-failed`

Local agents use a similar approach, but `~/Dallinger` should be created already by the user,
and it may be a clone of the original repository, not a fork. In that case `origin` is
`Dallinger/Dallinger`: skip adding an `upstream` remote, sync with `origin/master`, push with
`git push -u origin <branch-name>` and use the main-repository form of `gh pr create`.

## CI status checks (GitLab)

When you need to check CI status for PsyNet, use the GitLab API with the
`GITLAB_TOKEN` environment variable (project access token). This token should
be provided automatically if you are working with the team's Cursor Cloud Agent
setup. If not, tell the user to create a token via
<https://gitlab.com/PsyNetDev/PsyNet/-/settings/access_tokens>
and add it as a secret in the Cloud Agent dashboard
(<https://cursor.com/dashboard?tab=cloud-agents>)

Fetch the latest pipeline with:

```http
GET https://gitlab.com/api/v4/projects/PsyNetDev%2FPsyNet/pipelines?per_page=1
```

Then list jobs for that pipeline and, if needed, fetch job logs via the trace
endpoint:

```http
GET https://gitlab.com/api/v4/projects/<project_id>/pipelines/<pipeline_id>/jobs
GET https://gitlab.com/api/v4/projects/<project_id>/jobs/<job_id>/trace
```

This is the preferred approach for agents when verifying CI status or logs.

CI minutes are limited. A merge request targeting `master` runs the full
pipeline on every push, so push work in progress with
`git push -o ci.skip`, which starts no pipeline, and rely on local tests
until the branch is ready. Opening the merge request still starts one, so
cancel it (`POST .../pipelines/<pipeline_id>/cancel`) unless you want that
run. Once before asking for review or merging, start a merge request
pipeline:

```http
POST https://gitlab.com/api/v4/projects/PsyNetDev%2FPsyNet/merge_requests/<iid>/pipelines
```

A plain `git push` starts nothing when the head was already pushed with
`ci.skip`, and a branch pipeline skips the merge-request-only jobs, such
as `changelog_check`, that merging requires.

Merge requests stacked on another branch (target branch neither `master` nor
a `release-` branch) run only the fast checks; the pytest, Playwright, `docs`
and `asv_regression` jobs wait as manual jobs. Start them when a full run is
useful, for example before asking for review of a risky stacked change, with
the play button in the GitLab UI or through the API with `GITLAB_TOKEN`. Each
shard is its own job, so play every shard of a job. `merge_test_results`
can only be played after all pytest and Playwright shards have run; play it
then for the combined test report. These jobs are allowed to fail, so check
their own results rather than the pipeline status:

```http
POST https://gitlab.com/api/v4/projects/PsyNetDev%2FPsyNet/jobs/<job_id>/play
```

## Playwright flakiness guardrails

When adding or updating Playwright E2E tests, follow these rules to reduce CI flakiness:

1. **Prefer stable signals over transient text**:
   - Avoid asserting countdown text or short-lived status labels (e.g. `3`, `2`, `1`, `Uploading...`).
   - Prefer durable prompts, control visibility/enabled state, URL changes, or trial events.

2. **Avoid overly strict DOM shape assumptions**:
   - Do not rely on exact element counts/styles unless they are guaranteed by the experiment contract.
   - Prefer `at least one`, role-based selectors, IDs, and semantic assertions.

3. **Use event evidence in stable ways**:
   - Avoid live polling of `psynet.trial.eventLog` with strict timing windows in E2E tests; this is prone to CI timing variance.
   - Prefer durable submit-time evidence: assert successful `POST /response` increments after key actions.
   - If event assertions are needed, read them from submitted `metadata.event_log` payloads at submit boundaries and check coarse presence/order only.

4. **Treat auto-advance pages as optional checkpoints**:
   - If a page can auto-advance quickly, verify it only if present.
   - If already advanced, continue by advancing to the next stable prompt instead of failing.

5. **Do not use force-click unless strictly necessary**:
   - Use normal `click()` with visibility/enabled checks first.
   - Use forced clicks only for known framework overlays or non-actionability edge cases.

6. **Keep media assertions resilient**:
   - For playback, detect either active PsyNet sounds or real DOM media playback.
   - For staged blobs, assert strongly only when lifecycle guarantees availability; otherwise use best-effort checks and rely on downstream UI/event evidence.

7. **Centralize shared navigation logic in harness helpers**:
   - Reuse `psynetHarness` helpers for gateway-page clearing, next-button waits, and prompt advancement.
   - Add new shared helpers when a robust pattern appears in multiple specs.

8. **When fixing flakes, update both test comments and docs**:
   - Keep per-test section comments aligned with what is actually asserted.
   - Document new anti-flakiness patterns in dev docs/AGENTS when they become standard practice.

9. **Prefer deterministic step-by-step flows when the timeline is fixed**:
   - If experiment steps are known in advance, encode the exact sequence of expected prompts/actions.
   - Avoid heuristic navigation (`try-next`, broad fallback selectors, generic loops) for deterministic demos.
   - Treat mismatches as test failures, not as recoverable branches.

10. **Separate page-type handling explicitly**:
    - Gateway/ad pages, consent pages, and timeline pages have different DOM/state behavior.
    - Use page-specific assertions/selectors for each type; do not assume timeline containers (e.g. `#main-body`) exist everywhere.

11. **Use fail-fast synchronization tied to the expected transition**:
    - After each action, wait for the exact intended effect (expected text, expected control state, expected URL/page transition).
    - Prefer short bounded waits on deterministic invariants over long generic polls.

12. **Do not assert performance budgets**:
 - CI load routinely doubles request and page times, so per-request or per-page duration limits flake.
 - Log timings in failure messages, assert behaviour structurally, and keep at most a generous hang cap (e.g. 30 s) that fails a deadlock before the step timeout.

13. **Assert playback/recording via the actual implementation path**:
    - For `AudioPrompt`, verify PsyNet sound-state/event transitions instead of DOM `<audio>` elements.
    - For `VideoPrompt`, verify `video#prompt` playback behavior.
    - Align assertions with how that step is implemented in experiment/template code.

## Automatic code review

Before finalizing a merge request, prompt the user to run an automatic code
review. Suggest the repo-local Cursor command `/branch-review`, which invokes
the `branch-review` skill at `.cursor/skills/branch-review/SKILL.md`. This
specific command name avoids ambiguity with generic Cursor-provided review
commands. For repeated reviews of a feature MR, use the `branch-review-loop` skill
(`.cursor/skills/branch-review-loop/SKILL.md`).

If the user runs `/branch-review`, address any actionable findings before
finalizing the merge request. If the user declines or the review is not run,
record that explicitly in the merge request description.

## Merge request descriptions

Use `.gitlab/merge_request_templates/Default.md` as the template.
Write for experiment authors, not only for maintainers: prefer plain language
over internal jargon, and include short code examples when the change affects
a public API or migration.

When running `/branch-review`, always update the merge request title and
description so they match the committed branch diff.

## Recording follow-ups

When a review or dogfood leaves a small follow-up worth doing later (such as
a Known limitations item), open a GitLab issue for it, one issue per item,
with a Problem and an Idea section, and link the issue from the merge request
description. Draft the issue and ask the user before creating it, unless they
have already approved. Create it with `glab issue create` or the GitLab API
(`GITLAB_TOKEN`), passing `--label "type::<...>,area::<...>"` (plus
`recruiter::*` or flags such as `needs-discussion`, `dallinger`, `performance`,
`breaking`, or `security` when applicable) — never leave new issues unlabeled or
default to `type::maintenance` for features or docs.

## GitLab issue triage

PsyNet uses a 32-label GitLab taxonomy (31 active labels + closed-only
`obsolete`) managed alongside the [PsyNet Triage app](https://psynetdev.gitlab.io/triage/)
(source: [`PsyNetDev/triage`](https://gitlab.com/PsyNetDev/triage)) and the
GitLab [Triage & Priority board](https://gitlab.com/PsyNetDev/PsyNet/-/boards/11840617).

**Workflow:**

- Human-filed issues use `.gitlab/issue_templates/Bug.md` or
  `.gitlab/issue_templates/Feature.md`, which pre-apply `type::bug` /
  `type::feature`. Agent-filed issues must apply `type::*` and `area::*`.
- Scheduled weekly auto-triage (`PsyNetDev/triage`) automatically classifies
  new and unlabeled issues/MRs (`type::*`, `priority::*`, `area::*`, weight,
  and applicable flags) and opens a weekly digest issue; it never auto-closes
  issues.
- Apply `needs-discussion` whenever an issue needs human input or a team
  decision; maintainers review `needs-discussion` items and adjust priorities
  or weights in the triage app or Triage & Priority board.
- **Post-merge review:** For routine changes, authors merge once CI and
  automated checks (such as `/branch-review`) are green; maintainers spot-check
  merged MRs in the triage web app and apply `reviewed`. High-risk changes can
  still use pre-merge review.
- Do not add workflow-state labels (use GitLab's native Work Item Status,
  assignees, linked MRs, and `Draft:` / Reviewer instead) and do not use
  milestones in regular triage.

**32-label taxonomy:**

- **`type::*`** (4, scoped — required on every open issue except meta/digest
  issues): `type::bug`, `type::feature`, `type::maintenance`, `type::docs`.
  *Tie-breakers:* prose/README/docs/skill-only edits → `type::docs`; tests or
  tooling that enforce/generate docs → `type::maintenance`; performance errors
  or regressions → `type::bug` + `performance`; proactive scaling or tuning →
  `type::maintenance` + `performance`.
- **`priority::*`** (3, scoped — set during weekly auto-triage and adjusted by
  maintainers as needed): `priority::high`, `priority::medium`, `priority::low`.
  Routine follow-ups can omit `priority::*` until auto-triaged unless clearly
  urgent.
- **`area::*`** (14, scoped — set the one primary subsystem; pure cross-cutting
  `type::docs` issues may omit it): `area::core`, `area::trials-timeline`,
  `area::deploy`, `area::cli`, `area::frontend-media`, `area::multiplayer`,
  `area::recruiters`, `area::dev-tooling`, `area::export`, `area::dashboard`,
  `area::testing-ci`, `area::demos`, `area::agent-skills`, `area::translation`.
  *Seam tie-breakers:* `demos/`-only changes → `area::demos` (a framework bug
  exposed by a demo takes the framework area); `pytest`, Playwright, `Bot`,
  `performance-test`, or CI → `area::testing-ci`; `psynet/dev/*`, pre-commit,
  packaging, or release automation → `area::dev-tooling`; `psynet/export/` or
  `psynet/audit/` → `area::export`.
- **`recruiter::*`** (3, scoped — optional, only for issues specific to one
  recruiter): `recruiter::prolific`, `recruiter::lucid`,
  `recruiter::lab-recruiter`. Pair with `area::recruiters` or the relevant
  primary subsystem.
- **Flags** (8, unscoped, multi-assignable): `needs-discussion` (routes open
  questions or issues needing human input to the weekly review), `dallinger`
  (requires upstream `Dallinger/Dallinger` work), `security`, `breaking`
  (targets next major release and needs a `breaking` changelog fragment),
  `performance`, `release` (release MRs and release-engineering tasks),
  `reviewed` (marks merged MRs spot-checked by maintainers during post-merge
  review), and `obsolete` *(closed-only — never applied to open issues)*.

For merge requests, labels are lightweight and optional: apply `type::*` and
`area::*` (plus `breaking`, `dallinger`, `security`, or `release` when
applicable); maintainers add `reviewed` after post-merge spot-checks.

## CLI development

Use Click for new and refactored command-line interfaces, following the
project's existing command patterns.

## Simplification and refactoring

When a change seems to require adding substantial new code, pause to consider
whether package functionality or behavior can be simplified instead. Prefer
solutions that avoid unnecessary code growth, remove obsolete code, or reuse
existing abstractions, and call out promising refactoring opportunities to the
user when they are relevant.

## Framework improvements

When developing or documenting a workflow, identify missing PsyNet abstractions
that make experiment code override private methods, repeat framework
bookkeeping, or use public hooks for unintended purposes. Propose a framework
improvement alongside the experiment-level workflow and clearly distinguish it
from APIs that already exist. If the user approves the proposal, implement it
with focused tests and update the workflow to use the new public interface.

## Testing

Non-trivial code changes should be tested.
Prefer red/green test-driven development, but avoid committing overly verbose tests in the final PR.
Implement sensible unit tests where appropriate.
Verify changes end-to-end by running `psynet test local` within a relevant demo.
Prefer concise tests that exercise real/public interfaces.
Avoid very long tests with extensive monkeypatching unless there is no practical
alternative; if monkeypatching is necessary, keep it minimal and focused on
observable behavior rather than internal implementation details.

### Running work in parallel

`pytest` from this checkout and each `psynet test local` run get their own
database, Redis server and port, so several can run at once, including from
agents working in other worktrees. Test sessions in the same experiment
directory wait for each other automatically. Don't queue test runs behind your
own lock or wait for other agents' tests to finish. A test session and a
`psynet debug local` server (with or without `--isolated`) refuse to share an
experiment directory, because both replace its generated files; to test an
experiment while debugging it, run the tests from a git worktree.

To test another branch without switching this checkout, use a git worktree.
Set `PYTHONPATH` for both `pytest` and `psynet` commands there, because the
editable install points at this checkout:

```bash
git worktree add /tmp/wt-<branch> <branch>
cd /tmp/wt-<branch> && PYTHONPATH=/tmp/wt-<branch> python -m pytest tests/isolated/<file>.py
cd /tmp/wt-<branch>/demos/<dir> && PYTHONPATH=/tmp/wt-<branch> psynet test local
```

`psynet debug local`, `psynet deploy local` (also with `--docker`) and the
Playwright specs, which start `psynet debug local`, use the shared database,
Redis and port (5000 by default), so only one of them can run at a time.
Subagents and parallel dogfood runs should use `psynet debug local --isolated`.
Remove the worktrees when you are done. See `docs/developer/running_tests.rst`.

## Code organization and documentation

- Prefer marking module-internal helper functions with a leading underscore. Keep public-looking names for functions that are intended to be imported or called from outside the module.
- When adding a feature that operates heavily within a module and that module lacks an explanatory module docstring, add one. The docstring should explain why the module exists, the important design constraints, and how maintainers should interact with it. When you add such a docstring, explicitly suggest that the user reviews it.
- When adding or changing documentation, use Sphinx-native cross references for internal documentation and API links. Prefer roles such as `:doc:`, `:ref:`, `:class:`, `:func:`, and `:meth:` over raw relative `.html` links so links remain valid across builders and directory moves. If a URL must be ignored by linkcheck, keep the ignore pattern as narrow as possible and document why.
- After editing a skill or a docs page, review it as described in `.cursor/skills/create-skill/SKILL.md` (section "After writing").

## Error handling policy

Avoid silently suppressing broad exceptions (for example `except Exception: pass`).
If a broad exception must be caught for resilience, emit at least a warning-level log
with useful context unless the path is intentionally noisy best-effort cleanup.

## Backward compatibility

Behavior that never reached a final PsyNet release (only on `master`, an
alpha or a release candidate) needs no backward-compatibility code: change
or remove it, and if users of those versions must act (for example, rerun
`psynet scripts update`), say so in the changelog fragment.

## Database migrations

We assume PsyNet experiments are short-lived and their databases do not need
to persist across PsyNet version upgrades. As a result, avoid complicating
code to support database migrations or backward-compatible schema changes.

## Framework state on participants and other tables

Do not store PsyNet's own state in `participant.var` (the `vars` column) or
in other variable stores; they are for experiment authors' variables. Add a
dedicated column instead (see Database migrations above). `vars` is one
deferred JSON dict, so:

- reading it costs an extra query per object, which adds up when a page or
  barrier check reads it for every group member;
- writing any key rewrites the whole dict, so a write made in another
  participant's request (for example during a barrier check) can silently
  undo the participant's own concurrent changes to other keys;
- its `MutableDict` change tracking is easy to bypass (for example with
  `set_committed_value`), and then changes are silently not saved.

## Docstrings

Prefer including function docstrings. Short docstrings are fine; often a brief
descriptive summary line is sufficient.

## Finishing up changes

When you make changes to the PsyNet codebase:

1. **Add a changelog fragment**: Pull requests should include one or more fragment files in `changelog.d/` instead of editing `CHANGELOG.md` directly. Create a fragment with the helper command:

   ```bash
   psynet dev changelog new <category> "<short description>"
   ```

   `<category>` is one of `breaking`, `added`, `changed`, `deprecated`, `removed`, `fixed`, `updated`, or `documentation`. The helper writes a fragment `changelog.d/<YYYYMMDD>-<slug>.<category>.md` containing your description as a stub, which you then edit to the final entry (e.g. `Added support for X.`). Do not include author or reviewer metadata in changelog fragments. End each entry with a period. The date prefix keeps fragments roughly chronological and the slug makes them descriptive at a glance; same-day collisions are caught by the helper, in which case use a more specific description. Each entry should summarize the overall user-facing change rather than the incremental process of building it. Do not describe undoing, reverting, or revising content that was created earlier in the same merge request; describe only the final result that the merge request delivers.

   Do **not** commit a regenerated `CHANGELOG.md` from your MR — `CHANGELOG.md` is a generated artifact, rebuilt by the maintainer at release time. Committing fragments only avoids merge conflicts on `CHANGELOG.md` between MRs. Run `psynet dev changelog preview` locally from a PsyNet source checkout if you want to preview how the fragments will render; it prints the preview to stdout and leaves `CHANGELOG.md` unchanged. Maintainers cut a release from a PsyNet source checkout with `psynet dev changelog release <version> <date>`, which consumes fragments and inserts a versioned section. Alpha versions do not get changelog release sections. Stable releases consume matching beta/release-candidate sections plus any remaining fragments.

   If you push directly to `master` (bypassing an MR), CI won't check for a fragment — but please still create one with `psynet dev changelog new` so the change appears in the next release notes.

2. **Run pre-commit**: Before committing, run pre-commit to ensure code formatting is correct:

   ```bash
   export PATH="/home/ubuntu/.local/bin:$PATH"
   pre-commit run --all-files
   ```

   If pre-commit is not installed, install it first with `pip3 install pre-commit`.

3. **Do not update package catalogs**: Merge requests should not edit
   `psynet/locales` (`.po` / `.pot` files). Refresh them on the release
   branch with `psynet translate`, where `test_psynet_translations_up_to_date`
   runs. Until then a missing PsyNet catalog entry falls back to English with
   a warning during test runs and `psynet debug local`; sandbox deployments,
   release-branch CI and experiment-owned catalogs still raise. Tests that
   pin translated PsyNet copy should use `is_release_branch()` from `psynet.utils`, or `release_branch_only` from
   `psynet.pytest_psynet`.

4. **Commit and push**: Commit all changes including changelog fragments (but not a regenerated `CHANGELOG.md`) and any pre-commit formatting fixes.
