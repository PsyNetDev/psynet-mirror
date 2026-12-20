# Patch release path


Use this path after the release manager has affirmed a **patch** in the
skill's [Choose the release type](../SKILL.md#choose-the-release-type)
step.

The commands use the affirmed series. `release-X.Y` is its branch
(`release-MAJOR.MINOR`). `vX.Y.0` is that series' base tag, and `X.Y.Z`
is the patch being cut. Example: releasing `13.1.1` from `release-13.1`
uses base tag `v13.1.0`, so the audit range is `v13.1.0..origin/master`.

### 1. Verify starting state

```bash
git checkout release-X.Y
git fetch origin master release-X.Y
git pull origin release-X.Y
git log --oneline vX.Y.0..HEAD   # confirm which fixes are already included
```

### 2. Audit `master` for missing backports

Before preparing the patch commits, check **every** first-parent commit on
`origin/master` since this series' base tag (`vX.Y.0..origin/master`, for
example `v13.1.0..origin/master`) so no eligible backport is missed. Do not
limit the scan to recent commits or only `*.fixed.md` fragments — small
`documentation`, `removed`, and `changed` fixes are easy to overlook:

```bash
git log --first-parent --oneline vX.Y.0..origin/master
```

For each commit not already on `release-X.Y` (match by commit subject, or
by the source SHA recorded when it was cherry-picked with `-x`), oldest
first:

1. Inspect its diff and `changelog.d/` fragments (`git diff --stat <sha>^1..<sha>`).
2. Check patch eligibility:
   - No breaking changes (`*.breaking.md`) or new features belonging to the next minor/major series.
   - No database schema changes (`Column(`, `__tablename__`) or newer-Dallinger requirements.
   - Note any new translatable strings (`_(`, `_p(`). Those require `psynet translate` in step 3.
3. See whether it applies on this checkout of `release-X.Y`:
   `git diff <sha>^1..<sha> | git apply --check`.
   A clean apply is **cleanly eligible**. A conflict that is still
   patch-safe (master-only tests or hunks, not a new feature or schema
   change) is **eligible with manual adaptation**. Next-series features,
   breaking changes, and commits coupled to them are **not eligible**.

> **Human checkpoint:** present the three groups to the release manager
> and confirm which commits to cherry-pick before folding the changelog.
> Cherry-pick each approved commit onto `release-X.Y`, oldest first.
> A merge commit (the usual first-parent entry) needs
> `git cherry-pick -x -m 1 <merge>`. An ordinary commit needs
> `git cherry-pick -x <commit>`.

### 3. Prepare the release commits

Perform the shared steps, in this order:

1. [Update the CHANGELOG](shared-steps.md#update-the-changelog) — cherry-picked fixes
   carry their `changelog.d/` fragments with them; fold them into the
   patch release section. Add fragments manually for any fix that is
   missing one.
2. [Bump the version](shared-steps.md#bump-the-version) (e.g. `X.Y.0` → `X.Y.1`)
3. [Update What's new](shared-steps.md#update-whats-new) only if the patch has something
   experimenter-facing worth calling out
4. [Update package translations](shared-steps.md#update-package-translations) if this
   patch changed translatable PsyNet strings

### 4. Push the release branch

> **Human checkpoint:** confirm with the release manager that the local
> commits look correct before they become visible on `origin`.

```bash
git push origin release-X.Y
```

### 5. Publish

Perform the shared steps, in this order:

1. [Tag the release](shared-steps.md#tag-the-release)
2. [Wait for CI to pass](shared-steps.md#wait-for-ci-to-pass) (the tag pipeline runs
   tests against the tagged commit)
3. [Build and upload to PyPI](shared-steps.md#build-and-upload-to-pypi)
4. [Verify the documentation deployment](shared-steps.md#verify-the-documentation-deployment)
5. [Create the GitLab release](shared-steps.md#create-the-gitlab-release)
6. [Announce the release on Slack](shared-steps.md#announce-the-release-on-slack)

### 6. Merge back to master (if applicable)

> **Human checkpoint:** the release manager must approve merging or
> cherry-picking release-branch fixes back into `master`.

If the fix should also appear on `master`, cherry-pick or merge the release
branch back:

```bash
git checkout master
git merge release-X.Y
git push origin master
```

`master` should remain on its current alpha version; restore it if the
merge changed the version files.
