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


def setting(git, key):
    done = subprocess.run(["git", "config", "--file", str(git / "config"), "--get", key],
                          capture_output=True, text=True, cwd="/", stdin=subprocess.DEVNULL)
    return done.stdout.rstrip("\n")


def hook_folder(git, top):
    """Where core.hooksPath points to, if it is set."""
    value = setting(git, "core.hooksPath")
    return Path(os.path.normpath(top / os.path.expanduser(value))) if value else None


def scripts(folder):
    """The files git could run from a folder of hooks, with their hashes."""
    if not folder or not folder.is_dir():
        return {}
    return {f.name: hashlib.sha256(read(f)).hexdigest()[:12]
            for f in sorted(folder.iterdir()) if f.suffix != ".sample"}


def findings(settings, git, listed=()):
    """What in this repository could run a program, as a list of short texts.

    `listed` are repositories that are looked at anyway.
    """
    try:
        return look(settings, git, listed)
    except (OSError, ValueError) as error:
        return [f"cannot be read: {error}"]


def look(settings, git, listed):
    result, top = [], git.parent
    drafted = [Path(p).expanduser() for p in settings["common"]["drafts"]]
    if git.is_file():
        target = read(git).decode(errors="replace").removeprefix("gitdir:").strip()
        git = Path(os.path.normpath(top / target))
        if git.parent.name == "worktrees":  # its settings are those of the main repository
            shared = read(git / "commondir").decode(errors="replace").strip()
            if shared != "../..":
                return [f"takes its settings from {shared}"]
            git = git.parent.parent
            hooks, original = hook_folder(git, top), hook_folder(git, git.parent)
            if hooks and hooks not in drafted and scripts(hooks) != scripts(original):
                result += [f"hook {hooks}/{n} ({h})" for n, h in scripts(hooks).items()]
            if git in listed:
                return result
    if os.path.lexists(git / "commondir") and read(git / "commondir").strip() != b".":
        shared = read(git / "commondir").decode(errors="replace").strip()
        result.append(f"takes its settings from {shared}")
    done = subprocess.run(["git", "config", "--file", str(git / "config"), "--list", "-z"],
                          capture_output=True, cwd="/", stdin=subprocess.DEVNULL)
    if done.returncode and (git / "config").exists():
        result.append("settings that cannot be read")
    for entry in filter(None, done.stdout.decode(errors="replace").split("\0")):
        key, _, value = entry.partition("\n")
        if key == "core.hookspath":
            folder = hook_folder(git, top)
            if folder in drafted or folder == git / "hooks":
                continue
            result += [f"hook {folder}/{n} ({h})" for n, h in scripts(folder).items()]
        if not HARMLESS.fullmatch(key):
            result.append(f"setting {key} = {value}")
    result += [f"hook {n} ({h})" for n, h in scripts(git / "hooks").items()]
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
    found = [git for root in settings["common"]["write"] for git in find(Path(root).expanduser())]
    listed = {git for git in found if git.is_dir()}
    return {str(git.parent): result for git in found
            if (result := findings(settings, git, listed))}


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
