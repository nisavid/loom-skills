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
- **Both packages of a release have the same version.**

`repack.py next-version` applies the rule.

## Record of releases

`releases.json` has one row for each version, oldest first. Rows are never removed or reordered.

| Field | Content |
|---|---|
| `version`, `tag`, `commit` | What was built, and from what |
| `state` | `candidate` until it is published, then `published`. `withdrawn` if it was given up at any point |
| `archives` | Each file name in the release, with its SHA-256. Filled in when the maintainer approves the files, before anything is published |
| `exposure` | Each place where anyone could get it, public or private, with the date: `"2027-01-15: GitHub release repack-v<version>"`. If it was taken down, also until when. The `marketplace` branch keeps every version in its history, so there the end date is when it stopped being offered |

If a candidate's packages reach anyone and then have to change, [withdraw it](updating.md#withdraw-a-version) and add a new row. Only the last row can be a `candidate`. A `published` row needs its archives and its exposure, and a `withdrawn` row with an exposure needs its archives.

## What is in a package

Each release has two ZIP files and a `SHA256SUMS` file:

| File | For |
|---|---|
| `loom-<version>-claude.zip` | Claude |
| `loom-<version>-agent-plugins.zip` | ChatGPT and other tools that read the Agent Plugins format |

Both carry upstream's whole repository at the tagged commit, because that is what upstream's own plugin is: its catalog gives the plugin's source as `./`. Some skills also refer to files outside `skills/`.

The build changes only these files, and records the same list in each package:

| File | Change | Claude | Agent Plugins |
|---|---|---|---|
| `.claude-plugin/plugin.json` | Replaced: upstream's fields, plus `version`, and one sentence at the end of `description` | yes | yes |
| `RELEASE.json` | Added: version, upstream commit, and what was changed | yes | yes |
| `plugin.json` | Added: the Agent Plugins manifest, with the same description, and the texts from `display.json` | no | yes |

The sentence in `description` says that the package is unofficial. It is `NOTICE` in `repack.py`. The author, the homepage, and every other field stay upstream's.

`RELEASE.json` is the same in both. Its `packages` field says what was changed in each.

Every other file keeps upstream's bytes and its executable bit. `repack.py check` proves that by comparing each file in the ZIP with the ID that Git has for it at the upstream commit.

## The `marketplace` branch

Plugin tools read this branch. It holds a Claude catalog, a Codex catalog, and the Agent Plugins package unpacked in `plugins/loom/`, which also has everything Claude needs. The catalog's name is `nisavid-loom`. Both catalogs also say that the package is unofficial.

The branch only ever gets new commits on top. When its newest release is withdrawn, a new commit goes back to the files of the newest earlier one that still stands, or, if there is none, leaves only the two catalogs, which then list no plugin. That is the one case where the version that the branch offers goes down.

## Limits

`repack.py` stops when a package goes over a limit that Claude or OpenAI states:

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
