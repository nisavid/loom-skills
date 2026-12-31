# Versions and packages

## What counts as an upstream release

Upstream has no GitHub releases. It marks each one with a tag, `sdkX.Y.Z-uN`: the Loom SDK version that the skills are for, then upstream's count of updates for that SDK version. This fork packages only tagged commits.

`upstream.json` records each tag the fork has used, with the tag's object ID and its full commit ID. Packages are built from the commit, not from the tag or from `main`. If a recorded tag moves or disappears, `pick` stops, and the maintainer decides what to do.

## Version rule

A version is `X.Y.P+from.<upstream tag>`, for example `0.3.1+from.sdk0.3.0-u4`.

- `X.Y` comes from the upstream tag.
- `P` is one more than the highest of upstream's `Z` and every `P` already recorded for the same `X.Y`.
- The whole upstream tag follows `+from.`, because upstream can release several times for one SDK version.

`P` is this fork's own number. **It is neither the SDK's patch number nor a count of releases.** Release notes must say so.

| Release | Version |
|---|---|
| First, from `sdk0.3.0-u4` | `0.3.1+from.sdk0.3.0-u4` |
| Next, from `sdk0.3.0-u5` | `0.3.2+from.sdk0.3.0-u5` |
| Then, from `sdk0.3.1-u0` | `0.3.3+from.sdk0.3.1-u0` |
| Then, from `sdk0.4.0-u0` | `0.4.1+from.sdk0.4.0-u0` |
| A packaging fix, still from `sdk0.4.0-u0` | `0.4.2+from.sdk0.4.0-u0` |

Three limits keep versions honest:

- **A recorded version is never used again,** whatever became of it.
- **The numeric part always goes up.** Tools that compare versions ignore everything after `+`. For the same reason, an upstream tag older than one already recorded is refused.
- **All packages of a release have the same version.**

`repack.py next-version` applies the rule.

## Record of releases

`releases.json` has one row for each version, oldest first. Rows are never removed or reordered.

| Field | Content |
|---|---|
| `version`, `tag`, `commit` | What was built, and from what |
| `state` | `candidate` until it is published, then `published`. `withdrawn` if it was given up at any point |
| `archives` | Each file name in the release, with its SHA-256. Filled in when the maintainer approves the files, before anything is published, or when a version that was only tried out is withdrawn |
| `exposure` | Each place where anyone could get it, public or private, with the date: `"2027-01-15: GitHub release repack-v<version>"`. If it was taken down, also until when. The `marketplace` branch keeps every version in its history, so there the end date is when it stopped being offered |

If a candidate's packages reach anyone and then have to change, [withdraw it](updating.md#withdraw-a-version) and add a new row. Only the last row can be a `candidate`. A `published` row needs its archives and its exposure, and a `withdrawn` row with an exposure needs its archives.

## What is in a package

The fork can build two packages, each a ZIP file:

| Package | For | Released |
|---|---|---|
| `claude` | Claude | yes, as `loom-<version>-claude.zip` |
| `agent-plugins` | ChatGPT, Codex, and other tools that read the Agent Plugins format | [not yet](#which-packages-are-released) |

A release also has a `SHA256SUMS` file, which lists the released packages. Both packages carry upstream's whole repository at the tagged commit, because that is what upstream's own plugin is: its catalog gives the plugin's source as `./`. Some skills also refer to files outside `skills/`.

The build changes only these files, and records them in the package's `RELEASE.json`:

| File | Change | Claude | Agent Plugins |
|---|---|---|---|
| `.claude-plugin/plugin.json` | Replaced: upstream's fields, plus `version`, and one sentence at the end of `description` | yes | yes |
| `RELEASE.json` | Added: version, upstream commit, and what was changed | yes | yes |
| `plugin.json` | Added: the Agent Plugins manifest, with the same description, and the texts from `display.json` | no | yes |

The sentence in `description` says that the package is unofficial. It is `NOTICE` in `repack.py`. The author, the homepage, and every other field stay upstream's.

The `packages` field of `RELEASE.json` names the released packages, and says what was changed in each. In a package that is built on its own, it names that one.

Every other file keeps upstream's bytes and its executable bit. `repack.py check` proves that by comparing each file in the ZIP with the ID that Git has for it at the upstream commit.

## Which packages are released

`RELEASED` in `repack.py` decides it, and nothing else does. It names `claude` only. A release holds exactly the packages that `RELEASED` on `main` names when its approval is recorded: those packages are in the release, in `SHA256SUMS`, in the row's `archives`, in `RELEASE.json`, and on the `marketplace` branch. A later change to `RELEASED` doesn't touch what that release holds.

Before any change to `RELEASED` is merged, no version may be half released. If the last row on `main` is a `candidate` with `archives`, [finish or withdraw that version](updating.md#if-publishing-stops) first. This holds for adding and for removing a package.

**The Agent Plugins package waits,** because nobody has installed it in ChatGPT or Codex yet. `repack.py build --unreleased agent-plugins` writes it alone into a folder of its own, with `UNRELEASED` in its name and without `SHA256SUMS`. `check-approved` and `marketplace-commit` stop on that folder, and on any folder that holds more or less than the packages that `RELEASED` in the checked-out commit names, and their `SHA256SUMS`.

Before it can be released:

- A trial install in Codex, and one in the ChatGPT desktop app, each list every skill in the package. Each install needs the maintainer's approval. A trial install waits until the row on `main` for the version that the package was built as has its `archives`, because a `withdrawn` row with an exposure needs them. Before making one, enter it in that row's `exposure` on `main`, with the file name and SHA-256, because `archives` doesn't hold them. An entry looks like `"2027-01-15: trial install in Codex of loom-<version>-UNRELEASED-agent-plugins.zip, SHA-256 <hash>"`.
- A review of the package, run in Codex, leaves no finding open.

Then make these changes in one reviewed pull request:

1. Add `"agent-plugins"` to `RELEASED`, and change the tests that expect the Claude package alone.
2. Change this page, the introduction of [AGENTS.md](../AGENTS.md), and the table and the installation line in the [release notes template](../release-notes.template.md). In [updating.md](updating.md#5-build-and-check), take out the separate build, and correct the text around it.

Then release a new version, which holds both packages. Follow [updating.md](updating.md) from the start: its step 2 leads to a new version even if upstream has no newer release. A published release never gets another file.

## The `marketplace` branch

Plugin tools read this branch. It holds a Claude catalog, and the Claude package unpacked in `plugins/loom/`. The catalog's name is `nisavid-loom`. The catalog's entry also says that the package is unofficial. Once the Agent Plugins package is released, the branch gets a Codex catalog, and `plugins/loom/` gets the root `plugin.json`. That is the only file that the Claude package lacks.

The branch only ever gets new commits on top. When its newest release is withdrawn, a new commit goes back to the files and catalogs of the newest earlier one that still stands. An earlier release that lacks a package that `RELEASED` on `main` names now is fine, but if it has a package that `RELEASED` on `main` no longer names, ask the maintainer first whether to withdraw that release too. If no earlier release still stands, the commit holds only the catalogs of the packages that `RELEASED` names then, and they list no plugin. That is the one case where the version that the branch offers goes down.

## Limits

`repack.py` stops when either package goes over a limit that Claude or OpenAI states:

| | Claude | Agent Plugins |
|---|---|---|
| ZIP | 200 MB | 100 MB |
| Files | 5,000 | 5,000 |
| Unpacked | 200 MB | 512 MiB |
| One file | no separate limit | 100 MiB |
| Depth of a path | none stated | 20 segments |
| Skill name, with `loom:` in front | none stated | 64 characters |
| Description of the plugin, with the added sentence, or of a skill | none stated | 1,024 characters |
| Display name, short description | not in the package | 30 characters each |
| Long description, developer name | not in the package | 4,000 and 80 characters |

The sources are [Claude's platform support page](https://claude.com/docs/plugins/platform-support) and [OpenAI's list of submission errors](https://developers.openai.com/plugins/deploy/submission-errors), read in December 2026. The script takes "MB" as 1,000,000 bytes, the stricter reading. OpenAI also limits the compressed size of a single skill but doesn't say to what, so the script can't check that.

## What stops an update

`check-upstream` stops on anything this procedure wasn't reviewed for:

- a new name in the repository's root. Claude Code loads some root folders by itself, such as `hooks/` or `agents/`, so a new one can change what the plugin does;
- a new field in upstream's plugin manifest, a value there that isn't plain one-line text, a description that leaves no room for the fork's sentence, or a catalog that no longer points at the whole repository;
- a missing manifest, catalog, `LICENSE`, or `THIRD_PARTY_NOTICES.md`;
- a symbolic link, a submodule, or paths that clash where upper and lower case are the same;
- a skill that isn't directly under `skills/`, or whose name or description doesn't fit the limits.

Look at what changed. If it is harmless, allow it in its own reviewed pull request, and then go on. `top_level` and `manifest_keys` in `upstream.json` list what is allowed, not what must be there, so the last release still passes with a name added.
