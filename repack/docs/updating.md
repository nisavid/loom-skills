# Updating and releasing

Do this only when the maintainer asks. An update ends with checked packages on your machine; publishing a release needs a separate yes.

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

Then [see what is public](#see-what-is-public), with the version in the last row of `releases.json` on the current `main`. If that shows an unfinished withdrawal, of whatever version, finish [it](#withdraw-a-version) first. If the last row is `published` and names a local artifact store, make sure that the files are there (step 6, item 12), or ask the maintainer if you can't look. Then go by the last row:

- **A `candidate` for this tag:** it is recorded, but not released in full. Set `TAG` to it. If you see nothing of this version, and its row has no `archives` and no `exposure`, go to step 5. Otherwise go on as [If publishing stops](#if-publishing-stops) says.
- **`published` or `withdrawn`, for this tag:** there is nothing to update. For a fix to the packaging alone, to [release another package](versioning-and-packages.md#which-packages-are-released), or to release this tag again after a withdrawal, set `TAG` to it, and go to step 4, item 3.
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
2. If the previous row is still a `candidate`, make sure that [nobody else is at work on it](#6-publish), and [see what is public](#see-what-is-public). If that shows nothing of that version, and its row has no `archives` and no `exposure`, set the row to `withdrawn` here. Otherwise [finish or withdraw it](#if-publishing-stops) before you go on; a row with an `exposure` is withdrawn as [Withdraw a version](#withdraw-a-version) says.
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

`<folder>` now holds the release: the Claude package and `SHA256SUMS`. Build the package for ChatGPT and Codex, which [isn't released yet](versioning-and-packages.md#which-packages-are-released), into another new folder:

```bash
python3 repack/repack.py build --tag "$TAG" --unreleased agent-plugins --out <other folder>
```

It is built only so that its checksum can be recorded. Never add it to a release, and give it to nobody unless the maintainer approves that.

**Stop here.** Give the maintainer the version, the upstream commit, the commit of this fork that you built from, what changed, the size of the Claude package, the hashes that the first `build` prints under `archives`, and the results of the checks. Those hashes are what the maintainer approves. Record the `sha256` of the other package apart from them, with the commit that you built from, in the ticket for this release, and say there that the package won't be published. Until the approval is recorded (step 6, item 1), the files stay in the build folder, and nobody else gets them, except in a trial install that the maintainer approved and that is entered in `exposure` on `main`.

## 6. Publish

Only after the maintainer approves these files, by the version and hashes that you gave. Before the first release, protect the `marketplace` branch against deletion and force pushes, and the `repack-v*` tags against deletion and any update. New commits on `marketplace` must stay possible.

The order matters: anyone can get the packages from item 8 on, and plugin tools offer them from item 9 on. If you stop anywhere, for any reason, go to [If publishing stops](#if-publishing-stops).

**Only one person or agent at a time** may publish, finish, or withdraw, whatever the version. Each check shows one moment, so someone else can still push or delete a moment later. Before you take over, make sure that whoever was at work has stopped for good. If you can't tell, ask the maintainer.

1. **Record the approval.** If the maintainer approved the files on condition that a trial install passes, don't record the approval before it has passed. In a pull request cut from the current `origin/main`, with the title `Approve <version>`, fill in this row's `archives` in `releases.json` with exactly those hashes. Take them from the message that the maintainer approved, not from the build folder. Leave the state at `candidate`. In the description, name the commit that you built from. Right before the pull request is merged, check that the ZIPs it approves are for exactly the packages that `RELEASED` on `main` names, none missing and none extra ([See what is public](#see-what-is-public)). If they aren't, don't record the approval: close the pull request if one is open, and go back to step 5 to build again from the current `main`. This also holds for files built before `RELEASED` changed and approved afterward. Go on when the pull request is merged.
2. **Go back to the commit that you built from,** which is `repack.revision` in `RELEASE.json`. `check-approved` and `marketplace-commit` stop on any other. That checkout can bring an older version of this page with it. Keep following the page as `main` has it now. Set these again in every new shell:

   ```bash
   UPSTREAM=https://github.com/loom-fun/loom-skills.git
   TAG=sdkX.Y.Z-uN
   VERSION=X.Y.P+from.$TAG
   BUILT=<folder with the release's files>
   ```

   ```bash
   git checkout --detach <repack.revision>
   python3 repack/repack.py actions-off
   git ls-remote --tags "$UPSTREAM" | python3 repack/repack.py pick
   ```

3. **Write the release notes,** outside the clone, from [release-notes.template.md](../release-notes.template.md). Installation steps need a trial install, which needs its own approval and, before you make it, an entry in this row's `exposure` on `main`, with each tried file's name and SHA-256. Without one, leave them out.
4. **Prepare the marketplace commit.** This moves no branch. Keep the commit ID that it prints for item 9. If the `marketplace` branch doesn't exist yet:

   ```bash
   python3 repack/repack.py marketplace-commit --tag "$TAG" --dir "$BUILT"
   ```

   If it does:

   ```bash
   git fetch origin marketplace &&
     python3 repack/repack.py marketplace-commit --tag "$TAG" --dir "$BUILT" --parent "$(git rev-parse FETCH_HEAD)"
   ```

5. **Check the approval, and push the tag.** The tag adds no new content, because its commit is already on `main`:

   ```bash
   test -f "$BUILT/loom-$VERSION-claude.zip" &&
     python3 repack/repack.py check-approved --tag "$TAG" --dir "$BUILT" &&
     git push origin "HEAD:refs/tags/repack-v$VERSION"
   ```

   `check-approved` reads `releases.json` from `main` on GitHub at that moment. It stops unless this version is still a `candidate` there, and the folder holds exactly the files recorded there, with the same hashes. A folder with any other file stops too. If `test` fails, `VERSION` or `BUILT` is wrong.
6. **Create the GitHub release as a draft.** Only people who can write to this repository see a draft and its files. Run this once: a second run makes a second draft.

   ```bash
   gh release create "repack-v$VERSION" --repo nisavid/loom-skills --draft --verify-tag \
     --title "Loom $VERSION" --notes-file <release notes> "${BUILT:?}"/*
   ```

7. **Download the draft's files.** First, this must list exactly one release for the tag, and it must be a draft:

   ```bash
   gh release list --repo nisavid/loom-skills --limit 1000 --json tagName,isDraft \
     --jq 'if length >= 1000 then error("the list is full, so it may be cut off") else . end'
   ```

   Then download:

   ```bash
   DOWNLOADED=<new folder>
   gh release download "repack-v$VERSION" --repo nisavid/loom-skills --dir "$DOWNLOADED"
   ```

8. **Check the downloaded files, and publish the release:**

   ```bash
   test -f "$DOWNLOADED/loom-$VERSION-claude.zip" &&
     python3 repack/repack.py check-approved --tag "$TAG" --dir "$DOWNLOADED" &&
     gh release edit "repack-v$VERSION" --repo nisavid/loom-skills --draft=false
   ```

   If this stops without a message, `test` failed: `VERSION` or `DOWNLOADED` is wrong.

9. **Check once more, and push the marketplace commit** from item 4, without force:

   ```bash
   python3 repack/repack.py check-approved --tag "$TAG" --dir "$DOWNLOADED" &&
     git push origin <commit>:refs/heads/marketplace
   ```

   If GitHub refuses the push because the branch has moved, find out why, and then make the commit again as in item 4.
10. **Look at the result** with the commands in [See what is public](#see-what-is-public): the tag at `repack.revision`, one release that isn't a draft, and `marketplace` offering this version. Run `actions-off`. If you see an unfinished withdrawal of this version, finish [it](#withdraw-a-version) instead of going on.
11. **Set the row to `published`,** if it isn't yet, in a pull request, with every place in `exposure`: the GitHub release, from the day of its draft, the `marketplace` branch, any trial install that was really made, with its real days, and any local artifact store (item 12). Go on when it is merged. Then, if item 10 showed an unfinished withdrawal of another version, finish [it](#withdraw-a-version).
12. **If the maintainer keeps a local artifact store,** copy the release's files there now, by its own instructions. If you can't, or not on the day that the row gives, correct the row.

A published release is never changed. To fix one, make a new version. To take one back, [withdraw it](#withdraw-a-version).

## If publishing stops

This is for a stop at any point of step 6, by whoever finds it. First make sure that [nobody else is still at work](#6-publish). Then see what is public, and go on with the first of these that fits:

- **If a pull request with the title `Withdraw <version>` is open for this version, or its row on `main` is already `withdrawn`,** don't finish. Go on with [the withdrawal](#withdraw-a-version).
- **If the row on `main` is still a `candidate`, and its `archives` name a ZIP of a package that `RELEASED` on `main` doesn't name,** don't finish. The approval recorded on `main` no longer counts. [Withdraw the version](#withdraw-a-version), and make a new one.
- **If publishing was only interrupted,** for example because a connection failed, finish. The approval recorded on `main` still counts, even if `RELEASED` on `main` has gained a package since. The row's `archives` then lack it, and it comes in the next version.
- **For any other reason,** or if you don't know the reason, ask the maintainer whether to finish or to withdraw.

### See what is public

```bash
VERSION=<version>
git ls-remote origin "refs/tags/repack-v$VERSION" refs/heads/marketplace
gh release list --repo nisavid/loom-skills --limit 1000 --json tagName,isDraft,publishedAt \
  --jq 'if length >= 1000 then error("the list is full, so it may be cut off") else . end'
gh pr list --repo nisavid/loom-skills --state all --limit 1000 --json number,title,state,isCrossRepository \
  --jq 'if length >= 1000 then error("the list is full, so it may be cut off") else map(select(.isCrossRepository | not)) end'
git fetch origin main && git show FETCH_HEAD:repack/releases.json
git show FETCH_HEAD:repack/repack.py | grep '^RELEASED = '
```

If a list command on this page stops because its list is full, raise both numbers in it, and run it again. The second list leaves out pull requests from other people's forks, because anyone can open one.

The last line of the block above shows which packages `main` releases now: use that `RELEASED` wherever this page compares something with `RELEASED`, not the one in the checkout of the commit that the files were built from, which can be older. A ZIP's package is the end of its name: `-claude.zip` is `claude`.

If `marketplace` exists, see what it offers. The newest line is the current one:

```bash
git fetch origin marketplace && git log --format="%H %s" FETCH_HEAD
```

None of this shows the day of a draft or of a push to `marketplace`, a draft that was deleted, whether a trial install was made or is still there, or a copy in a local artifact store. When you fill in `exposure`, ask the maintainer about them.

**A withdrawal is unfinished** if a pull request with the title `Withdraw <version>` is open. It is also unfinished if the version's row on `main` is `withdrawn`, but it still has a release or a draft, or `marketplace` offers it now. Its tag and its place in the history of `marketplace` always stay.

### Finish

Find the first row that fits, and go on at its item. Before item 5, 6, 7, or 9, repeat items 2 and 4 of step 6. Before item 5 or 6, repeat item 3 too, if the release notes are gone.

| What you see | What anyone can get | Go on at |
|---|---|---|
| `marketplace` offers this version | The release's files, and the plugin through `marketplace` | Item 10 |
| A release that isn't a draft | The release's files | Item 9, after only the second command block of item 7 |
| A draft | Nothing new | Item 7 |
| The tag alone | Nothing new | Item 6 |
| None of these, and the row on `main` has `archives` | Nothing | Item 5 |
| None of these, and it has none | Nothing | Item 1, with its open pull request if there is one |

**If the build folder is gone,** download the files of the release or the draft with the second command block of item 7, and use that folder as `BUILT`. If there is neither, build again at the commit that the newest pull request with the title `Approve <version>` names. If there is none with that title yet, use the commit named by the pull request that entered the trial install; the rebuilt files must have the hashes in `exposure`.

Three things can be in the way:

- **A draft lacks a file or has a wrong one, or there are two drafts for the tag.** Delete the drafts, and go on at item 6. `gh release list` must show each one as a draft, because the same command deletes a published release too:

  ```bash
  gh release delete "repack-v$VERSION" --repo nisavid/loom-skills --yes
  ```

- **The tag isn't at the commit that you built from.** It can't be moved, so withdraw.
- **No files with the approved hashes can be had,** or a published release has others. Withdraw, and make a new version.

### Withdraw a version

This also takes back a version that was published in full. [Only one person or agent at a time](#6-publish) does this. First [see what is public](#see-what-is-public). Do only the parts that apply, in this order:

1. **Set the row to `withdrawn` in a pull request** from a branch in this repository, with the title `Withdraw <version>`. If one with that title is already open, use it, and correct its row if it differs from what follows. If the row on `main` is already `withdrawn`, open one only if that row needs a change, such as a later last day in `exposure`. Keep the row's `archives`. If it has none because the files were only tried out, fill in each tried file's name and SHA-256 from its entry in `exposure`: the row doesn't load without them. If a release had other files, add their hashes to its entry in `exposure`. In `exposure`, give each place where anyone could get the packages, public or private, with the first and last day: `"2027-01-15: GitHub release repack-v<version>, until 2027-01-16"`. For `marketplace`, give the last day that it was offered, and say that it is still in the history: `"2027-01-15: marketplace branch, offered until 2027-01-16, still in its history"`. A draft, a trial install, and a local artifact store count too: if the files are still there, say so. If nobody could get them anywhere, leave `exposure` empty. Merge the pull request last.
2. **If `marketplace` offers this version,** put it right with a new commit on top, never by force:

   ```bash
   git fetch origin main && git checkout --detach FETCH_HEAD &&
     git fetch origin marketplace &&
     python3 repack/repack.py marketplace-withdraw --version "$VERSION" --parent "$(git rev-parse FETCH_HEAD)"
   ```

   It stops if the branch offers any other version, for example because this was already done. The commit goes back to the newest earlier release whose row on `main` is still `published`, with that release's files and catalogs. If there is none, as after the first release, it leaves only the catalogs, and they list no plugin. `offers` in the output says which. If it names a version whose withdrawal is unfinished, don't push. Set `VERSION` to that one, and do parts 3 and 4 for it. Then set `VERSION` back, and run this again. If instead the `archives` of the version in `offers` name a ZIP of a package that `RELEASED` on `main` doesn't name, don't push. Ask the maintainer whether that version should be withdrawn too. If so, withdraw it first, from part 1 on, then set `VERSION` back, and run this again. If not, or if neither case fits, push the commit ID that `marketplace-withdraw` prints: `git push origin <commit>:refs/heads/marketplace`.
3. **If there is a GitHub release or a draft,** delete it with the `gh release delete` command above. The tag stays, and is never used again.
4. **See what is public** once more. If `marketplace` offers this version, or it has a release or a draft, go back to part 2. Then run `actions-off`. If the pull request is open, correct it if anything differs, and merge it. If none is open, and the row on `main` needs a change, open one as in part 1, and merge it.
5. **If you see an unfinished withdrawal of another version,** set `VERSION` to that one, and finish it too, from part 1 on.

Tell the maintainer who may still have the packages: withdrawing doesn't reach anyone who already downloaded or installed them, or a copy in a local artifact store. If `marketplace` ever offered the version, anyone can still get the plugin from that branch's history. What plugin tools do with an installed copy when the catalog goes back or lists no plugin is untested. The next release gets a new, higher version, and its marketplace commit goes on top of the branch as usual.

## Check a published release again

`check` works only at the commit that the packages were built from, because `RELEASE.json` names that commit. In a clean clone with its full history, set `TAG` to the upstream tag in its version, and check out the release's own tag, not a commit that a downloaded file names:

```bash
git fetch origin "refs/tags/repack-v<version>:refs/tags/repack-v<version>" &&
  git checkout --detach "repack-v<version>" &&
  python3 repack/repack.py check --tag "$TAG" --dir <folder with the release's files>
```

Then compare the hashes that it prints with that version's `archives` in `releases.json` on the current `main`.
