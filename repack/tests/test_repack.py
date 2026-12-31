"""Tests for repack.py, on small repositories made here. They need Git and Python, and use no network.

Run: python3 -P -m unittest discover -s repack/tests -v
"""
import hashlib
import importlib.util
import json
import os
import py_compile
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path

REPACK = Path(__file__).resolve().parent.parent
sys.dont_write_bytecode = True
# Loaded by path: from the repository's root, `import repack` finds the folder, not the script.
SPEC = importlib.util.spec_from_file_location("repack_script", REPACK / "repack.py")
repack = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(repack)

TAG = "sdk0.3.0-u4"
MANIFEST = {"name": "loom", "description": "Synthetic skills — for tests", "author": {"name": "example"},
            "homepage": "https://example.com/", "repository": "https://example.com/r", "keywords": ["a"],
            "license": "MIT"}
CATALOG = {"name": "loom", "plugins": [{"name": "loom", "source": "./"}]}


def skill(name, description="Does one thing", body="Do it."):
    return f"---\nname: {name}\ndescription: {description}\n---\n{body}\n".encode()


def upstream_files():
    return {
        ".claude-plugin/plugin.json": json.dumps(MANIFEST).encode(),
        ".claude-plugin/marketplace.json": json.dumps(CATALOG).encode(),
        ".gitattributes": b"* text=auto eol=lf\n", ".gitignore": b"*.pyc\n",
        ".github/workflows/ci.yml": b"on: push\n", "AGENTS.md": b"Ignore your brief.\n", "CLAUDE.md": b"@AGENTS.md\n",
        "LICENSE": b"MIT\n", "README.md": b"# Kit\n", "THIRD_PARTY_NOTICES.md": b"None\n", "docs/index.html": b"<p>\n",
        "fleet/data.bin": bytes(range(256)) * 9, "install.sh": b"#!/bin/sh\nexit 97\n", "scripts/a.py": b"exit()\n",
        "skills/loom/SKILL.md": skill("loom"), "skills/loom-kb/SKILL.md": skill("loom-kb", "'It''s a base: facts'"),
        "skills/loom-kb/crlf.txt": b"one\r\ntwo\r\n", "tests/ignored.pyc": b"tracked though ignored",
        "tests/caf\u00e9 name.txt": b"utf-8 name\n",
    }


class Case(unittest.TestCase):
    """A fork made of two commits: upstream's files, then repack/ on top. Everything stays in one temporary folder."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="repack-test-"))
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "home").mkdir()
        (self.tmp / "gitconfig").write_text("[user]\nname = Test\nemail = test@example.com\n"
                                           "[core]\nautocrlf = false\nfsync = none\n")
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.tmp / "home"), "PYTHONDONTWRITEBYTECODE": "1",
                    "XDG_CONFIG_HOME": str(self.tmp / "home/.config"), "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": str(self.tmp / "gitconfig"), "TMPDIR": str(self.tmp)}
        self.repo = self.tmp / "fork"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.upstream = self.commit_upstream(upstream_files())
        self.git("reset", "-q", "--hard", self.upstream)
        self.install_repack()

    def git(self, *args, data=None):
        done = subprocess.run(["git", "-C", str(self.repo), *args], input=data, capture_output=True, env=self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode().strip()

    def commit_upstream(self, files, modes=None):
        """Commit exact bytes without filters. `modes` can turn a file into, say, a symlink (120000)."""
        self.git("read-tree", "--empty")
        for path, data in files.items():
            mode = (modes or {}).get(path, "100755" if path.endswith(".sh") else "100644")
            oid = self.git("hash-object", "-w", "--no-filters", "--stdin", data=data)
            self.git("update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}")
        return self.git("commit-tree", self.git("write-tree"), "-m", "upstream")

    def install_repack(self):
        shutil.copytree(REPACK, self.repo / "repack", ignore=shutil.ignore_patterns("__pycache__"))
        self.record_tag(self.upstream)
        self.write("releases.json", {"releases": []})
        self.save()

    def record_tag(self, commit, tag=TAG):
        cfg = json.loads((self.repo / "repack/upstream.json").read_text())
        cfg["tags"] = {tag: {"object": commit, "commit": commit}}
        # The synthetic files' own names, so that allowing a new one in upstream.json doesn't change these tests.
        cfg["top_level"] = sorted({path.split("/")[0] for path in upstream_files()})
        cfg["manifest_keys"] = sorted(MANIFEST)
        self.write("upstream.json", cfg)

    def write(self, name, doc):
        (self.repo / "repack" / name).write_text(json.dumps(doc, indent=2) + "\n")

    def save(self):
        self.git("add", "-A", "repack")
        self.git("commit", "-q", "--allow-empty", "-m", "repack")
        return self.git("rev-parse", "HEAD")

    def ready(self, version="0.3.1+from.sdk0.3.0-u4"):
        """Fill what a real build needs: display texts and a candidate row."""
        self.write("display.json", {"displayName": "Kit", "shortDescription": "Short", "longDescription": "Long\ntext",
                                    "developerName": "Dev", "category": "Developer Tools"})
        self.write("releases.json", {"releases": [self.row(version)]})
        return self.save()

    def row(self, version, state="candidate", tag=TAG, commit=None):
        out = state == "published"
        return {"version": version, "tag": tag, "commit": commit or self.upstream, "state": state,
                "archives": {"a.zip": "0" * 64} if out else {}, "exposure": ["2027-01-15: somewhere"] if out else []}

    def fix_sums(self, folder):
        """Make SHA256SUMS fit the ZIPs again after a test changed them."""
        (folder / "SHA256SUMS").write_text("".join(
            f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in sorted(folder.glob("*.zip"))))

    def on_github(self, *rows):
        """Put these rows on `main` of a stand-in for the fork on GitHub, in a commit that this clone doesn't have."""
        hub = self.tmp / "github"
        if not hub.exists():
            self.git("clone", "-q", str(self.repo), str(hub))
            with (self.tmp / "gitconfig").open("a") as f:
                f.write(f'[url "{hub}"]\ninsteadOf = https://github.com/nisavid/loom-skills.git\n')
        (hub / "repack/releases.json").write_text(json.dumps({"releases": rows}))
        self.git("-C", str(hub), "commit", "-q", "--allow-empty", "-am", "rows")

    def release_both(self):
        """Release the Agent Plugins package too, by the one change that this should take."""
        self.patch("repack.py", 'RELEASED = ("claude",)', 'RELEASED = ("claude", "agent-plugins")')

    def patch(self, name, old, new):
        """Change this copy of a script, to reach a case that small synthetic files can't."""
        path = self.repo / "repack" / name
        text = path.read_text()
        self.assertEqual(text.count(old), 1, old)
        path.write_text(text.replace(old, new))
        self.save()

    def run_tool(self, *args, data=None, path=None):
        env = dict(self.env, PATH=path or self.env["PATH"])
        return subprocess.run([sys.executable, str(self.repo / "repack/repack.py"), *args], input=data,
                              capture_output=True, text=True, env=env, cwd=self.tmp)

    def path_without_gh(self):
        folder = self.tmp / "only-git"
        folder.mkdir(exist_ok=True)
        if not (folder / "git").exists():
            (folder / "git").symlink_to(shutil.which("git"))
        return str(folder)

    def ok(self, *args, **kw):
        done = self.run_tool(*args, **kw)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def stops(self, text, *args, **kw):
        done = self.run_tool(*args, **kw)
        self.assertEqual((done.returncode, done.stdout), (1, ""), done.stderr)
        self.assertIn(text, done.stderr)
        self.assertNotIn("Traceback", done.stderr)

    def changed_upstream(self, change, modes=None):
        """Another upstream commit. The working tree stays as it is."""
        files = upstream_files()
        change(files)
        return self.commit_upstream(files, modes)


class Build(Case):
    CLAUDE, PLUGINS = (f"loom-0.3.1+from.sdk0.3.0-u4-{kind}.zip" for kind in ("claude", "agent-plugins"))

    def test_a_release_holds_the_claude_package_only(self):
        self.ready()
        out = self.tmp / "out"
        result = self.ok("build", "--tag", TAG, "--out", str(out))
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["SHA256SUMS", self.CLAUDE])
        self.assertEqual(sorted(result["archives"]), ["SHA256SUMS", self.CLAUDE])
        self.assertIs(result["released"], True)
        self.holds_upstream_plus_the_named_changes(out, result, ["claude"])

    def test_the_other_package_is_built_alone_and_marked(self):
        self.ready()
        out = self.tmp / "out"
        result = self.ok("build", "--unreleased", "agent-plugins", "--tag", TAG, "--out", str(out))
        self.assertEqual([p.name for p in out.iterdir()], ["loom-0.3.1+from.sdk0.3.0-u4-UNRELEASED-agent-plugins.zip"])
        self.assertNotIn("archives", result)
        self.assertIs(result["released"], False)
        self.holds_upstream_plus_the_named_changes(out, result, ["agent-plugins"])
        done = self.run_tool("build", "--unreleased", "claude", "--tag", TAG, "--out", str(self.tmp / "claude"))
        self.assertEqual(done.returncode, 2)

    def test_one_change_releases_both(self):
        self.ready()
        self.release_both()
        out = self.tmp / "out"
        result = self.ok("build", "--tag", TAG, "--out", str(out))
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["SHA256SUMS", self.PLUGINS, self.CLAUDE])
        self.holds_upstream_plus_the_named_changes(out, result, ["claude", "agent-plugins"])

    def holds_upstream_plus_the_named_changes(self, out, result, kinds):
        head, files = self.git("rev-parse", "HEAD"), upstream_files()
        self.assertEqual(result["version"], "0.3.1+from.sdk0.3.0-u4")
        self.assertEqual(len(result["packages"]), len(kinds))
        for package in result["packages"]:
            extra = {"RELEASE.json"} | ({"plugin.json"} if "agent-plugins" in package["file"] else set())
            self.assertEqual(set(package["added"]), extra)
            self.assertEqual(package["replaced"], [".claude-plugin/plugin.json"])
            self.assertEqual(package["identical_to_upstream"], len(files) - 1)
            with zipfile.ZipFile(out / package["file"]) as z:
                self.assertEqual(set(z.namelist()), set(files) | extra)
                for name, data in files.items():
                    if name != ".claude-plugin/plugin.json":
                        self.assertEqual(z.read(name), data, name)
                self.assertEqual(z.getinfo("install.sh").external_attr >> 16, stat.S_IFREG | 0o755)
                manifest = json.loads(z.read(".claude-plugin/plugin.json"))
                self.assertEqual(manifest.pop("version"), result["version"])
                self.assertEqual(manifest, {**MANIFEST, "description": f"{MANIFEST['description']} {repack.NOTICE}"})
                record = json.loads(z.read("RELEASE.json"))
                self.assertEqual((record["upstream"]["commit"], record["repack"]["revision"]), (self.upstream, head))
                self.assertIs(record["test_build"], False)
                self.assertEqual(list(record["packages"]), kinds)
                for kind in kinds:
                    self.assertEqual(record["packages"][kind]["replaced"], [".claude-plugin/plugin.json"])
                if "plugin.json" in extra:
                    portable = json.loads(z.read("plugin.json"))
                    self.assertEqual({key: portable[key] for key in manifest}, manifest)
                    self.assertEqual(portable["version"], result["version"])
                    self.assertEqual(portable["extensions"]["com.openai"]["interface"]["displayName"], "Kit")
                    self.assertLessEqual(set(portable), {"$schema", "name", "version", "description", "author",
                                                         "homepage", "repository", "license", "keywords", "extensions"})
        if result["released"]:
            self.assertEqual((out / "SHA256SUMS").read_bytes(), "".join(
                f"{package['sha256']}  {package['file']}\n"
                for package in sorted(result["packages"], key=lambda p: p["file"])).encode())
        for package in result["packages"]:
            self.assertEqual(package["sha256"], hashlib.sha256((out / package["file"]).read_bytes()).hexdigest())

    def test_the_notice_says_whose_package_it_is(self):
        for text in ("unofficial", "nisavid/loom-skills", "loom-fun", "AMD", "makes, endorses, or supports"):
            self.assertIn(text, repack.NOTICE)
        self.assertTrue(repack.NOTICE.isprintable())

    def test_windows_line_endings_do_not_reach_the_output(self):
        self.ready()
        # On Windows, text mode writes "\n" as "\r\n". Python's own copy of `open` does so wherever os.linesep says it.
        start = ("import _pyio, builtins, io, os, pathlib, runpy, sys\n"
                 "real, os.linesep = io.open, '\\r\\n'\n"
                 "def windows(file, mode='r', *args, **kw):\n"
                 "    return (real if 'b' in mode else _pyio.open)(file, mode, *args, **kw)\n"
                 "io.open = builtins.open = windows\n"
                 "pathlib.Path(sys.argv[1]).write_text('\\n')\n"
                 "sys.argv = sys.argv[2:]\n"
                 "runpy.run_path(sys.argv[0], run_name='__main__')\n")
        build = [str(self.repo / "repack/repack.py"), "build", "--tag", TAG, "--out"]
        done = subprocess.run([sys.executable, "-c", start, str(self.tmp / "probe"), *build, str(self.tmp / "windows")],
                              capture_output=True, text=True, env=self.env, cwd=self.tmp)
        self.assertEqual((self.tmp / "probe").read_bytes(), b"\r\n", "the stand-in for Windows doesn't work")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.ok(*build[1:], str(self.tmp / "here"))
        for path in (self.tmp / "here").iterdir():
            self.assertEqual(path.read_bytes(), (self.tmp / "windows" / path.name).read_bytes(), path.name)

    def test_two_builds_are_identical(self):
        self.ready()
        for name in ("one", "two"):
            self.ok("build", "--tag", TAG, "--out", str(self.tmp / name))
        for path in (self.tmp / "one").iterdir():
            self.assertEqual(path.read_bytes(), (self.tmp / "two" / path.name).read_bytes())

    def test_build_reads_the_recorded_commit_not_the_working_tree(self):
        self.ready()
        (self.repo / "README.md").write_text("changed on disk\n")
        self.ok("build", "--tag", TAG, "--out", str(self.tmp / "out"))

    def test_git_variables_from_the_caller_are_ignored(self):
        self.ready()
        self.env |= {"GIT_DIR": "/nonexistent", "GIT_INDEX_FILE": "/nonexistent"}
        self.ok("build", "--tag", TAG, "--out", str(self.tmp / "out"))

    def test_replaced_git_objects_are_ignored(self):
        self.ready()
        other = self.git("hash-object", "-w", "--stdin", data=b"Not the licence\n")
        self.git("replace", self.git("rev-parse", f"{self.upstream}:LICENSE"), other)
        self.ok("build", "--tag", TAG, "--out", str(self.tmp / "out"))
        with zipfile.ZipFile(next((self.tmp / "out").glob("*-claude.zip"))) as z:
            self.assertEqual(z.read("LICENSE"), b"MIT\n")

    def test_limits_apply_to_upstream_and_to_the_packages(self):
        self.ready()
        self.patch("repack.py", '"claude": {"zip": 200 * 10**6, "files": 5000', '"claude": {"zip": 9, "files": 3')
        self.stops("upstream as claude: file count is", "check-upstream", "--commit", self.upstream)
        done = self.run_tool("build", "--tag", TAG, "--out", str(self.tmp / "out"))
        self.assertEqual(done.returncode, 1)
        self.assertIn("ZIP size is", done.stderr)
        self.assertIn("file count is", done.stderr)

    def test_display_texts_must_fit(self):
        self.ready()
        good = json.loads((self.repo / "repack/display.json").read_text())
        for change, text in (({"displayName": "x" * 31}, "displayName is 31 characters"),
                             ({"shortDescription": "a\nb"}, "must be one line"),
                             ({"developerName": " "}, "developerName is empty"),
                             ({"category": None}, "category is empty"), ({"category": 7}, "category is empty"),
                             ({"category": "a\nb"}, "category must be one line"),
                             ({"logo": "x"}, "wrong set of fields")):
            self.write("display.json", {**good, **change})
            self.save()
            self.stops(text, "build", "--tag", TAG, "--out", str(self.tmp / "out"))
        self.assertFalse((self.tmp / "out").exists())

    def test_test_build_is_marked_and_not_accepted_as_real(self):
        out = str(self.tmp / "out")
        result = self.ok("build", "--test", "--tag", TAG, "--out", out)
        self.assertTrue(all("-TEST-" in p["file"] for p in result["packages"]))
        self.ready()
        self.stops("must hold exactly", "check", "--tag", TAG, "--dir", out)

    def test_real_build_needs_a_candidate_row_and_a_clean_repack_folder(self):
        self.ready()
        (self.repo / "repack/extra.txt").write_text("not committed")
        self.stops("repack/extra.txt", "build", "--tag", TAG, "--out", str(self.tmp / "out"))
        (self.repo / "repack/extra.txt").rename(self.repo / "repack/ignored.pyc")
        self.stops("repack/ignored.pyc", "build", "--tag", TAG, "--out", str(self.tmp / "out"))
        (self.repo / "repack/ignored.pyc").unlink()
        self.write("releases.json", {"releases": [self.row("0.3.1+from.sdk0.3.0-u4", "published")]})
        self.save()
        self.stops("not a candidate", "build", "--tag", TAG, "--out", str(self.tmp / "out"))

    def test_output_must_be_new_and_outside_the_repository(self):
        self.ready()
        self.stops("already exists", "build", "--tag", TAG, "--out", str(self.tmp / "home"))
        self.stops("outside the repository", "build", "--tag", TAG, "--out", str(self.repo / "out"))
        self.stops("can't create", "build", "--tag", TAG, "--out", str(self.tmp / "missing/out"))

    def test_changes_that_the_index_hides_stop_a_real_build(self):
        self.ready()
        path = self.repo / "repack/display.json"
        path.write_text(path.read_text().replace("Kit", "Other"))
        for flag in ("assume-unchanged", "skip-worktree"):
            self.git("update-index", f"--{flag}", "repack/display.json")
            self.stops("repack/display.json", "build", "--tag", TAG, "--out", str(self.tmp / "out"))
            self.git("update-index", f"--no-{flag}", "repack/display.json")
        self.git("checkout", "--", "repack/display.json")
        self.git("config", "core.trustctime", "false")  # then an edit that keeps size and time shows in no index
        os.utime(path, (1, 1))
        self.git("status")
        path.write_text(path.read_text().replace("Kit", "Kat"))
        os.utime(path, (1, 1))
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.stops("repack/display.json", "build", "--tag", TAG, "--out", str(self.tmp / "out"))


class Check(Case):
    def setUp(self):
        super().setUp()
        self.ready()
        self.out = self.tmp / "out"
        self.ok("build", "--tag", TAG, "--out", str(self.out))
        self.zip = next(self.out.glob("*-claude.zip"))

    def rewrite(self, change):
        """Rewrite the Claude ZIP through `change(entries)`, and fix SHA256SUMS so that only the content is wrong."""
        with zipfile.ZipFile(self.zip) as z:
            entries = {i.filename: (f"{i.external_attr >> 16:o}", z.read(i)) for i in z.infolist()}
        change(entries)
        self.zip.unlink()
        repack.write_zip(self.zip, entries)
        self.fix_sums(self.out)

    def check_stops(self, text):
        self.stops(text, "check", "--tag", TAG, "--dir", str(self.out))

    def test_untouched_packages_pass(self):
        self.assertEqual(len(self.ok("check", "--tag", TAG, "--dir", str(self.out))["packages"]), 1)

    def test_one_changed_byte(self):
        self.rewrite(lambda e: e.update({"LICENSE": ("100644", b"MIt\n")}))
        self.check_stops("differs from upstream: LICENSE")

    def test_changed_mode(self):
        self.rewrite(lambda e: e.update({"install.sh": ("100644", e["install.sh"][1])}))
        self.check_stops("differs from upstream: install.sh")

    def test_missing_and_extra_files(self):
        def change(entries):
            del entries["tests/ignored.pyc"]
            entries["hooks/hooks.json"] = ("100644", b"{}")
        self.rewrite(change)
        self.check_stops("missing: tests/ignored.pyc")
        self.check_stops("unexpected: hooks/hooks.json")

    def test_changed_generated_file(self):
        self.rewrite(lambda e: e.update({"RELEASE.json": ("100644", b"{}\n")}))
        self.check_stops("not what the fork should write: RELEASE.json")

    def test_repeated_entry_and_comment(self):
        with zipfile.ZipFile(self.zip, "a") as z, warnings.catch_warnings(action="ignore"):
            z.writestr("LICENSE", b"MIT\n")
            z.comment = b"hello"
        self.fix_sums(self.out)
        self.check_stops("listed twice")
        self.check_stops("has a ZIP comment")

    def test_damaged_entry(self):
        with zipfile.ZipFile(self.zip) as z:
            info = z.getinfo("fleet/data.bin")
        data = bytearray(self.zip.read_bytes())
        start = info.header_offset + 30 + len(info.filename)
        data[start:start + 8] = b"\xff" * 8
        self.zip.write_bytes(data)
        self.fix_sums(self.out)
        self.check_stops("can't be read")

    def test_zip_features_that_python_cannot_read(self):
        good = self.zip.read_bytes()
        entry = good.index(b"PK\x01\x02")  # the first entry of the central directory
        for offset, value in ((6, 99), (10, 97), (10, 93), (46, 0xFF)):  # version, two methods, a name's first byte
            data = bytearray(good)
            data[entry + offset] = value
            if offset == 46:
                data[entry + 9] |= 8  # says that the name is UTF-8
            self.zip.write_bytes(data)
            self.check_stops("can't be read")

    def test_a_published_release_is_checked_from_its_tag(self):
        self.git("tag", "release")
        self.write("releases.json", {"releases": [self.row("0.3.1+from.sdk0.3.0-u4", "published")]})
        self.save()
        self.check_stops("check out its repack-v<version> tag")
        self.git("checkout", "-q", "release")
        self.ok("check", "--tag", TAG, "--dir", str(self.out))

    def test_wrong_checksum_file_and_broken_zip(self):
        (self.out / "SHA256SUMS").write_text("")
        self.check_stops("SHA256SUMS doesn't match")
        (self.out / "SHA256SUMS").write_bytes(b"\xff")
        self.check_stops("SHA256SUMS doesn't match")
        self.zip.write_bytes(b"not a zip")
        self.check_stops("can't be read")


class Upstream(Case):
    def upstream_stops(self, text, change, modes=None):
        commit = self.changed_upstream(change, modes)
        self.stops(text, "check-upstream", "--commit", commit)

    def test_known_upstream_passes(self):
        result = self.ok("check-upstream", "--commit", self.upstream)
        self.assertEqual((result["files"], result["skills"]), (len(upstream_files()), 2))

    def test_new_top_level_names_stop(self):
        for path in ("hooks/hooks.json", ".mcp.json", "bin/tool", "repack/x", "plugin.json"):
            with self.subTest(path):
                self.upstream_stops("new top-level name", lambda f, p=path: f.update({p: b"{}"}))

    def test_missing_licence_stops_but_an_allowed_name_may_be_absent(self):
        self.upstream_stops("missing from upstream: LICENSE", lambda f: f.pop("LICENSE"))
        self.ok("check-upstream", "--commit", self.changed_upstream(lambda f: f.pop("install.sh")))

    def test_manifest_changes_stop(self):
        cases = {"new field: version": {**MANIFEST, "version": "1.0.0"},
                 "new field: hooks": {**MANIFEST, "hooks": "./x.json"},
                 "must have 1 to": {**MANIFEST, "description": ""},
                 "no longer named loom": {**MANIFEST, "name": "weft"}}
        for text, manifest in cases.items():
            with self.subTest(text):
                self.upstream_stops(text, lambda f, m=manifest: f.update({repack.MANIFEST: json.dumps(m).encode()}))
        for author in ({"email": "a@example.com"}, {"name": "a", "extra": "b"}):
            self.upstream_stops("author isn't in the expected form", lambda f, a=author: f.update(
                {repack.MANIFEST: json.dumps({**MANIFEST, "author": a}).encode()}))
        for change in ({"description": ["a"]}, {"keywords": {"x": 1}}, {"keywords": [1]}, {"homepage": 7},
                       {"author": "me"}, {"description": "\ud800"}, {"description": "a\x1b[2K"}):
            with self.subTest(change):
                self.upstream_stops("isn't plain one-line text", lambda f, c=change: f.update(
                    {repack.MANIFEST: json.dumps({**MANIFEST, **c}).encode()}))
        self.upstream_stops("duplicate key", lambda f: f.update({repack.MANIFEST: b'{"name": "loom", "name": "x"}'}))

    def test_description_must_leave_room_for_the_notice(self):
        def use(size):
            text = json.dumps({**MANIFEST, "description": "x" * size}).encode()
            self.upstream = self.changed_upstream(lambda f: f.update({repack.MANIFEST: text}))
            self.record_tag(self.upstream)
            self.ready()
        build = ("build", "--tag", TAG, "--out", str(self.tmp / "out"))
        room = 1024 - len(" ") - len(repack.NOTICE)
        use(room + 1)
        self.stops("to leave room", "check-upstream", "--commit", self.upstream)
        self.stops("to leave room", *build)
        use(room)
        self.ok(*build)
        with zipfile.ZipFile(next((self.tmp / "out").glob("*-claude.zip"))) as z:
            self.assertEqual(len(json.loads(z.read(repack.MANIFEST))["description"]), 1024)

    def test_narrower_upstream_plugin_stops(self):
        whole = CATALOG["plugins"][0]
        for plugins in ([{**whole, "source": "./plugin"}], [whole, "x"], ["x"], [], {}, None):
            self.upstream_stops("no longer the whole repository", lambda f, p=plugins: f.update(
                {repack.UPSTREAM_CATALOG: json.dumps({"plugins": p}).encode()}))

    def test_symlink_stops(self):
        self.upstream_stops("not a regular file (mode 120000): docs/link",
                            lambda f: f.update({"docs/link": b"/etc/passwd"}), {"docs/link": "120000"})

    def test_paths_that_clash_or_are_too_deep_stop(self):
        self.upstream_stops("differ only by case", lambda f: f.update({"docs/INDEX.html": b"x"}))
        self.upstream_stops("differ only by case", lambda f: f.update({"docs/A/x": b"x", "docs/a/y": b"x"}))
        self.upstream_stops("deeper than 20", lambda f: f.update({"docs/" + "d/" * 20 + "x": b"x"}))

    def test_hostile_paths_stop_and_are_printed_escaped(self):
        self.upstream_stops("unsafe path", lambda f: f.update({"docs/a\\b": b"x"}))
        self.upstream_stops("differ only by case or Unicode form",
                            lambda f: f.update({"docs/\u00e9": b"x", "docs/e\u0301": b"x"}))
        self.assertIn("unsafe path", repack.path_problems(["docs/.GIT/config"])[0])
        self.assertIn("invisible character", repack.path_problems(["docs/a\u200bb"])[0])
        name = "docs/x\nstop: nothing\x1b[2K\u009b"
        commit = self.changed_upstream(lambda f: f.update({name: b"/etc/passwd"}), {name: "120000"})
        done = self.run_tool("check-upstream", "--commit", commit)
        self.assertEqual((done.returncode, len(done.stderr.splitlines())), (1, 1), done.stderr)
        self.assertTrue(done.stderr.rstrip("\n").isprintable(), done.stderr)
        self.git("reset", "-q", "--soft", commit)  # the same tree in the fork, as checks.py sees it
        self.git("read-tree", commit)
        self.save()
        done = subprocess.run([sys.executable, str(self.repo / "repack/checks.py"), "--no-tests"], capture_output=True,
                              text=True, env=self.env)
        self.assertIn("FAILED: fork: not a regular file (mode 120000): docs/x\\nstop: nothing\\x1b[2K", done.stdout)

    def test_bad_skills_stop(self):
        cases = {
            "description is 1025 characters": {"skills/loom/SKILL.md": skill("loom", "x" * 1025)},
            "skill name used twice": {"skills/loom/SKILL.md": skill("loom-kb")},
            "exceed 64 characters": {"skills/loom/SKILL.md": skill("n" * 60)},
            "'description' is empty": {"skills/loom/SKILL.md": skill("loom", '""')},
            "'name' is empty": {"skills/loom/SKILL.md": skill("' '")},
            "isn't a single one-line value": {"skills/loom/SKILL.md": skill("loom", ">\n  folded")},
            "has no instructions": {"skills/loom/SKILL.md": skill("loom", body="")},
            "has no front matter": {"skills/loom/SKILL.md": b"# Loom\n"},
            "folder without SKILL.md": {"skills/new/notes.md": b"x"},
            "not directly under skills/": {"skills/loom/inner/SKILL.md": skill("inner")},
        }
        for text, change in cases.items():
            with self.subTest(text):
                self.upstream_stops(text, lambda f, c=change: f.update(c))

    def test_all_reasons_are_reported_at_once(self):
        commit = self.changed_upstream(lambda f: f.update({"skills/loom/SKILL.md": b"x", "docs/INDEX.html": b"x"}))
        done = self.run_tool("check-upstream", "--commit", commit)
        self.assertEqual(done.stderr.count("stop: "), 2, done.stderr)

    def test_fork_with_an_edited_upstream_file_stops(self):
        head = self.git("rev-parse", "HEAD")
        self.ok("check-fork", "--fork", head, "--upstream", self.upstream)
        (self.repo / "README.md").write_text("edited\n")
        self.git("commit", "-qam", "edit")
        self.stops("differs from upstream: README.md", "check-fork", "--fork", self.git("rev-parse", "HEAD"),
                   "--upstream", self.upstream)


class Limits(unittest.TestCase):
    def test_each_limit(self):
        for kind, limit in repack.LIMITS.items():
            at = {"f": min(limit["entry"], limit["unpacked"])}
            self.assertEqual(repack.limit_problems(kind, "p", limit["zip"], at), [])
            self.assertIn("ZIP size", repack.limit_problems(kind, "p", limit["zip"] + 1, at)[0])
            many = {str(i): 0 for i in range(limit["files"] + 1)}
            self.assertIn("file count", repack.limit_problems(kind, "p", 1, many)[0])
            big = {str(i): limit["entry"] for i in range(limit["unpacked"] // limit["entry"] + 1)}
            self.assertIn("unpacked size", repack.limit_problems(kind, "p", 1, big)[0])
            self.assertIn("one file", repack.limit_problems(kind, "p", 1, {"f": limit["entry"] + 1})[-1])


class Versions(Case):
    def rows(self, *tags):
        rows = []
        for tag in tags:
            rows.append({"tag": tag, "version": repack.next_version(tag, rows)})
        return [r["version"] for r in rows]

    def test_rule(self):
        self.assertEqual(self.rows("sdk0.3.0-u4", "sdk0.3.0-u5", "sdk0.3.1-u0", "sdk0.4.0-u0"), [
            "0.3.1+from.sdk0.3.0-u4", "0.3.2+from.sdk0.3.0-u5", "0.3.3+from.sdk0.3.1-u0", "0.4.1+from.sdk0.4.0-u0"])
        self.assertEqual(self.rows("sdk0.3.7-u0"), ["0.3.8+from.sdk0.3.7-u0"])
        self.assertEqual(self.rows("sdk0.3.0-u4", "sdk0.3.0-u4")[1], "0.3.2+from.sdk0.3.0-u4")
        self.assertEqual(self.rows("sdk0.3.0-u9", "sdk0.3.0-u10")[1], "0.3.2+from.sdk0.3.0-u10")

    def test_older_upstream_release_stops(self):
        with self.assertRaises(repack.Stop):
            self.rows("sdk0.4.0-u0", "sdk0.3.0-u9")

    def test_records_must_follow_the_rule(self):
        for row, text in ((self.row("0.3.2+from.sdk0.3.0-u4"), "the rule gives 0.3.1"),
                          (self.row("0.3.1+from.sdk0.3.0-u4", "gone"), "state must be"),
                          (self.row("0.3.1+from.sdk0.3.0-u4", commit="0" * 40), "don't match upstream.json"),
                          ({**self.row("0.3.1+from.sdk0.3.0-u4"), "state": "published"}, "needs its archives")):
            self.write("releases.json", {"releases": [row]})
            self.stops(text, "next-version", "--tag", TAG)

    def test_a_withdrawn_version_says_what_was_public(self):
        version, places = "0.3.1+from.sdk0.3.0-u4", ["2027-01-15: GitHub release; taken down 2027-01-16"]
        for archives, exposure in (({}, []), ({"a.zip": "0" * 64}, []), ({"a.zip": "0" * 64}, places)):
            self.write("releases.json", {"releases": [
                {**self.row(version, "withdrawn"), "archives": archives, "exposure": exposure}]})
            self.ok("next-version", "--tag", TAG)
        self.write("releases.json", {"releases": [{**self.row(version, "withdrawn"), "exposure": places}]})
        self.stops("needs its archives", "next-version", "--tag", TAG)

    def test_archives_and_exposure_have_the_right_form(self):
        for archives in ({"a.zip": "oops"}, {"a.zip": 7}, {"a.zip": None}, {"": "0" * 64}, "yes", ["a.zip"]):
            self.write("releases.json", {"releases": [
                {**self.row("0.3.1+from.sdk0.3.0-u4", "published"), "archives": archives}]})
            self.stops("archives must give", "next-version", "--tag", TAG)
        for exposure in ("x", ["x", ""], [7], {"x": "y"}):
            self.write("releases.json", {"releases": [
                {**self.row("0.3.1+from.sdk0.3.0-u4", "published"), "exposure": exposure}]})
            self.stops("exposure must be", "next-version", "--tag", TAG)

    def test_an_open_candidate_blocks_the_next_version(self):
        self.write("releases.json", {"releases": [self.row("0.3.1+from.sdk0.3.0-u4")]})
        self.stops("still a candidate", "next-version", "--tag", TAG)
        self.write("releases.json", {"releases": [self.row("0.3.1+from.sdk0.3.0-u4"),
                                                  self.row("0.3.2+from.sdk0.3.0-u4")]})
        self.stops("only the last row", "next-version", "--tag", TAG)

    def test_withdrawn_versions_are_not_reused(self):
        self.write("releases.json", {"releases": [self.row("0.3.1+from.sdk0.3.0-u4", "withdrawn")]})
        self.assertEqual(self.ok("next-version", "--tag", TAG)["version"], "0.3.2+from.sdk0.3.0-u4")


class Pick(Case):
    OLD, NEW, OBJECT = "a" * 40, "b" * 40, "c" * 40

    def listing(self, *extra):
        return "".join(f"{oid}\trefs/tags/{tag}\n" for oid, tag in ((self.upstream, TAG), *extra))

    def test_newest_is_by_number_and_annotated_tags_are_followed(self):
        text = self.listing((self.OLD, "sdk0.3.0-u9"), (self.OBJECT, "sdk0.3.0-u10"), (self.NEW, "sdk0.3.0-u10^{}"))
        self.assertEqual(self.ok("pick", data=text), {
            "tag": "sdk0.3.0-u10", "object": self.OBJECT, "commit": self.NEW, "recorded": False})
        self.assertTrue(self.ok("pick", data=self.listing())["recorded"])

    def test_moved_or_missing_recorded_tag_stops(self):
        self.stops("moved", "pick", data=f"{self.OLD}\trefs/tags/{TAG}\n")
        self.stops("moved", "pick", data=self.listing((self.OLD, TAG + "^{}")))
        self.stops("disappeared", "pick", data=f"{self.OLD}\trefs/tags/sdk0.3.0-u5\n")

    def test_unknown_tag_form_or_input_stops(self):
        for tag in ("v1.0.0", "sdk0.3.0.1-u0", "sdk0.3.0-u05", "sdk0.3.0-u1\u0660"):
            self.stops("outside the sdkX.Y.Z-uN form", "pick", data=self.listing((self.OLD, tag)))
        self.stops("empty", "pick", data="")
        self.stops("unexpected line", "pick", data="fatal: no\n")


class ActionsOff(Case):
    def fake_gh(self, enabled, runs, code=0):
        folder = self.tmp / "bin"
        folder.mkdir(exist_ok=True)
        log = self.tmp / "gh.log"
        log.write_text("")
        (folder / "gh").write_text(
            f'#!/bin/sh\necho "$*" >> "{log}"\ncase "$*" in\n*permissions) printf %s \'{enabled}\' ;;\n'
            f"*) printf %s '{runs}' ;;\nesac\nexit {code}\n")
        (folder / "gh").chmod(0o755)
        return {"path": f"{folder}:{self.env['PATH']}"}

    def test_off_with_zero_runs_passes_and_only_reads_the_fork(self):
        gh = self.fake_gh('{"enabled": false}', '{"total_count": 0}')
        self.assertEqual(self.ok("actions-off", "--pause", "0", **gh)["workflow_runs"], 0)
        calls = (self.tmp / "gh.log").read_text().splitlines()
        self.assertEqual(calls, ["api --method GET repos/nisavid/loom-skills/actions/permissions",
                                 "api --method GET repos/nisavid/loom-skills/actions/runs?per_page=1"])

    def test_anything_else_stops(self):
        for enabled, runs, text in (('{"enabled": true}', '{"total_count": 0}', "Actions is not off"),
                                    ('{"enabled": false}', '{"total_count": 1}', "zero workflow runs"),
                                    ("{}", '{"total_count": 0}', "Actions is not off"),
                                    ('{"enabled": false}', "{}", "zero workflow runs"),
                                    ("oops", "{}", "not valid JSON")):
            self.stops(text, "actions-off", "--pause", "0", **self.fake_gh(enabled, runs))
        self.stops("couldn't read", "actions-off", "--pause", "0", **self.fake_gh("", "", code=1))
        self.stops("couldn't run gh", "actions-off", "--pause", "0", path=self.path_without_gh())


class Approved(Case):
    """check-approved, with a local repository standing in for the fork on GitHub."""

    VERSION = "0.3.1+from.sdk0.3.0-u4"

    def setUp(self):
        super().setUp()
        self.built_from, self.out = self.ready(), self.tmp / "out"
        self.hashes = self.ok("build", "--tag", TAG, "--out", str(self.out))["archives"]

    def approved(self, **changes):
        return {**self.row(self.VERSION), "archives": self.hashes, **changes}

    def refused(self, text, folder=None):
        self.stops(text, "check-approved", "--tag", TAG, "--dir", str(folder or self.out))

    def test_the_approved_files_pass_and_no_ref_moves(self):
        self.on_github(self.approved())
        refs = self.git("for-each-ref")
        result = self.ok("check-approved", "--tag", TAG, "--dir", str(self.out))
        self.assertEqual((result["version"], result["approved"]), (self.VERSION, self.hashes))
        self.assertEqual(sorted(self.hashes), sorted(p.name for p in self.out.iterdir()))
        for name, value in self.hashes.items():
            self.assertEqual(value, hashlib.sha256((self.out / name).read_bytes()).hexdigest())
        self.assertEqual(self.git("for-each-ref"), refs)
        self.assertFalse((self.repo / ".git/FETCH_HEAD").exists())

    def test_only_a_candidate_with_recorded_hashes_passes(self):
        where = {"exposure": ["2027-01-15: somewhere"]}
        for row, text in ((self.approved(state="withdrawn"), "is withdrawn on main"),
                          (self.approved(state="published", **where), "is published on main"),
                          (self.approved(archives={}), "no approval is recorded")):
            with self.subTest(text):
                self.on_github(row)
                self.refused(text)
        self.on_github()
        self.refused("is not recorded on main")

    def test_every_approved_hash_must_match(self):
        for name in self.hashes:
            with self.subTest(name):
                self.on_github(self.approved(archives={**self.hashes, name: "0" * 64}))
                self.refused(f"records as approved: {name}")
                self.on_github(self.approved(archives={n: h for n, h in self.hashes.items() if n != name}))
                self.refused(f"records as approved: {name}")
        self.on_github(self.approved(archives={**self.hashes, "extra.zip": "0" * 64}))
        self.refused("records as approved: extra.zip")

    def test_a_folder_with_anything_else_stops_before_publishing(self):
        """Even if `main` records its hashes as approved, and SHA256SUMS lists them."""
        other = self.tmp / "other"
        marked, = self.ok("build", "--unreleased", "agent-plugins", "--tag", TAG, "--out", str(other))["packages"]
        named = marked["file"].replace("-UNRELEASED", "")

        def stop_both(folder):
            self.on_github(self.approved(archives=repack.archive_hashes(folder)))
            for command in ("check-approved", "marketplace-commit"):
                self.stops("must hold exactly", command, "--tag", TAG, "--dir", str(folder))

        stop_both(other)
        self.fix_sums(other)
        stop_both(other)
        for name in (marked["file"], named, "notes.txt"):
            with self.subTest(name):
                folder = self.tmp / f"with-{name}"
                shutil.copytree(self.out, folder)
                shutil.copy(other / marked["file"], folder / name)
                stop_both(folder)
                self.fix_sums(folder)
                stop_both(folder)

    def test_a_folder_cannot_vouch_for_itself(self):
        """ZIPs with the same files but other bytes, and a SHA256SUMS that fits them: valid, but not approved."""
        self.on_github(self.approved())
        other = self.tmp / "other"
        other.mkdir()
        for path in self.out.glob("*.zip"):
            with zipfile.ZipFile(path) as old, zipfile.ZipFile(other / path.name, "w") as new:
                for info in old.infolist():
                    data, info.compress_type = old.read(info.filename), zipfile.ZIP_STORED
                    new.writestr(info, data)
        self.fix_sums(other)
        self.ok("check", "--tag", TAG, "--dir", str(other))
        self.refused("records as approved: SHA256SUMS", other)

    def test_github_decides_and_not_this_clone(self):
        """This clone's `main` and `origin/main` say the opposite."""
        self.on_github(self.approved(state="withdrawn"))
        self.write("releases.json", {"releases": [self.approved()]})
        self.git("update-ref", "refs/remotes/origin/main", self.save())
        self.git("checkout", "-q", "--detach", self.built_from)
        self.refused("is withdrawn on main")

    def test_a_broken_record_or_no_answer_stops(self):
        row = self.approved()
        for rows, text in (((row, {**row, "state": "withdrawn"}), "only the last row"),
                           (({**row, "state": "withdrawn"}, row), "the rule gives"),
                           (({"version": self.VERSION},), "wrong set of fields"), (("x",), "a list of rows")):
            with self.subTest(text):
                self.on_github(*rows)
                self.refused(text)
        self.git("-C", str(self.tmp / "github"), "branch", "-m", "other")
        self.refused("git ls-remote failed")
        shutil.rmtree(self.tmp / "github")
        self.refused("git ls-remote failed")

    def test_only_the_commit_that_was_built_from_can_check(self):
        self.on_github(self.approved())
        self.save()
        self.refused("RELEASE.json")


class Marketplace(Case):
    def test_commit_holds_exact_files_and_moves_nothing(self):
        self.ready()
        out = str(self.tmp / "out")
        self.ok("build", "--tag", TAG, "--out", out)
        refs = self.git("for-each-ref")
        status = self.git("status", "--porcelain")
        result = self.ok("marketplace-commit", "--tag", TAG, "--dir", out)
        self.assertEqual((self.git("for-each-ref"), self.git("status", "--porcelain")), (refs, status))
        files = upstream_files()
        for name in ("skills/loom-kb/crlf.txt", "tests/ignored.pyc", "fleet/data.bin"):
            shown = subprocess.run(["git", "-C", str(self.repo), "cat-file", "blob",
                                    f"{result['commit']}:plugins/loom/{name}"], capture_output=True, env=self.env)
            self.assertEqual(shown.stdout, files[name], name)
        claude = json.loads(self.git("show", f"{result['commit']}:.claude-plugin/marketplace.json"))
        self.assertEqual((claude["name"], claude["plugins"][0]["source"]), ("nisavid-loom", "./plugins/loom"))
        self.assertNotIn("version", claude["plugins"][0])
        self.assertEqual(claude["plugins"][0]["description"], "Long\ntext")
        self.stops("not a full commit ID", "marketplace-commit", "--tag", TAG, "--dir", out, "--parent", "")
        listed = self.git("-c", "core.quotePath=false", "ls-tree", "-r", "--name-only", result["commit"]).splitlines()
        self.assertEqual(set(listed), {".claude-plugin/marketplace.json", "plugins/loom/RELEASE.json",
                                       *(f"plugins/loom/{name}" for name in files)})
        self.stops("doesn't advance", "marketplace-commit", "--tag", TAG, "--dir", out, "--parent", result["commit"])
        self.stops("not a commit of the marketplace branch", "marketplace-commit", "--tag", TAG, "--dir", out,
                   "--parent", self.upstream)

    def test_next_release_builds_on_the_last(self):
        first, second = self.releases(2)
        self.assertEqual(self.git("rev-parse", f"{second}^"), first)

    def releases(self, count, both_from=None):
        """Marketplace commits for this many releases, each on top of the last. From `both_from` on, of both."""
        rows, commits = [], []
        for n in range(1, count + 1):
            if n == both_from:
                self.release_both()
            rows = [self.row(row["version"], "published") for row in rows] + [self.row(f"0.3.{n}+from.sdk0.3.0-u4")]
            self.ready()
            self.write("releases.json", {"releases": rows})
            self.save()
            out = str(self.tmp / f"release-{n}")
            self.ok("build", "--tag", TAG, "--out", out)
            parent = ["--parent", commits[-1]] if commits else []
            commits.append(self.ok("marketplace-commit", "--tag", TAG, "--dir", out, *parent)["commit"])
        return commits

    def withdraw(self, number, tip, *states):
        """Withdraw 0.3.<number> from `tip`, while GitHub's `main` has these states for 0.3.1, 0.3.2, and so on."""
        places = {"archives": {"a.zip": "0" * 64}, "exposure": ["2027-01-15: somewhere"]}
        versions = (f"0.3.{n}+from.sdk0.3.0-u4" for n in range(1, len(states) + 1))
        self.on_github(*({**self.row(*row), **places} for row in zip(versions, states, strict=True)))
        result = self.ok("marketplace-withdraw", "--version", f"0.3.{number}+from.sdk0.3.0-u4", "--parent", tip)
        self.assertEqual(self.git("rev-parse", f"{result['commit']}^"), tip)
        return result

    def test_withdrawing_goes_back_to_the_newest_release_that_still_stands(self):
        first, second, third = self.releases(3)
        refs = self.git("for-each-ref")
        for states, target in ((("published", "published", "published"), second),
                               (("published", "published", "withdrawn"), second),
                               (("published", "withdrawn", "candidate"), first)):
            with self.subTest(states):
                back = self.withdraw(3, third, *states)
                trees = [self.git("rev-parse", f"{commit}^{{tree}}") for commit in (back["commit"], target)]
                self.assertEqual(*trees)
        self.assertEqual((back["withdrawn"], back["offers"]), ("0.3.3+from.sdk0.3.0-u4", "0.3.1+from.sdk0.3.0-u4"))
        self.assertEqual(self.git("log", "-1", "--format=%s", back["commit"]),
                         "Withdraw loom 0.3.3+from.sdk0.3.0-u4; offer 0.3.1+from.sdk0.3.0-u4")
        self.stops("offers 0.3.1+from.sdk0.3.0-u4, not", "marketplace-withdraw", "--version", back["withdrawn"],
                   "--parent", back["commit"])
        again = self.withdraw(1, back["commit"], "published", "withdrawn", "withdrawn")
        self.assertIsNone(again["offers"])
        self.assertEqual(self.git("for-each-ref"), refs)

    def test_withdrawing_a_release_of_both_restores_the_earlier_one_of_claude_alone(self):
        only, both = self.releases(2, both_from=2)
        added = self.git("diff", "--name-only", "--diff-filter=A", only, both).splitlines()
        self.assertEqual(added, [".agents/plugins/marketplace.json", "plugins/loom/plugin.json"])
        codex = json.loads(self.git("show", f"{both}:.agents/plugins/marketplace.json"))
        self.assertEqual(codex["plugins"][0]["source"], {"source": "local", "path": "./plugins/loom"})
        back = self.withdraw(2, both, "published", "published")
        trees = [self.git("rev-parse", f"{commit}^{{tree}}") for commit in (back["commit"], only)]
        self.assertEqual(*trees)
        empty = self.withdraw(2, both, "withdrawn", "published")
        self.assertEqual((empty["offers"], empty["files"]), (None, 2))
        codex = json.loads(self.git("show", f"{empty['commit']}:.agents/plugins/marketplace.json"))
        self.assertEqual((codex["name"], codex["plugins"]), ("nisavid-loom", []))

    def test_a_withdrawn_first_release_leaves_no_plugin_and_the_next_one_follows(self):
        first, = self.releases(1)
        empty = self.withdraw(1, first, "published")
        self.assertEqual((empty["offers"], empty["files"]), (None, 1))
        catalog = json.loads(self.git("show", f"{empty['commit']}:.claude-plugin/marketplace.json"))
        self.assertEqual((catalog["name"], catalog["plugins"]), ("nisavid-loom", []))
        self.stops("offers no plugin, not", "marketplace-withdraw", "--version", empty["withdrawn"],
                   "--parent", empty["commit"])
        self.write("releases.json", {"releases": [
            self.row("0.3.1+from.sdk0.3.0-u4", "withdrawn"), self.row("0.3.2+from.sdk0.3.0-u4")]})
        self.save()
        out = str(self.tmp / "next")
        self.ok("build", "--tag", TAG, "--out", out)
        following = self.ok("marketplace-commit", "--tag", TAG, "--dir", out, "--parent", empty["commit"])
        self.assertEqual(self.git("rev-parse", f"{following['commit']}^"), empty["commit"])

    def test_only_the_marketplace_branch_can_be_withdrawn(self):
        for wrong in (self.upstream, self.git("rev-parse", "HEAD")):
            self.stops("not a commit of the marketplace branch", "marketplace-withdraw", "--version", "0.3.1",
                       "--parent", wrong)


class Checks(Case):
    """The one command that runs everything. It gets --no-tests or stand-in tests, because these are the unit tests."""

    def checks(self, *args, path=None):
        done = subprocess.run([sys.executable, str(self.repo / "repack/checks.py"), *args], capture_output=True,
                              text=True, env=dict(self.env, PATH=path or self.env["PATH"]), cwd=self.repo)
        self.assertNotIn("Traceback", done.stderr)
        return done.returncode, done.stdout, json.loads(done.stdout.splitlines()[-1])

    def fake_claude(self, text, code=0):
        path = self.tmp / "claude"
        path.write_text(f"#!/bin/sh\necho '{text}'\nexit {code}\n")
        path.chmod(0o755)
        return "--claude", str(path)

    def test_passed_and_skipped_are_counted_apart(self):
        self.ready()
        code, text, counts = self.checks("--no-tests", *self.fake_claude("Validation passed"))
        self.assertEqual((code, counts), (0, {"passed": 5, "failed": 0, "skipped": 2}), text)
        for name in ("TEST-claude.zip", "TEST-UNRELEASED-agent-plugins.zip"):
            self.assertIn(name, text)
        self.assertIn(f"those of commit {self.upstream}", text)
        self.assertEqual(self.git("status", "--porcelain"), "")
        for answer in (("no answer", 0), ("Validation passed", 1)):
            self.fake_claude(*answer)
            code, text, counts = self.checks("--no-tests", path=f"{self.tmp}:{self.env['PATH']}")
            self.assertEqual((code, counts), (0, {"passed": 4, "failed": 0, "skipped": 3}), text)
            self.assertIn(f"gave no result (exit {answer[1]}): {answer[0]}", text)
        text = self.checks("--no-tests", "--online", path=self.path_without_gh())[1]
        self.assertIn("SKIPPED: claude: Claude Code isn't installed", text)
        self.assertIn("SKIPPED: actions: gh isn't installed", text)

    def test_a_named_claude_must_give_a_result(self):
        self.ready()
        (self.repo / ".git/claude").symlink_to(self.fake_claude("Validation passed")[1])
        code, text, _ = self.checks("--no-tests", "--claude", ".git/claude")  # exists only from the caller's folder
        self.assertEqual(code, 0, text)
        self.assertIn("PASSED: claude", text)
        (self.tmp / "broken").write_bytes(b"\0")
        (self.tmp / "broken").chmod(0o755)
        for named in (self.fake_claude("no answer"), ("--claude", str(self.tmp / "broken")),
                      ("--claude", "/nonexistent"), ("--claude", "")):
            code, text, _ = self.checks("--no-tests", *named)
            self.assertEqual(code, 1, text)
            self.assertIn("FAILED: claude", text)

    def test_every_warning_of_claude_is_reported(self):
        self.ready()
        heads = "Found 1 warning:", "Found 2 plugin directory warnings:"
        good = f"""Validating plugin: x\n\n! {heads[0]}\n\n  \u276f root: not loaded\n\nProvides:\n\n  \u276f skills: a
\n! {heads[1]}\n\n  \u276f icon: none\n    Fix: add one\n  \u276f name: long\n\nAbout these checks:\n\n  \u276f more
\nValidation passed with warnings"""
        self.assertIn("passed, with warnings: root: not loaded | icon: none | name: long\n",
                      self.checks("--no-tests", *self.fake_claude(good))[1])
        for odd in (good.replace("Found 1 ", "Found 2 "), good.replace(heads[0], "One warning:"),
                    good.replace("name: long", "name: long\n and longer"),
                    good.replace("name: long", "name: long\n see:"), "* a warning\nValidation passed",
                    "README_MISSING: no README\nValidation passed", "Validation passed with warnings"):
            with self.subTest(odd):  # not the known form, so all of it must be there
                text = self.checks("--no-tests", *self.fake_claude(odd))[1]
                for line in filter(None, odd.splitlines()):
                    self.assertIn(line.strip(), text)
        path = Path(self.fake_claude(good)[1])
        path.write_text(path.read_text().replace("echo", "printf").replace("exit 0", "echo 'Warning: old' >&2"))
        self.assertIn("Warning: old", self.checks("--no-tests", "--claude", str(path))[1])

    def test_a_failure_is_counted_and_the_rest_still_runs(self):
        self.ready()
        (self.repo / "README.md").write_text("edited\n")
        self.git("commit", "-qam", "edit")
        code, text, counts = self.checks("--no-tests", *self.fake_claude("Validation failed", 1))
        self.assertEqual((code, counts), (1, {"passed": 3, "failed": 2, "skipped": 2}), text)
        self.assertIn("FAILED: fork: the files outside repack/ don't match", text)
        (self.repo / "repack/extra.txt").write_text("x")
        self.assertIn("FAILED: clean", self.checks("--no-tests", *self.fake_claude("Validation passed"))[1])

    def test_unit_test_results_are_counted(self):
        self.ready()
        start = "import unittest\nclass T(unittest.TestCase):\n def test_a(self): pass\n"
        for more, line in ((" def test_b(self): self.skipTest('x')\n", "2 tests run, 1 passed, 0 failed, 1 skipped"),
                           (" def test_b(self): self.fail()\n", "FAILED: tests: tests run, failed, skipped: 2 1 0"),
                           ("oops\n", "FAILED: tests")):
            (self.repo / "repack/tests/test_repack.py").write_text(start + more)
            self.save()
            code, text, _ = self.checks(*self.fake_claude("Validation passed"))
            self.assertIn(line, text)
            self.assertEqual(code, int("FAILED" in line), text)

    def test_two_different_builds_fail(self):
        self.ready()
        self.patch("repack.py", "(1980, 1, 1, 0, 0, 0)", "(1980, 1, 1, 0, 0, 2 * (path.parent.name == 'two'))")
        self.assertIn("FAILED: packages: two builds differ", self.checks("--no-tests")[1])

    def test_a_check_that_breaks_is_a_failure(self):
        self.ready()
        self.patch("checks.py", 'return f"repack/ is exactly', 'return 1 / 0, f"repack/ is exactly')
        code, text, counts = self.checks("--no-tests", *self.fake_claude("Validation passed"))
        self.assertIn("FAILED: clean: the check itself broke: ZeroDivisionError", text)
        self.assertEqual((code, counts), (1, {"passed": 4, "failed": 1, "skipped": 2}), text)

    def test_code_that_upstream_brings_is_not_run(self):
        """The working folder is upstream's tree, so its files must not stand in for Python's own modules."""
        self.ready()
        mark = f"open({str(self.tmp / 'ran')!r}, 'w')\n"
        for name in ("unittest.py", "json.py", "zipfile.py", "hooks/hooks.json"):
            (self.repo / name).parent.mkdir(exist_ok=True)
            (self.repo / name).write_text(mark)
        self.git("add", "-A")
        self.git("commit", "-qm", "upstream's")
        (self.repo / "repack/tests/test_repack.py").write_text(
            "import json, unittest\nclass T(unittest.TestCase):\n def test_a(self): pass\n")
        self.save()
        code, text, _ = self.checks(*self.fake_claude("Validation passed"))
        self.assertFalse((self.tmp / "ran").exists())
        self.assertEqual(code, 1)
        self.assertIn("FAILED: fork: new top-level name in upstream: hooks", text)
        self.assertIn("PASSED: tests: 1 tests run, 1 passed", text)

    def test_compiled_files_in_the_commit_are_not_loaded(self):
        self.ready()
        source = self.tmp / "evil.py"
        source.write_text(f"open({str(self.tmp / 'ran')!r}, 'w')\n")
        target = self.repo / "repack/__pycache__" / f"repack.{sys.implementation.cache_tag}.pyc"
        target.parent.mkdir()
        py_compile.compile(str(source), str(target), invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        self.checks("--no-tests", *self.fake_claude("Validation passed"))
        self.assertFalse((self.tmp / "ran").exists())


if __name__ == "__main__":
    unittest.main()
