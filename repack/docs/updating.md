# Updating and releasing

Do this only when the maintainer asks. An update ends with checked packages on your machine; publishing them needs a separate yes.

Stop and tell the maintainer when a command below stops, when a result isn't what this page says, or when a step would need something this page doesn't cover. Make GitHub requests one at a time, a few seconds apart.

The commands run in the root of a clone of this fork. Set these first:

```bash
UPSTREAM=https://github.com/loom-fun/loom-skills.git
```

## 1. Confirm that Actions is off

```bash
python3 repack/repack.py actions-off
```

It must report `"actions_enabled": false` and `"workflow_runs": 0`.

## 2. Find the newest upstream release

```bash
git ls-remote --tags "$UPSTREAM" | python3 repack/repack.py pick
```

Then look at the last row of `releases.json`:

- **A `candidate` for this tag:** it is recorded but not released. Set `TAG` to it, and go to step 5.
- **`published`, for this tag:** there is nothing to update. For a fix to the packaging alone, set `TAG` to it, and go to step 4, item 3.
- **Anything else:** go on here.

Take `tag`, `object`, and `commit` from the output, and fetch the tag under a private name. GitHub copied no tags into this fork, and upstream's tags are never pushed to it.

```bash
TAG=sdkX.Y.Z-uN
COMMIT=<commit>
git fetch --no-tags "$UPSTREAM" "refs/tags/${TAG}:refs/upstream/${TAG}" &&
  test "$(git rev-parse "refs/upstream/${TAG}^{commit}")" = "$COMMIT" &&
  python3 repack/repack.py check-upstream --commit "$COMMIT"
```

It must end with a count of files and skills. If it prints nothing, the tag isn't at that commit: stop.

Read what changed since the last release, and tell the maintainer what matters to someone who uses the skills:

```bash
git log --oneline <last released commit>.."$COMMIT"
git diff --stat <last released commit> "$COMMIT"
```

## 3. Bring the commit into `main`

Run `git fetch origin main` first. Skip this step if `main` already has the commit:

```bash
git merge-base --is-ancestor "$COMMIT" origin/main && echo "main has it"
```

1. Cut a short-lived branch at exactly `$COMMIT`, and merge `origin/main` into it. Nothing outside `repack/` can conflict, so a conflict means that something is wrong: stop.
2. Check that `repack/` is the one from `main`, and that everything else is upstream's. The first command runs before any script of this commit does:

   ```bash
   git diff --exit-code --name-only origin/main HEAD -- :/repack &&
     python3 repack/repack.py check-fork --fork "$(git rev-parse HEAD)" --upstream "$COMMIT"
   ```

3. Run `actions-off`, push the branch, open a pull request to this fork's `main`, and run `actions-off` again.
4. After review and approval, merge it **with a merge commit**. Run `actions-off` once more.

## 4. Record the release

In a separate pull request, cut from the current `origin/main` and squashed:

1. Add the tag to `tags` in `upstream.json`, with its `object` and `commit`.
2. If the previous row is still a `candidate`, close it. Set it to `published`, with its hashes and exposure, only if it was published. Otherwise set it to `withdrawn`.
3. Add a row to `releases.json` with the version from `python3 repack/repack.py next-version --tag "$TAG"`, the state `candidate`, and empty `archives` and `exposure`.
4. Read `display.json` against the new skills. It gives their number and says what they do.
5. Commit, and run every check. The pull request says what passed, failed, and was skipped:

   ```bash
   python3 repack/checks.py --online
   ```

## 5. Build and check

Fetch, and check out the merged `origin/main`. Run every check there, then build into a new folder outside the clone:

```bash
python3 repack/checks.py --online --claude <path to Claude Code>
python3 repack/repack.py build --tag "$TAG" --out <folder>
```

No check may fail, and Claude Code's may not be skipped. `build` checks what it wrote against Git before it reports success.

**Stop here.** Give the maintainer the version, the upstream commit, what changed, the sizes, the hashes, and the results of the checks. If the maintainer keeps a local artifact store, copy the three files there by its own instructions.

## 6. Publish

Only after the maintainer approves this version. For the first release, protect the `marketplace` branch and the `repack-v*` tags against deletion and against being moved before you use them.

1. Check out the commit that the packages were built from: `repack.revision` in `RELEASE.json`. The commands below fail on any other. Run `actions-off`, and run `pick` again as in step 2: it must not stop.
2. Write the release notes, outside the clone, from [release-notes.template.md](../release-notes.template.md). Installation steps need a trial install, which needs its own approval. Without one, leave them out.
3. Tag that same commit as `repack-v<version>`, and push that one tag.
4. Make the next commit of the `marketplace` branch. For the first release, when the branch doesn't exist yet:

   ```bash
   python3 repack/repack.py marketplace-commit --tag "$TAG" --dir <folder>
   ```

   For every later release:

   ```bash
   git fetch origin marketplace &&
     python3 repack/repack.py marketplace-commit --tag "$TAG" --dir <folder> --parent "$(git rev-parse FETCH_HEAD)"
   ```

   The command makes a commit and moves no branch. Push the commit ID that it prints, without force: `git push origin <commit>:refs/heads/marketplace`.
5. Create the GitHub release for the tag, with the three files.
6. Download the three files into a new folder. Run `repack.py check --tag "$TAG" --dir <new folder>`, and compare the hashes that it prints with the ones you gave the maintainer.
7. Run `actions-off`.
8. Set the row in `releases.json` to `published`, with its hashes and exposure, in a pull request.

A published release is never changed. To fix one, make a new version.

## Check a published release again

`check` works only at the commit that the packages were built from, because `RELEASE.json` names that commit. In a clean clone with its full history, set `TAG` to the upstream tag in its version, and check out the release's own tag, not a commit that a downloaded file names:

```bash
git fetch origin "refs/tags/repack-v<version>:refs/tags/repack-v<version>" &&
  git checkout --detach "repack-v<version>" &&
  python3 repack/repack.py check --tag "$TAG" --dir <folder with the three files>
```

Then compare the hashes that it prints with that version's `archives` in `releases.json` on the current `main`.
