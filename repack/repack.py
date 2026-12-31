#!/usr/bin/env python3
"""Build and check the plugin packages of this fork. Standard library only.

Everything is read from Git objects at a recorded upstream commit, never from the working tree. Upstream's files are
data: nothing from upstream is run or imported. No command pushes, moves a ref, or publishes. Three commands use the
network, and only read the fork: `actions-off` sends two GET requests, and `check-approved` and `marketplace-withdraw`
fetch `main`.

Exit 0: one JSON object on stdout. Exit 1: a check stopped the work; the reasons are on stderr. Exit 2: wrong usage.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OWN = "repack"  # the only top-level name on main that belongs to the fork

MANIFEST = ".claude-plugin/plugin.json"
UPSTREAM_CATALOG = ".claude-plugin/marketplace.json"
RECORD = "RELEASE.json"
PORTABLE = "plugin.json"
PORTABLE_KEYS = {"name", "version", "description", "author", "homepage", "repository", "license", "keywords"}
NEEDED = (MANIFEST, UPSTREAM_CATALOG, "LICENSE", "THIRD_PARTY_NOTICES.md")
SCHEMA_URL = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
CATALOG_NAME = "nisavid-loom"
CATALOG_OWNER = "nisavid"
# Added to the end of the plugin's description, so that each package itself says that it is unofficial.
NOTICE = "Neither loom-fun nor AMD makes, endorses, or supports this unofficial package from nisavid/loom-skills."

# What each package changes. Every other file is upstream's, byte for byte and with upstream's mode.
PACKAGES = {
    "claude": {"replaced": [MANIFEST], "added": [RECORD]},
    "agent-plugins": {"replaced": [MANIFEST], "added": [RECORD, PORTABLE]},
}
# What a release holds. This alone decides which ZIPs, catalogs, and manifests are published. To change it, read "Which
# packages are released" in docs/versioning-and-packages.md. The other packages can be built, each on its own.
RELEASED = ("claude",)
UNRELEASED = tuple(kind for kind in PACKAGES if kind not in RELEASED)

# The products' stated limits. "MB" is read as 10**6, the stricter reading. Sources: docs/versioning-and-packages.md.
LIMITS = {
    "claude": {"zip": 200 * 10**6, "files": 5000, "unpacked": 200 * 10**6, "entry": 200 * 10**6},
    "agent-plugins": {"zip": 100 * 10**6, "files": 5000, "unpacked": 512 * 2**20, "entry": 100 * 2**20},
}
MAX_SEGMENTS = 20
DESCRIPTION_LIMIT = 1024  # for the plugin, with NOTICE, and for each skill
DISPLAY_LIMITS = {"displayName": 30, "shortDescription": 30, "longDescription": 4000, "developerName": 80}

TAG = re.compile(r"sdk(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)-u(0|[1-9]\d*)", re.ASCII)
VERSION = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)\+from\.(sdk[0-9.]+-u\d+)", re.ASCII)
OID = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
STATES = ("candidate", "published", "withdrawn")


class Stop(Exception):
    """A check failed. Carries every reason found, so one run shows them all."""

    def __init__(self, *reasons):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


def printable(text):
    """Escape control characters. File and tag names come from upstream, and could rewrite what a terminal shows."""
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in str(text))


# ---------------------------------------------------------------- JSON and Git

def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def parse_json(data, what):
    try:
        doc = json.loads(data, object_pairs_hook=_no_duplicates)
    except ValueError as e:
        raise Stop(f"{what} is not valid JSON: {e}") from None
    if not isinstance(doc, dict):
        raise Stop(f"{what} is not a JSON object")
    return doc


def dump_json(doc):
    return (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode()


def git(*args, data=None, env=None):
    """Run Git in this repository. Ignores GIT_DIR and the like from the caller, replaced objects, and lazy fetches."""
    keep = {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_CEILING_DIRECTORIES"}
    clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k in keep}
    clean |= {"GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C.UTF-8"}
    clean |= env or {}
    run = subprocess.run(["git", "-C", str(ROOT), *args], input=data, capture_output=True, env=clean)  # noqa: S603, S607
    if run.returncode:
        raise Stop(f"git {args[0]} failed: {run.stderr.decode(errors='replace').strip()}")
    return run.stdout


def blob_id(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def read_tree(commit):
    """{path: (mode, blob id, size)} for every file of a commit. Stops on symlinks and submodules."""
    if not OID.fullmatch(commit):
        raise Stop(f"not a full commit ID: {commit!r}")
    if git("cat-file", "-t", commit).strip() != b"commit":
        raise Stop(f"{commit} is not a commit")
    files, bad = {}, []
    for line in git("ls-tree", "-r", "-z", "-l", "--full-tree", commit).split(b"\0")[:-1]:
        meta, raw = line.split(b"\t", 1)
        mode, _kind, oid, size = meta.decode().split()
        try:
            path = raw.decode()
        except UnicodeDecodeError:
            bad.append(f"file name is not UTF-8: {raw!r}")
            continue
        if mode not in ("100644", "100755"):
            bad.append(f"not a regular file (mode {mode}): {path}")
            continue
        files[path] = (mode, oid, int(size))
    if bad:
        raise Stop(*bad)
    return files


def read_blobs(oids):
    """{blob id: bytes}. The bytes are hashed again, so a wrong or damaged object can't pass."""
    oids = sorted(set(oids))
    out, blobs, at = git("cat-file", "--batch", data="".join(o + "\n" for o in oids).encode()), {}, 0
    for oid in oids:
        end = out.index(b"\n", at)
        head = out[at:end].decode().split()
        if len(head) != 3 or head[0] != oid or head[1] != "blob":
            raise Stop(f"Git has no blob {oid}")
        size = int(head[2])
        data = out[end + 1:end + 1 + size]
        if blob_id(data) != oid:
            raise Stop(f"the bytes Git returned for {oid} don't match that ID")
        blobs[oid], at = data, end + 1 + size + 1
    return blobs


# ---------------------------------------------------------------- the fork's records

def tag_key(tag):
    match = TAG.fullmatch(tag)
    if not match:
        raise Stop(f"{tag!r} is not a tag of the form sdkX.Y.Z-uN")
    return tuple(map(int, match.groups()))


def number(version):
    """The numeric part of a fork version, for comparing. None if it isn't a fork version."""
    match = VERSION.fullmatch(version)
    return tuple(map(int, match.groups()[:3])) if match else None


def load_upstream():
    cfg = parse_json((HERE / "upstream.json").read_bytes(), "upstream.json")
    for tag, entry in cfg["tags"].items():
        tag_key(tag)
        if set(entry) != {"object", "commit"} or not all(OID.fullmatch(v) for v in entry.values()):
            raise Stop(f"upstream.json: {tag} needs a full object ID and a full commit ID")
    return cfg


def next_version(tag, rows):
    """The next version for an upstream tag, by the rule in docs/versioning-and-packages.md."""
    major, minor, upstream_patch, _ = tag_key(tag)
    used = [number(r["version"]) for r in rows]
    if rows and tag_key(tag) < max(tag_key(r["tag"]) for r in rows):
        raise Stop(f"{tag} is older than an upstream release already recorded in releases.json")
    patches = [p for a, b, p in used if (a, b) == (major, minor)]
    return f"{major}.{minor}.{max([upstream_patch, *patches]) + 1}+from.{tag}"


def load_releases(cfg, data=None):
    """The rows of releases.json, checked: this checkout's, or those in `data`."""
    rows = parse_json((HERE / "releases.json").read_bytes() if data is None else data, "releases.json").get("releases")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise Stop("releases.json: releases must be a list of rows")
    for i, row in enumerate(rows):
        where = f"releases.json, row {i + 1}"
        if set(row) != {"version", "tag", "commit", "state", "archives", "exposure"}:
            raise Stop(f"{where}: wrong set of fields")
        if row["state"] not in STATES:
            raise Stop(f"{where}: state must be one of {', '.join(STATES)}")
        if cfg["tags"].get(row["tag"], {}).get("commit") != row["commit"]:
            raise Stop(f"{where}: tag and commit don't match upstream.json")
        archives = row["archives"]
        if not isinstance(archives, dict) or not all(
                name and isinstance(value, str) and SHA256.fullmatch(value) for name, value in archives.items()):
            raise Stop(f"{where}: archives must give each file name with its full SHA-256")
        exposure = row["exposure"]
        if not isinstance(exposure, list) or not all(isinstance(entry, str) and entry.strip() for entry in exposure):
            raise Stop(f"{where}: exposure must be a list of texts")
        if row["state"] == "published" and not (archives and exposure):
            raise Stop(f"{where}: a published version needs its archives and its exposure")
        if row["state"] == "withdrawn" and exposure and not archives:
            raise Stop(f"{where}: a withdrawn version that anyone could get needs its archives")
        if row["state"] == "candidate" and i != len(rows) - 1:
            raise Stop(f"{where}: only the last row can be a candidate; mark this one published or withdrawn")
        expected = next_version(row["tag"], rows[:i])
        if row["version"] != expected:
            raise Stop(f"{where}: version is {row['version']}, but the rule gives {expected}")
    return rows


def load_display():
    display = parse_json((HERE / "display.json").read_bytes(), "display.json")
    bad = []
    if set(display) != {*DISPLAY_LIMITS, "category"}:
        bad.append("display.json: wrong set of fields")
    for key in (*DISPLAY_LIMITS, "category"):
        text, limit = display.get(key), DISPLAY_LIMITS.get(key)
        if not isinstance(text, str) or not text.strip():
            bad.append(f"display.json: {key} is empty")
        elif limit and len(text) > limit:
            bad.append(f"display.json: {key} is {len(text)} characters; the limit is {limit}")
        elif key != "longDescription" and len(text.splitlines()) != 1:
            bad.append(f"display.json: {key} must be one line")
    if bad:
        raise Stop(*bad)
    return display


# ---------------------------------------------------------------- upstream's files

def path_problems(paths):
    """Paths that an upload would refuse, or that would clash on a file system that ignores case."""
    bad, seen = [], {}
    folders = {"/".join(p.split("/")[:n]) for p in paths for n in range(1, p.count("/") + 1)}
    for path in [*paths, *sorted(folders)]:
        parts = path.split("/")
        if "\\" in path or path != path.strip() or any(s.lower() in ("", ".", "..", ".git") for s in parts):
            bad.append(f"unsafe path: {path!r}")
        if any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in path):
            bad.append(f"control or invisible character in path: {path!r}")
        if len(parts) > MAX_SEGMENTS:
            bad.append(f"path deeper than {MAX_SEGMENTS} segments: {path}")
        key = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", path).casefold())
        if key in seen and seen[key] != path:
            bad.append(f"paths differ only by case or Unicode form: {seen[key]} and {path}")
        seen[key] = path
    return bad


def frontmatter(data, path):
    """(name, description) of a SKILL.md. Reads one-line values only; anything else stops, to be looked at."""
    try:
        lines = data.decode().splitlines()
    except UnicodeDecodeError:
        raise Stop(f"{path} is not UTF-8") from None
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise Stop(f"{path} has no front matter")
    end = lines.index("---", 1)
    if not "".join(lines[end + 1:]).strip():
        raise Stop(f"{path} has no instructions")
    found = {}
    for i, line in enumerate(lines[1:end], 1):
        key, colon, value = line.partition(":")
        if key not in ("name", "description") or not colon:
            continue
        value = value.strip()
        continued = i + 1 < end and lines[i + 1][:1] in (" ", "\t")
        if key in found or not value or value[0] in "|>&*!" or continued:
            raise Stop(f"{path}: can't read {key!r}; it isn't a single one-line value")
        if value[0] in "'\"":
            if len(value) < 2 or value[-1] != value[0]:
                raise Stop(f"{path}: can't read {key!r}; the quotes don't match")
            try:
                value = value[1:-1].replace("''", "'") if value[0] == "'" else json.loads(value)
            except ValueError:
                raise Stop(f"{path}: can't read {key!r}; its escapes aren't plain ones") from None
        if not value.strip():
            raise Stop(f"{path}: {key!r} is empty")
        found[key] = value
    if set(found) != {"name", "description"}:
        raise Stop(f"{path} needs both a name and a description")
    return found["name"], found["description"]


def check_upstream(cfg, files):
    """Stop on anything in upstream's tree that this procedure wasn't reviewed for. Returns upstream's manifest."""
    bad = []
    top = {p.split("/")[0] for p in files}
    for name in sorted(top - set(cfg["top_level"])):
        bad.append(f"new top-level name in upstream: {name}")
    for name in (OWN, RECORD, PORTABLE):
        if name in top:
            bad.append(f"upstream now has {name}, a name that the fork adds")
    for needed in NEEDED:
        if needed not in files:
            bad.append(f"missing from upstream: {needed}")
    if bad:
        raise Stop(*bad)

    skills = sorted(p for p in files if p.startswith("skills/") and p.endswith("/SKILL.md"))
    folders = {p.split("/")[1] for p in files if p.startswith("skills/") and p.count("/") > 1}
    blobs = read_blobs(files[p][1] for p in [MANIFEST, UPSTREAM_CATALOG, *skills])

    manifest = parse_json(blobs[files[MANIFEST][1]], MANIFEST)
    bad += [f"{MANIFEST}: new field: {key}" for key in sorted(set(manifest) - set(cfg["manifest_keys"]))]
    author, words = manifest.get("author"), manifest.get("keywords", [])
    texts = [manifest.get(key, "") for key in ("name", "description", "homepage", "repository", "license")]
    texts += author.values() if isinstance(author, dict) else [None]
    texts += words if isinstance(words, list) else [None]
    if not all(isinstance(text, str) and text.isprintable() for text in texts):
        raise Stop(*bad, f"{MANIFEST}: a field isn't plain one-line text")
    if manifest.get("name") != cfg["plugin"]:
        bad.append(f"{MANIFEST}: the plugin is no longer named {cfg['plugin']}")
    if not author.get("name") or set(author) - {"name", "email", "url"}:
        bad.append(f"{MANIFEST}: author isn't in the expected form")
    room = DESCRIPTION_LIMIT - len(f" {NOTICE}")
    if not 1 <= len(manifest.get("description", "")) <= room:
        bad.append(f"{MANIFEST}: description must have 1 to {room} characters, to leave room for the fork's notice")
    plugins = parse_json(blobs[files[UPSTREAM_CATALOG][1]], UPSTREAM_CATALOG).get("plugins")
    only = plugins[0] if isinstance(plugins, list) and len(plugins) == 1 else None
    if not isinstance(only, dict) or (only.get("name"), only.get("source")) != (cfg["plugin"], "./"):
        bad.append(f"{UPSTREAM_CATALOG}: upstream's plugin is no longer the whole repository")

    names = []
    for path in skills:
        if path.count("/") != 2:
            bad.append(f"skill is not directly under skills/: {path}")
            continue
        try:
            name, description = frontmatter(blobs[files[path][1]], path)
        except Stop as e:
            bad += e.reasons
            continue
        names.append(name)
        if len(f"{cfg['plugin']}:{name}") > 64:
            bad.append(f"{path}: plugin and skill name together exceed 64 characters")
        if len(description) > DESCRIPTION_LIMIT:
            bad.append(f"{path}: description is {len(description)} characters; the limit is {DESCRIPTION_LIMIT}")
    bad += [f"skill name used twice: {n}" for n in sorted(set(names)) if names.count(n) > 1]
    bad += [f"skill folder without SKILL.md: skills/{f}" for f in sorted(folders)
            if f"skills/{f}/SKILL.md" not in files]
    if not skills:
        bad.append("upstream has no skills")
    bad += path_problems([*files, RECORD, PORTABLE])
    if bad:
        raise Stop(*bad)
    return manifest


# ---------------------------------------------------------------- packages

def generated_files(cfg, manifest, files, tag, version, display, revision, test, kinds):
    """{path: bytes} for the files the fork writes. RELEASE.json is the same in all packages built together."""
    versioned = {"name": manifest["name"], "version": version}
    versioned |= {key: value for key, value in manifest.items() if key not in versioned}
    versioned["description"] += f" {NOTICE}"
    portable = {"$schema": SCHEMA_URL, **{key: value for key, value in versioned.items() if key in PORTABLE_KEYS},
                "extensions": {"com.openai": {"interface": display}}}
    source = cfg["tags"][tag]
    record = {
        "schema": 1,
        "name": cfg["plugin"],
        "version": version,
        "test_build": test,
        "upstream": {"repository": cfg["repository"], "tag": tag, "tag_object": source["object"],
                     "commit": source["commit"], "files": len(files), "bytes": sum(f[2] for f in files.values())},
        "repack": {"repository": cfg["fork"], "revision": revision},
        "packages": {kind: PACKAGES[kind] for kind in kinds},
    }
    made = {MANIFEST: versioned, PORTABLE: portable, RECORD: record}
    needed = {path for kind in kinds for paths in PACKAGES[kind].values() for path in paths}
    return {path: dump_json(doc) for path, doc in made.items() if path in needed}


def package_names(cfg, version, test, kinds):
    mark = "-TEST" if test else ""
    return {kind: f"{cfg['plugin']}-{version}{mark}{'' if kind in RELEASED else '-UNRELEASED'}-{kind}.zip"
            for kind in kinds}


def write_zip(path, entries):
    """entries: {path: (mode, bytes)}. Same input and same zlib give the same bytes."""
    with zipfile.ZipFile(path, "x", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name in sorted(entries):
            mode, data = entries[name]
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system, info.external_attr = 3, int(mode, 8) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)


def limit_problems(kind, name, zip_size, sizes):
    limit = LIMITS[kind]
    bad = [f"{name}: {what} is {got:,}; the limit is {limit[key]:,}" for key, what, got in (
        ("zip", "ZIP size", zip_size), ("files", "file count", len(sizes)),
        ("unpacked", "unpacked size", sum(sizes.values()))) if got > limit[key]]
    return bad + [f"{name}: {p} is {s:,} bytes; the limit for one file is {limit['entry']:,}"
                  for p, s in sizes.items() if s > limit["entry"]]


def check_zip(kind, path, files, expected):
    """Compare a ZIP with upstream's tree. Uses the IDs in the tree, not the bytes that the build read."""
    bad, sizes, same = [], {}, 0
    replaced, added = PACKAGES[kind]["replaced"], PACKAGES[kind]["added"]
    try:
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
            names = [i.filename for i in infos]
            bad += [f"{path.name}: listed twice: {n}" for n in sorted(set(names)) if names.count(n) > 1]
            bad += [f"{path.name}: missing: {n}" for n in sorted({*files, *added} - set(names))]
            bad += [f"{path.name}: unexpected: {n}" for n in sorted(set(names) - {*files, *added})]
            for info in infos:
                name, mode = info.filename, f"{info.external_attr >> 16:o}"
                sizes[name] = info.file_size
                if info.is_dir() or info.flag_bits & 1:
                    bad.append(f"{path.name}: folder entry or encrypted entry: {name}")
                    continue
                data = z.read(info)
                if name in replaced or name in added:
                    if data != expected[name] or mode != "100644":
                        bad.append(f"{path.name}: not what the fork should write: {name}")
                elif name in files:
                    if (mode, blob_id(data), len(data)) != files[name]:
                        bad.append(f"{path.name}: differs from upstream: {name}")
                    else:
                        same += 1
            if z.comment:
                bad.append(f"{path.name}: has a ZIP comment")
    except Exception as e:  # zipfile raises many kinds for a file it can't read; none of them may pass
        raise Stop(f"{path.name}: can't be read: {e!r}") from None
    bad += limit_problems(kind, path.name, path.stat().st_size, sizes)
    if bad:
        raise Stop(*bad)
    return {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "zip_bytes": path.stat().st_size, "unpacked_bytes": sum(sizes.values()), "files": len(sizes),
            "identical_to_upstream": same, "replaced": replaced, "added": added}


def clean_revision():
    """This fork's commit, once repack/ is shown to be exactly what that commit holds."""
    head = git("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    with tempfile.TemporaryDirectory() as tmp:  # a fresh index: the real one can be told to hide changes
        index = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        git("read-tree", head, env=index)
        changed = git("status", "--porcelain", "--untracked-files=all", "--ignored", "--", OWN, env=index)
    changed = changed.decode().splitlines()
    changed = [line for line in changed if "__pycache__/" not in line]
    if changed:
        raise Stop("repack/ differs from the commit: " + ", ".join(line[3:] for line in changed))
    return head


def plan(tag, test, kinds):
    """Everything a package is made from, with all checks on the inputs done."""
    cfg = load_upstream()
    rows = load_releases(cfg)
    if tag not in cfg["tags"]:
        raise Stop(f"{tag} is not recorded in upstream.json")
    if test:
        version, revision = next_version(tag, rows), None
        if rows and rows[-1]["tag"] == tag and rows[-1]["state"] == "candidate":
            version = rows[-1]["version"]
    else:
        if not rows or rows[-1]["tag"] != tag or rows[-1]["state"] != "candidate":
            raise Stop(f"the last row of releases.json is not a candidate for {tag}; "
                       "to check a published release, check out its repack-v<version> tag")
        version, revision = rows[-1]["version"], clean_revision()
    commit = cfg["tags"][tag]["commit"]
    files = read_tree(commit)
    manifest = check_upstream(cfg, files)
    display = load_display()
    generated = generated_files(cfg, manifest, files, tag, version, display, revision, test, kinds)
    return cfg, version, files, manifest, display, generated


def check_built(folder, tag, test, kinds=RELEASED):
    """Check a folder that `build` wrote. Anything but these packages, and a release's SHA256SUMS, stops."""
    cfg, version, files, manifest, display, generated = plan(tag, test, kinds)
    names = package_names(cfg, version, test, kinds)
    expected = sorted(names.values()) + (["SHA256SUMS"] if kinds == RELEASED else [])
    present = sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []
    if present != sorted(expected):
        raise Stop(f"{folder} must hold exactly {' and '.join(expected)}")
    results = [check_zip(kind, folder / name, files, generated) for kind, name in names.items()]
    sums = "".join(f"{r['sha256']}  {r['file']}\n" for r in sorted(results, key=lambda r: r["file"]))
    if kinds == RELEASED and (folder / "SHA256SUMS").read_bytes() != sums.encode():
        raise Stop("SHA256SUMS doesn't match the packages")
    return (cfg, version, files, manifest, display, generated), results


def archive_hashes(folder):
    """The hashes of a checked folder's files, as a row of releases.json records them."""
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir())}


def releases_on_main(cfg):
    """(commit, {version: row}) of releases.json on the fork's `main`, as GitHub has it now, not as this clone does."""
    url = f"https://github.com/{cfg['fork']}.git"
    main = git("ls-remote", "--exit-code", url, "refs/heads/main").decode().split("\t")[0]
    git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", url, main)
    rows = load_releases(cfg, git("cat-file", "blob", f"{main}:{OWN}/releases.json"))
    return main, {row["version"]: row for row in rows}


# ---------------------------------------------------------------- the marketplace branch

def branch_version(cfg, commit):
    """The version that a commit of the marketplace branch offers. None if its catalogs list no plugin."""
    files = read_tree(commit)
    manifest, catalog = files.get(f"plugins/{cfg['plugin']}/{MANIFEST}"), files.get(UPSTREAM_CATALOG)
    blobs = read_blobs(f[1] for f in (manifest, catalog) if f)
    if manifest:
        return parse_json(blobs[manifest[1]], "the branch's manifest").get("version", "")
    if catalog and parse_json(blobs[catalog[1]], "the branch's catalog").get("plugins") == []:
        return None
    raise Stop(f"{commit} is not a commit of the marketplace branch")


def catalogs(cfg, display, empty=False):
    """{path: bytes} of the catalogs for the released packages: Claude's, Codex's, or both."""
    source = f"./plugins/{cfg['plugin']}"
    claude = {"name": CATALOG_NAME, "owner": {"name": CATALOG_OWNER}, "plugins": [
        {"name": cfg["plugin"], "source": source, "description": display["longDescription"]}]}
    codex = {"name": CATALOG_NAME, "interface": {"displayName": display["displayName"]}, "plugins": [
        {"name": cfg["plugin"], "source": {"source": "local", "path": source},
         "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}, "category": display["category"]}]}
    if empty:
        claude["plugins"] = codex["plugins"] = []
    made = {"claude": (UPSTREAM_CATALOG, claude), "agent-plugins": (".agents/plugins/marketplace.json", codex)}
    return {path: dump_json(doc) for path, doc in (made[kind] for kind in RELEASED)}


def branch_commit(files, own, parent, message):
    """Make a commit from {path: (mode, blob id, size)} and the fork's own {path: bytes}. No ref moves.

    Not made with `git add`, because upstream's .gitattributes and .gitignore come along inside plugins/loom/ and could
    make `git add` change or skip files.
    """
    want = files | {p: ("100644", blob_id(data), len(data)) for p, data in own.items()}
    with tempfile.TemporaryDirectory() as tmp:
        index = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        for data in own.values():
            git("hash-object", "-w", "--no-filters", "--stdin", data=data)
        listing = "".join(f"{mode} {oid}\t{p}\0" for p, (mode, oid, _) in sorted(want.items()))
        git("update-index", "-z", "--index-info", data=listing.encode(), env=index)
        tree = git("write-tree", env=index).decode().strip()
    parents = [] if parent is None else ["-p", parent]
    commit = git("commit-tree", tree, *parents, data=message.encode()).decode().strip()
    if read_tree(commit) != want:
        raise Stop("the commit doesn't hold the checked files")
    return {"commit": commit, "parent": parent, "files": len(want)}


# ---------------------------------------------------------------- commands

def cmd_actions_off(args):
    """Stop unless Actions is off in the fork and no workflow has ever run there."""
    cfg = load_upstream()
    fork = f"repos/{cfg['fork']}"

    def get(endpoint, field):
        command = ["gh", "api", "--method", "GET", f"{fork}/{endpoint}"]
        try:
            run = subprocess.run(command, capture_output=True)  # noqa: S603
        except OSError as e:
            raise Stop(f"couldn't run gh: {e}") from None
        if run.returncode:
            raise Stop(f"couldn't read {endpoint}: {run.stderr.decode(errors='replace').strip()}")
        return parse_json(run.stdout, endpoint).get(field)

    enabled = get("actions/permissions", "enabled")
    time.sleep(args.pause)
    runs = get("actions/runs?per_page=1", "total_count")
    bad = []
    if enabled is not False:
        bad.append(f"Actions is not off in {cfg['fork']}: enabled reads {enabled!r}")
    if runs != 0 or isinstance(runs, bool):
        bad.append(f"{cfg['fork']} doesn't show zero workflow runs: total_count reads {runs!r}")
    if bad:
        raise Stop(*bad)
    return {"repository": cfg["fork"], "actions_enabled": False, "workflow_runs": 0}


def cmd_pick(args):
    """Read `git ls-remote --tags` output on stdin. Name the newest release; stop if a recorded tag moved."""
    cfg, objects, peeled, bad = load_upstream(), {}, {}, []
    for line in sys.stdin.read().splitlines():
        match = re.fullmatch(r"([0-9a-f]{40})\trefs/tags/(.+?)(\^\{\})?", line)
        if not match:
            raise Stop(f"unexpected line in the tag list: {line!r}")
        oid, tag, peel = match.groups()
        if not TAG.fullmatch(tag):
            bad.append(f"upstream has a tag outside the sdkX.Y.Z-uN form: {tag}")
        (peeled if peel else objects)[tag] = oid
    if not objects:
        raise Stop("the tag list is empty")
    for tag, entry in cfg["tags"].items():
        now = {"object": objects.get(tag), "commit": peeled.get(tag, objects.get(tag))}
        if now != entry:
            bad.append(f"recorded tag {tag} " + ("disappeared" if tag not in objects else "moved"))
    if bad:
        raise Stop(*bad)
    newest = max(objects, key=tag_key)
    return {"tag": newest, "object": objects[newest], "commit": peeled.get(newest, objects[newest]),
            "recorded": newest in cfg["tags"]}


def cmd_next_version(args):
    rows = load_releases(load_upstream())
    if rows and rows[-1]["state"] == "candidate":
        raise Stop(f"{rows[-1]['version']} is still a candidate; publish it, or mark it withdrawn first")
    return {"tag": args.tag, "version": next_version(args.tag, rows)}


def cmd_check_upstream(args):
    """Check upstream's files at a commit before it is merged or recorded."""
    files = read_tree(args.commit)
    check_upstream(load_upstream(), files)
    sizes = {p: f[2] for p, f in files.items()}
    bad = [r for kind in LIMITS for r in limit_problems(kind, f"upstream as {kind}", 0, sizes)]
    if bad:
        raise Stop(*bad)
    return {"commit": args.commit, "files": len(files), "bytes": sum(sizes.values()),
            "skills": sum(p.startswith("skills/") and p.endswith("/SKILL.md") for p in files)}


def cmd_check_fork(args):
    """Stop unless a fork commit is exactly an upstream commit's files plus repack/."""
    ours, theirs = read_tree(args.fork), read_tree(args.upstream)
    ours = {p: f for p, f in ours.items() if p.split("/")[0] != OWN}
    wrong = sorted(p for p in {*ours, *theirs} if ours.get(p) != theirs.get(p))
    if wrong:
        raise Stop(*(f"differs from upstream: {p}" for p in wrong))
    return {"fork": args.fork, "upstream": args.upstream, "identical_files": len(theirs)}


def cmd_build(args):
    kinds = (args.unreleased,) if args.unreleased else RELEASED
    out = Path(args.out).resolve()
    if out.exists():
        raise Stop(f"{out} already exists")
    if out.is_relative_to(ROOT):
        raise Stop("the output folder must be outside the repository")
    cfg, version, files, _manifest, _display, generated = plan(args.tag, args.test, kinds)
    blobs = read_blobs(f[1] for f in files.values())
    try:
        out.mkdir()
    except OSError as e:
        raise Stop(f"can't create {out}: {e.strerror}") from None
    for kind, name in package_names(cfg, version, args.test, kinds).items():
        entries = {p: (mode, blobs[oid]) for p, (mode, oid, _) in files.items()}
        for path in PACKAGES[kind]["replaced"] + PACKAGES[kind]["added"]:
            entries[path] = ("100644", generated[path])
        write_zip(out / name, entries)
    if kinds == RELEASED:
        sums = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in sorted(out.iterdir())]
        (out / "SHA256SUMS").write_bytes("".join(sums).encode())  # text mode would write CRLF on Windows
    result = {"version": version, "test_build": args.test, "released": kinds == RELEASED,
              "packages": check_built(out, args.tag, args.test, kinds)[1]}
    return result | ({"archives": archive_hashes(out)} if kinds == RELEASED else {})


def cmd_check(args):
    folder = Path(args.dir).resolve()
    (_, version, *_), results = check_built(folder, args.tag, test=False)
    return {"version": version, "packages": results, "archives": archive_hashes(folder)}


def cmd_check_approved(args):
    """Stop unless the fork's `main`, as GitHub has it now, still approves exactly these files for release.

    The approved hashes come from there and not from the folder, whose own SHA256SUMS can only vouch for itself.
    """
    folder = Path(args.dir).resolve()
    (cfg, version, *_), _ = check_built(folder, args.tag, test=False)
    main, rows = releases_on_main(cfg)
    row = rows.get(version)
    if not row or row["state"] != "candidate":
        raise Stop(f"{version} is " + (row["state"] if row else "not recorded") + f" on main ({main}), not a candidate")
    if not row["archives"]:
        raise Stop(f"{version} has no archives on main ({main}), so no approval is recorded")
    built, approved = archive_hashes(folder), row["archives"]
    wrong = sorted(name for name in {*built, *approved} if built.get(name) != approved.get(name))
    if wrong:
        raise Stop(*(f"not the file that main ({main}) records as approved: {name}" for name in wrong))
    return {"version": version, "main": main, "state": row["state"], "approved": approved}


def cmd_marketplace_commit(args):
    """Make the commit of the marketplace branch that offers a release. No ref moves and nothing is pushed."""
    (cfg, version, files, _, display, generated), _ = check_built(Path(args.dir).resolve(), args.tag, test=False)
    if args.parent is not None:
        found = branch_version(cfg, args.parent)
        if found is not None and (not number(found) or number(found) >= number(version)):
            raise Stop(f"{version} doesn't advance the marketplace branch from {found!r}")
    prefix = f"plugins/{cfg['plugin']}"
    own = {f"{prefix}/{p}": data for p, data in generated.items()} | catalogs(cfg, display)
    message = f"Release {cfg['plugin']} {version}\n\nUpstream {cfg['repository']} {args.tag}\n"
    files = {f"{prefix}/{p}": f for p, f in files.items()}
    return {"version": version} | branch_commit(files, own, args.parent, message)


def cmd_marketplace_withdraw(args):
    """Make the commit that takes this version back from the branch's tip. No ref moves and nothing is pushed.

    It goes back to the newest earlier version on the branch that is still `published` on the fork's `main`, or to no
    plugin at all if there is none, as after the first release.
    """
    cfg = load_upstream()
    now = branch_version(cfg, args.parent)
    if now != args.version or not number(now):
        raise Stop(f"{args.parent} offers {now or 'no plugin'}, not {args.version!r}")
    main, rows = releases_on_main(cfg)
    files, own, back = {}, catalogs(cfg, load_display(), empty=True), None
    for commit in git("rev-list", args.parent).decode().split():
        found = branch_version(cfg, commit)
        if found in rows and rows[found]["state"] == "published" and number(found) < number(now):
            files, own, back = read_tree(commit), {}, found
            break
    message = f"Withdraw {cfg['plugin']} {now}; offer {back or 'no plugin'}\n"
    return {"withdrawn": now, "offers": back, "main": main} | branch_commit(files, own, args.parent, message)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, run, help_text, *options):
        p = sub.add_parser(name, help=help_text)
        for flags, kw in options:
            p.add_argument(flags, **kw)
        p.set_defaults(run=run)

    tag = ("--tag", {"required": True, "help": "upstream tag, recorded in upstream.json"})
    folder = ("--dir", {"required": True, "help": "folder that `build` wrote"})
    test = ("--test", {"action": "store_true", "help": "needs no candidate row or clean repack/; names say TEST"})
    add("actions-off", cmd_actions_off, "stop unless Actions is off and nothing has run",
        ("--pause", {"type": float, "default": 5, "help": "seconds between the two reads"}))
    add("pick", cmd_pick, "name upstream's newest release from `git ls-remote --tags` output on stdin")
    add("next-version", cmd_next_version, "the version that the rule gives for a tag",
        ("--tag", {"required": True, "help": "upstream tag"}))
    add("check-upstream", cmd_check_upstream, "check upstream's files at a commit",
        ("--commit", {"required": True, "help": "full commit ID"}))
    add("check-fork", cmd_check_fork, "stop if the fork changed an upstream file",
        ("--fork", {"required": True, "help": "full commit ID in the fork"}),
        ("--upstream", {"required": True, "help": "full commit ID of the upstream files it carries"}))
    add("build", cmd_build, "write a release's packages and SHA256SUMS, then check them", tag, test,
        ("--unreleased", {"choices": UNRELEASED, "help": "write this package alone, which no release holds yet"}),
        ("--out", {"required": True, "help": "new folder outside the repository"}))
    add("check", cmd_check, "check built packages against Git", tag, folder)
    add("check-approved", cmd_check_approved, "stop unless main on GitHub approves exactly these files", tag, folder)
    add("marketplace-commit", cmd_marketplace_commit, "make the marketplace commit; moves no ref", tag, folder,
        ("--parent", {"help": "full commit ID of the branch's tip; leave out only for the first release"}))
    add("marketplace-withdraw", cmd_marketplace_withdraw, "make the commit that takes a release back; moves no ref",
        ("--version", {"required": True, "help": "the version to withdraw, which the branch must offer now"}),
        ("--parent", {"required": True, "help": "full commit ID of the branch's tip"}))
    args = parser.parse_args(argv)
    try:
        print(json.dumps(args.run(args), indent=2))
    except Stop as e:
        for reason in e.reasons:
            print(f"stop: {printable(reason)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
