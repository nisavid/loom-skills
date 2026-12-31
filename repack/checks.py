#!/usr/bin/env python3
"""Run every check of repack/ on the current commit, and print what passed, failed, and was skipped.

    python3 repack/checks.py [--online] [--claude PATH] [--no-tests]

Moves no ref and changes no file in the repository. It builds in a temporary folder and deletes it. A skipped check is
never counted as passed. Exit 0 if nothing failed, 1 if anything did.

It can't vouch for the copy of repack/ that it runs from. AGENTS.md says how to check that first.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.pycache_prefix = os.devnull  # never load compiled files that a commit brought along
sys.path.insert(0, str(HERE))
import repack  # noqa: E402  the script beside this one


class Skip(Exception):
    """The check couldn't run here. Says why."""


def tests(args, _tmp):
    if args.no_tests:
        raise Skip("--no-tests was given")
    code = ("import sys, unittest; r = unittest.TextTestRunner(stream=sys.stderr).run("
            "unittest.defaultTestLoader.discover(sys.argv[1])); "
            "bad = len(r.failures) + len(r.errors) + len(r.unexpectedSuccesses); "
            "print(r.testsRun, bad, len(r.skipped)); sys.exit(bool(bad) or not r.testsRun)")
    # -P keeps the current folder, which holds upstream's files, off the import path.
    command = [sys.executable, "-P", "-B", "-X", f"pycache_prefix={os.devnull}", "-c", code, str(HERE / "tests")]
    run = subprocess.run(command, capture_output=True, text=True)  # noqa: S603
    if run.returncode:
        raise repack.Stop(f"tests run, failed, skipped: {run.stdout.strip() or 'unknown'}",
                          *run.stderr[-3000:].splitlines())
    ran, _, skipped = map(int, run.stdout.split())
    return f"{ran} tests run, {ran - skipped} passed, 0 failed, {skipped} skipped"


def clean(_args, _tmp):
    return f"repack/ is exactly what commit {repack.clean_revision()} holds"


def records(_args, _tmp):
    rows = repack.load_releases(repack.load_upstream())
    repack.load_display()
    return f"upstream.json, display.json, and releases.json ({len(rows)} rows) are valid"


def fork(_args, _tmp):
    """The files outside repack/ must be known ones, and exactly those of an earlier commit that had no repack/."""
    ours = {p: f for p, f in repack.read_tree(repack.git("rev-parse", "HEAD").decode().strip()).items()
            if p.split("/")[0] != repack.OWN}
    repack.check_upstream(repack.load_upstream(), ours)
    entries = [e for e in repack.git("ls-tree", "-z", "HEAD").split(b"\0")[:-1]
               if e.split(b"\t", 1)[1] != repack.OWN.encode()]
    tree = repack.git("mktree", "-z", data=b"".join(e + b"\0" for e in entries)).decode().strip()
    for line in repack.git("rev-list", "--no-commit-header", "--format=%H %T", "HEAD").decode().splitlines():
        commit, its_tree = line.split()
        if its_tree == tree:
            return f"all {len(ours)} files outside repack/ are those of commit {commit}; confirm that it is upstream's"
    raise repack.Stop("the files outside repack/ don't match any earlier commit, so an upstream file was changed")


def packages(args, tmp):
    """Build the newest recorded release twice as a test build, and then each package that isn't released.

    The build checks each package against Git.
    """
    tag, built = repack.load_releases(repack.load_upstream())[-1]["tag"], []
    for kind in (None, *repack.UNRELEASED):
        one, two = (tmp / (name + (f"-{kind}" if kind else "")) for name in ("one", "two"))
        for out in (one, two):
            result = repack.cmd_build(argparse.Namespace(tag=tag, out=str(out), test=True, unreleased=kind))
        for path in one.iterdir():
            if path.read_bytes() != (two / path.name).read_bytes():
                raise repack.Stop(f"two builds differ: {path.name}")
        built += result["packages"]
    return f"{tag}, built twice with the same bytes; " + "; ".join(
        f"{p['file']}: {p['files']} files, {p['zip_bytes']:,} bytes, {p['identical_to_upstream']} identical to upstream"
        for p in built)


def validation_warnings(text):
    """Every warning that `claude plugin validate` printed, or all of its output if that isn't in the known form.

    The form is "Found <count> ... warnings:" for each group, then one line for each, which starts with "\u276f". Only a
    known heading or the result may follow a group: any other line could be the rest of a warning.
    """
    lines, sign = [line.strip() for line in text.splitlines() if line.strip()], re.compile("warning|missing", re.I)
    headings = ("Provides:", "About these checks:")
    found, announced, inside = [], 0, False
    for line in lines:
        if line.startswith("Fix:"):
            continue
        if inside and line.startswith("\u276f"):
            found.append(line[1:].strip())
        elif head := re.search(r"Found (\d+) .*warnings?:$", line):
            announced, inside = announced + int(head[1]), True
        elif "Validation passed" not in line and (sign.search(line) or inside and line not in headings):
            return lines
        else:
            inside = False
    return found if len(found) == announced and (found or not sign.search(text)) else lines


def claude(args, tmp):
    """Have Claude Code validate the Claude package, with an empty home so that it sees no settings or sign-in."""
    named = args.claude is not None
    no_result = repack.Stop if named else Skip  # a program that the caller named must give a result
    program = shutil.which(args.claude if named else "claude")
    if not program:
        raise no_result(f"can't run {args.claude!r}" if named else "Claude Code isn't installed")
    program = os.path.abspath(program)  # it starts in another folder
    built = list((tmp / "one").glob("*-claude.zip"))
    if not built:
        raise Skip("no package was built")
    for name in ("home", "plugin"):
        (tmp / name).mkdir()
    with zipfile.ZipFile(built[0]) as z:
        z.extractall(tmp / "plugin")  # noqa: S202  the build has just checked every path
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp / "home"), "CLAUDE_CONFIG_DIR": str(tmp / "home/.claude"),
           "XDG_CONFIG_HOME": str(tmp / "home/.config"), "DISABLE_AUTOUPDATER": "1",
           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    try:
        run = subprocess.run([program, "plugin", "validate", str(tmp / "plugin")],  # noqa: S603
                             capture_output=True, text=True, env=env, cwd=tmp, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise no_result(f"Claude Code didn't run: {e}") from None
    if "Validation passed" in run.stdout and run.returncode == 0:
        warned = validation_warnings(f"{run.stdout}\n{run.stderr}")
        return "claude plugin validate passed" + (f", with warnings: {' | '.join(warned)}" if warned else "")
    if "Validation failed" in run.stdout + run.stderr:
        raise repack.Stop("claude plugin validate failed", *(run.stdout + run.stderr)[-3000:].splitlines())
    said = (run.stderr.strip() or run.stdout.strip() or "nothing").splitlines()[-1]
    raise no_result(f"Claude Code gave no result (exit {run.returncode}): {said}; "
                    "if it is a wrapper, name the real program with --claude")


def actions(args, _tmp):
    if not args.online:
        raise Skip("reads GitHub; pass --online")
    if not shutil.which("gh"):
        raise Skip("gh isn't installed")
    result = repack.cmd_actions_off(argparse.Namespace(pause=5))
    return f"Actions is off in {result['repository']}, and no workflow has run"


CHECKS = [("fork", fork), ("clean", clean), ("records", records), ("tests", tests), ("packages", packages),
          ("claude", claude), ("actions", actions)]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--online", action="store_true", help="also confirm on GitHub that Actions is off (needs gh)")
    parser.add_argument("--claude", metavar="PATH", help="the Claude Code program to use; it must give a result")
    parser.add_argument("--no-tests", action="store_true", help="skip the unit tests")
    args = parser.parse_args()
    results = {"passed": [], "failed": [], "skipped": []}
    print("commit", repack.git("rev-parse", "HEAD").decode().strip(), flush=True)
    with tempfile.TemporaryDirectory(prefix="repack-checks-") as tmp:
        for name, check in CHECKS:
            try:
                state, lines = "passed", [check(args, Path(tmp))]
            except Skip as e:
                state, lines = "skipped", [str(e)]
            except repack.Stop as e:
                state, lines = "failed", e.reasons
            except Exception as e:  # the rest must still run, and the summary must still come
                state, lines = "failed", [f"the check itself broke: {e!r}"]
            results[state].append(name)
            print(f"{state.upper()}: {name}: " + "\n  ".join(map(repack.printable, lines)), flush=True)
    print(json.dumps({state: len(names) for state, names in results.items()}))
    return 1 if results["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
