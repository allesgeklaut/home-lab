"""Finds git repositories and settings in them that make git run programs.

The sandbox keeps the settings of every repository it finds at the start read-only. One
that an agent makes later is its own, so the owner gets to look at it before trusting it.
"""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import drafts

RECORD = drafts.STATE.parent / "repositories.json"
HARMLESS = re.compile(
    r"core\.(repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|symlinks|"
    r"precomposeunicode|autocrlf|eol|safecrlf|quotepath|abbrev)|"
    r"remote\..*\.(url|pushurl|fetch|push|tagopt|prune|gh-resolved|partialclonefilter|promisor)|"
    r"branch\..*\.(remote|merge|rebase|description|vscode-merge-base|gh-merge-base)|"
    r"user\.(name|email)|init\.defaultbranch|(pull|push|merge|fetch|rebase|lfs)\.\w+|"
    r"submodule\..*\.(url|active)|extensions\.(objectformat|partialclone)", re.S)


def find(root):
    """Every .git below a folder: a folder, or a file that points to one."""
    for folder, names, files in os.walk(root):
        if ".git" in names or ".git" in files:
            yield Path(folder) / ".git"
        names[:] = [n for n in names if n not in (".git", "node_modules", ".venv")]


def read(path):
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as file:
            return file.read(1 << 20)
    except OSError:
        return b""


def findings(settings, git):
    """What in this repository could run a program, as a list of short texts."""
    if git.is_file():
        target = read(git).decode(errors="replace").removeprefix("gitdir:").strip()
        git = Path(os.path.normpath(git.parent / target))
        if git.parent.name == "worktrees" and git.parent.parent.name == ".git":
            shared = read(git / "commondir").decode(errors="replace").strip()
            return [] if shared == "../.." else [f"takes its settings from {shared}"]
    result = []
    if os.path.lexists(git / "commondir") and read(git / "commondir").strip() != b".":
        shared = read(git / "commondir").decode(errors="replace").strip()
        result.append(f"takes its settings from {shared}")
    listed = subprocess.run(["git", "config", "--file", str(git / "config"), "--list", "-z"],
                            capture_output=True, cwd="/", stdin=subprocess.DEVNULL)
    safe = [str(git / "hooks"), *(str(Path(p).expanduser()) for p in settings["common"]["drafts"])]
    for entry in filter(None, listed.stdout.decode(errors="replace").split("\0")):
        key, _, value = entry.partition("\n")
        if key == "core.hookspath" and os.path.normpath(
                git.parent / os.path.expanduser(value)) in safe:
            continue
        if not HARMLESS.fullmatch(key):
            result.append(f"setting {key} = {value}")
    hooks = git / "hooks"
    if hooks.is_dir():
        for hook in sorted(hooks.iterdir()):
            if hook.suffix != ".sample":
                result.append(f"hook {hook.name} ({hashlib.sha256(read(hook)).hexdigest()[:12]})")
    return result


def known():
    try:
        return json.loads(RECORD.read_text())
    except FileNotFoundError:
        return {}


def trust(entries):
    RECORD.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    new = RECORD.with_suffix(".new")
    new.write_text(json.dumps({**known(), **entries}, indent=1, sort_keys=True))
    new.replace(RECORD)


def everything(settings):
    return {str(git.parent): found for root in settings["common"]["write"]
            for git in find(Path(root).expanduser()) if (found := findings(settings, git))}


def waiting(settings):
    """Repositories with something the owner has not seen yet."""
    seen = known()
    return {path: found for path, found in everything(settings).items() if seen.get(path) != found}


def approve(path, found):
    print(f"\n\033[1m{drafts.printable(path)}\033[0m")
    print("Git runs programs from this repository's own settings when you use it:")
    for item in found:
        print(f"  {drafts.printable(item)}")
    if drafts.ask("Do you trust it? [y]es, [n]ot now:", "yn") == "y":
        trust({path: found})
    else:
        print("Until then, do not use git in there outside the sandbox.")
