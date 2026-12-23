"""Drafts: agents edit a copy of the folders this machine runs files from.

In the sandbox the copy appears in place of the folder. Changes the owner makes to the
folder go into the draft when an agent starts, and on `agentbox pending` or `approve`.
Changes agents make to the draft wait for `agentbox approve`. The record says what both
looked like when they were last equal.

Agents control everything in a draft, so nothing here follows a link in it.
"""

import contextlib
import difflib
import fcntl
import hashlib
import json
import os
import secrets
import shutil
import stat
import sys
from pathlib import Path

STATE = Path(os.environ.get("AGENTBOX_STATE", Path.home() / ".local/state/agentbox")) / "drafts"
DRAFTS = Path(os.environ.get("AGENTBOX_DRAFTS", Path.home() / ".local/share/agentbox/drafts"))
# Never taken over. A .git could bring settings that make git run commands.
SKIP = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".git"}
PACKAGES = {"package.json", "package-lock.json", "bun.lock", "pyproject.toml", "uv.lock",
            "requirements.txt"}
MAX_FILE, MAX_TOTAL = 32 << 20, 256 << 20
FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class Problem(Exception):
    pass


@contextlib.contextmanager
def locked():
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(STATE / "lock", "w") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        yield


# --- files, without following links ---------------------------------------------------

def read_tree(top, apart):
    """All files as {name: (content, executable)}, and what was left out."""
    files, left, total = {}, [], 0
    for folder, names, others, fd in os.fwalk(top, follow_symlinks=False):
        inside = Path(folder).relative_to(top)
        for name in [n for n in names if n in apart]:
            names.remove(name)
            left.append(str(inside / name))
        for name in [n for n in names if stat.S_ISLNK(os.lstat(n, dir_fd=fd).st_mode)]:
            names.remove(name)
            left.append(str(inside / name))
        for name in others:
            path = str(inside / name)
            try:
                file = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            except OSError:
                left.append(path)
                continue
            with open(file, "rb") as file:
                info = os.fstat(file.fileno())
                if name in apart or not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
                    left.append(path)
                    continue
                content = file.read(MAX_FILE)
            total += len(content)
            if total > MAX_TOTAL:
                raise Problem(f"{top} holds more than {MAX_TOTAL >> 20} MB")
            files[path] = (content, bool(info.st_mode & 0o100))
    return files, left


@contextlib.contextmanager
def parent(top, name, create=False):
    """The folder a file is in, opened step by step."""
    fd = os.open(top, FOLDER)
    try:
        for part in Path(name).parts[:-1]:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o755, dir_fd=fd)
            below = os.open(part, FOLDER, dir_fd=fd)
            os.close(fd)
            fd = below
        yield fd, Path(name).name
    finally:
        os.close(fd)


def write(top, name, entry):
    """Writes a file, or deletes it when there is no entry."""
    if entry is None:
        with contextlib.suppress(FileNotFoundError), parent(top, name) as (fd, last):
            os.unlink(last, dir_fd=fd)
        for folder in Path(name).parents:
            if str(folder) == ".":
                break
            try:
                with parent(top, folder) as (fd, last):
                    os.rmdir(last, dir_fd=fd)
            except OSError:
                break
        return
    content, executable = entry
    with parent(top, name, create=True) as (fd, last):
        mode = 0o644
        with contextlib.suppress(FileNotFoundError):
            info = os.lstat(last, dir_fd=fd)
            if stat.S_ISREG(info.st_mode):
                mode = info.st_mode & 0o666
        if executable:
            mode |= (mode & 0o444) >> 2
        new = f".agentbox-{secrets.token_hex(6)}"
        file = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
        try:
            with open(file, "wb") as file:
                file.write(content)
                os.fchmod(file.fileno(), mode)
            os.replace(new, last, src_dir_fd=fd, dst_dir_fd=fd)
        except BaseException:
            os.unlink(new, dir_fd=fd)
            raise


def mark(entry):
    return entry and [hashlib.sha256(entry[0]).hexdigest(), entry[1]]


# --- one folder and its draft ---------------------------------------------------------

class Folder:
    def __init__(self, settings, path):
        common = settings["common"]
        self.real = Path(path).expanduser()
        self.layers = set(common.get("layers", []))
        self.apart = SKIP | self.layers
        name = str(self.real).strip("/").replace("/", "-")
        self.draft, self.record = DRAFTS / name, STATE / f"{name}.json"
        roots = [Path(p).expanduser() for p in common["write"]]
        root = next((r for r in roots if r in self.real.parents), Path("/"))
        self.title = str(self.real.relative_to(root))

    def sync(self):
        """Takes the owner's changes into the draft and finds those of the agents."""
        if os.path.realpath(self.real) != str(self.real):
            raise Problem(f"{self.real} is or contains a link")
        with locked():
            self.files, there = read_tree(self.real, self.apart)
            if not self.draft.exists():
                self.make()
            base = {}
            with contextlib.suppress(FileNotFoundError):
                base = json.loads(self.record.read_text())
            before = dict(base)
            self.drafted, left = read_tree(self.draft, self.apart)
            self.left = sorted(set(left) - set(there))
            self.changed, self.both = [], []
            for name in sorted({*self.files, *self.drafted, *base}):
                real, draft = mark(self.files.get(name)), mark(self.drafted.get(name))
                if real != draft and draft == base.get(name):
                    try:
                        write(self.draft, name, self.files.get(name))
                    except OSError:  # an agent has put something else in its place
                        self.both.append(name)
                        continue
                    draft = real
                if real == draft:
                    base.pop(name, None)
                    if real:
                        base[name] = real
                elif real == base.get(name):
                    self.changed.append(name)
                else:
                    self.both.append(name)
            if base != before:
                self.save(base)
        return self

    def make(self):
        """A fresh copy, which appears only when it is complete: an empty draft would look
        as if an agent had deleted everything."""
        self.record.unlink(missing_ok=True)
        new = self.draft.with_name(self.draft.name + ".new")
        if new.exists():
            shutil.rmtree(new)
        new.mkdir(parents=True, mode=0o700)
        for name, entry in self.files.items():
            write(new, name, entry)
        self.save({name: mark(entry) for name, entry in self.files.items()})
        new.rename(self.draft)

    def save(self, base):
        new = self.record.with_suffix(".new")
        new.write_text(json.dumps(base, indent=1, sort_keys=True))
        new.replace(self.record)

    def settle(self, names, use_draft):
        """Makes both sides equal again, with exactly the contents that were shown."""
        source, target = (self.drafted, self.real) if use_draft else (self.files, self.draft)
        with locked():
            now, _ = read_tree(self.real, self.apart)
            base = json.loads(self.record.read_text()) if self.record.exists() else {}
            # Deletions first: a file may have become a folder.
            for name in sorted(names, key=lambda n: source.get(n) is not None):
                if mark(now.get(name)) != mark(self.files.get(name)):
                    print(f"  {printable(name)} has just changed again; left as it is")
                    continue
                try:
                    write(target, name, source.get(name))
                except OSError as error:
                    print(f"  {printable(name)}: {error.strerror}; left as it is")
                    continue
                base.pop(name, None)
                if name in source:
                    base[name] = mark(source[name])
            self.save(base)

    def layer_folders(self):
        """Folders such as .venv: agents see the real one and write to a layer of their own."""
        for folder, names, _ in os.walk(self.real):
            for name in [n for n in names if n in self.layers]:
                path = Path(folder) / name
                if path.is_symlink():
                    continue
                inside = path.relative_to(self.real)
                try:
                    with parent(self.draft, inside / "x", create=True):
                        yield path
                except OSError:
                    print(f"agentbox: cannot show {path}", file=sys.stderr)
            names[:] = [n for n in names if n not in self.apart]


def folders(settings):
    return [Folder(settings, p) for p in settings["common"]["drafts"]
            if Path(p).expanduser().is_dir()]


# --- the owner's side -----------------------------------------------------------------

def printable(text):
    """Text that cannot hide anything by moving the cursor or turning around."""
    return "".join(c if c.isprintable() or c == "\t" else ascii(c)[1:-1] for c in text)


def as_text(entry):
    if entry is None:
        return []
    if b"\0" in entry[0]:
        return None
    try:
        return entry[0].decode().split("\n")
    except UnicodeDecodeError:
        return None


def show(folder, name):
    old, new = folder.files.get(name), folder.drafted.get(name)
    note = " (new)" if old is None else " (deleted)" if new is None else ""
    print(f"\n\033[1m{printable(f'{folder.title}/{name}')}{note}\033[0m")
    if (old and old[1]) != (new and new[1]) and new:
        print("  can be run as a program" if new[1] else "  can no longer be run as a program")
    lines = as_text(old), as_text(new)
    if None in lines:
        print(f"  not text: {len(old[0]) if old else 0} bytes before, "
              f"{len(new[0]) if new else 0} after")
        return
    for line in list(difflib.unified_diff(*lines, lineterm=""))[2:]:
        colour = {"+": "\033[32m", "-": "\033[31m"}.get(line[0], "")
        print(f"  {colour}{printable(line)}\033[0m")


def ask(question, answers):
    while True:
        answer = input(f"{question} ").strip().lower()[:1] or "n"
        if answer in answers:
            return answer


def summary(folder):
    names = folder.changed + folder.both
    if not names:
        return None
    shown = ", ".join(printable(n) for n in names[:4])
    more = f" and {len(names) - 4} more" if len(names) > 4 else ""
    return f"{folder.title}  draft: {shown}{more}"


def approve(folder):
    if folder.changed:
        for name in folder.changed:
            show(folder, name)
        for name in folder.left:
            print(f"\nNot copied: {printable(name)} (a link, too large, or never taken over)")
        answer = ask(f"\nUse this in {folder.title}? [y]es, [n]ot now, [d]rop it:", "ynd")
        if answer != "n":
            folder.settle(folder.changed, answer == "y")
        if answer == "y":
            print("Done.")
            if any(Path(n).name in PACKAGES for n in folder.changed):
                print("The list of packages changed: install them yourself, if needed.")
        elif answer == "d":
            print("Dropped. If the agent has committed it, revert that commit as well.")
    for name in folder.both:
        show(folder, name)
        answer = ask("\nYou changed this file too: - is yours, + is the agent's. "
                     "Keep [m]ine, take the [a]gent's, [n]ot now:", "man")
        if answer != "n":
            folder.settle([name], answer == "a")


def discard(folder, error):
    """The way out when a draft cannot even be read, for example because it is too large."""
    print(f"\n\033[1m{folder.title}\033[0m\nThe draft cannot be read: {printable(str(error))}")
    print(f"It is in {folder.draft}. You can remove files there yourself, or start over.")
    if ask("Throw away ALL changes in this draft? [y]es, [n]o:", "yn") == "y":
        folder.record.unlink(missing_ok=True)
        shutil.rmtree(folder.draft)
        try:
            folder.sync()
        except (OSError, Problem) as problem:
            print(f"No new draft yet: {problem}")
            return
        print("The draft is a fresh copy again. Restart running agents, so that they see it.")
