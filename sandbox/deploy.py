"""Does the Docker work agents ask for, from outside their sandbox.

Agents can edit compose files, and a compose file can hand a container the whole
machine. So the settings of a project are compared with the last ones the owner
approved. Code, Dockerfiles and environment values may change freely; anything else
waits for `agentbox approve`.

Run as `deploy.py serve` by the agentbox-deploy service. The other functions here
are for the agentbox command.
"""

import contextlib
import copy
import difflib
import hashlib
import json
import os
import re
import shlex
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.request
from collections import deque
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import drafts  # noqa: E402

HOME = Path.home()
STATE = Path(os.environ.get("AGENTBOX_STATE", HOME / ".local/state/agentbox"))
SOCKET = STATE / "run/deploy.sock"
COMPOSE_NAMES = ["compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml"]
OVERRIDE_NAMES = ["compose.override.yaml", "compose.override.yml",
                  "docker-compose.override.yml", "docker-compose.override.yaml"]
DOCKER_ENV = {
    "HOME": str(HOME), "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
    "COMPOSE_EXPERIMENTAL_GIT_REMOTE": "0", "COMPOSE_EXPERIMENTAL_OCI_REMOTE": "0",
}
GRANT_SECONDS = 3600


class Refused(Exception):
    """The answer is no; the text tells the agent why."""


class NeedsOwner(Refused):
    """Not without the owner. `news` is what they decide on and the command for
    it, if they do not know yet."""

    def __init__(self, text, news=None):
        super().__init__(text)
        self.news = news


# --- what the owner approved ----------------------------------------------------------

def read_json(path, default):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    new = path.with_suffix(".new")
    new.write_text(json.dumps(value, indent=1, sort_keys=True))
    new.replace(path)


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def approved_file(folder):
    return STATE / "approved" / f"{Path(folder).name}-{digest(str(folder))[:8]}.json"


def ask_owner(kind, title, key, **details):
    """Leaves a request for `agentbox approve` and tells the agent to wait."""
    name = key[:6]
    known = (STATE / "pending" / f"{name}.json").exists()
    write_json(STATE / "pending" / f"{name}.json",
               {"kind": kind, "title": title, "key": key, "time": time.time(), **details})
    raise NeedsOwner(
        f"This needs the owner's approval: {title}\n"
        f"Ask them to run `agentbox approve {name}` in a terminal outside the sandbox, "
        "then repeat this command.",
        None if known else (title, f"agentbox approve {name}"))


def announce_drafts(settings):
    """For an agent that has finished a change to the drafts."""
    changed, _ = drafts_waiting(settings)
    if not changed:
        raise Refused("No draft has changes that wait for the owner.")
    raise NeedsOwner("The owner has been told. They decide with `agentbox approve`.",
                     (", ".join(map(drafts.summary, changed)), "agentbox approve"))


def notify(settings, agent, news):
    """Sends the owner a message through ntfy. Failing to do so stops nothing."""
    target = settings.get("notify")
    if not target:
        return
    agent = {"claude": "Claude Code", "opencode": "opencode"}.get(agent, "an agent")
    try:
        what, command = news
        # The message is only the command, because a tap in the ntfy app copies all of it.
        body = {"topic": target["topic"], "priority": 4, "tags": ["🔐"],
                "title": drafts.printable(f"{agent}: {what}")[:200], "message": command}
        token = Path(target["token_file"]).read_text().strip()
        urllib.request.urlopen(urllib.request.Request(
            target["server"], json.dumps(body).encode(),
            {"Content-Type": "application/json", "Authorization": f"Bearer {token}",
             "User-Agent": "agentbox"}),  # Cloudflare refuses Python's own name
            timeout=10).close()
    except (OSError, ValueError, KeyError) as error:
        print(f"ntfy: {type(error).__name__} {getattr(error, 'code', '')}", flush=True)


used = threading.local()  # the grants of the command at hand


def need_grant(title, *what):
    """Allows something once, within an hour of the owner's approval.

    A command can need several. They are used up together, once all of them are there.
    """
    key = digest(*what)
    grant = STATE / "grants" / key
    with contextlib.suppress(FileNotFoundError):
        if time.time() - grant.stat().st_mtime < GRANT_SECONDS:
            used.grants.append(grant)
            return
        grant.unlink()
    ask_owner("once", title, key)


# --- compose projects -----------------------------------------------------------------

def writable_roots(settings):
    return [Path(p).expanduser() for p in settings["common"]["write"]]


def in_reach(settings, path):
    """Whether an agent could change this path."""
    return any(r == path or r in path.parents for r in writable_roots(settings))


def safe_read(path):
    """A file's content, but never through a link an agent may have placed."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        raise Refused(f"cannot read {path}: {error.strerror}") from None
    with open(fd, "rb") as file:
        if os.readlink(f"/proc/self/fd/{fd}") != str(path):
            raise Refused(f"{path} is reached through a link")
        return file.read(4 * 1024 * 1024)


class Tolerant(yaml.SafeLoader):
    """Reads compose's own tags such as !reset too."""


def without_tag(loader, _, node):
    """Compose's own tags, such as !override, do not hide what is below them."""
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_scalar(node)


Tolerant.add_multi_constructor("!", without_tag)


class Project:
    """A compose project, with its files frozen as they were when first read.

    Docker reads the frozen copies in place of the originals, so what was compared
    with the approval is what gets deployed.
    """

    def __init__(self, settings, folder, files=None):
        self.settings, self.folder = settings, folder
        self.rules = settings["deploy"].get("projects", {}).get(str(folder), {})
        self.files = files or self.default_files()
        self.frozen = {}
        self.copies = tempfile.TemporaryDirectory(prefix="agentbox-")
        try:
            self.load()
        except BaseException:
            self.close()
            raise

    def load(self):
        for file in self.files:
            self.freeze(file)
            self.check_links_to_files(file)
        env = self.folder / ".env"
        self.has_env = env.exists()
        if self.has_env:
            self.freeze(env)
        self.config = self.render()
        for service in self.config.get("services", {}).values():
            for entry in service.get("env_file") or []:
                path = Path(entry["path"] if isinstance(entry, dict) else entry)
                if in_reach(self.settings, path) and path.exists() and path not in self.frozen:
                    self.freeze(path)
        self.name = self.config["name"]
        rules = [service_rule(self.settings, key, service)
                 for key, service in self.config.get("services", {}).items()]
        rules += [container_rule(self.settings, info) for info in self.containers()]
        self.critical = "blocked" in rules  # could control Docker or this machine
        self.asks = "ask" in rules
        self.view = self.make_view()

    def close(self):
        self.copies.cleanup()

    def default_files(self):
        for name in COMPOSE_NAMES:
            if (self.folder / name).exists():
                overrides = [self.folder / n for n in OVERRIDE_NAMES
                             if (self.folder / n).exists()]
                return [self.folder / name, *overrides[:1]]
        raise Refused(f"no compose file in {self.folder}")

    def freeze(self, path):
        copied = Path(self.copies.name) / str(len(self.frozen))
        copied.write_bytes(safe_read(path))
        self.frozen[path] = copied

    def check_links_to_files(self, file):
        try:
            content = yaml.load(self.frozen[file].read_text(), Tolerant) or {}
        except (yaml.YAMLError, UnicodeDecodeError) as error:
            raise Refused(f"{file}: {error}") from None
        services = content.get("services") if isinstance(content, dict) else None
        if not isinstance(services, dict):
            raise Refused(f"{file} has no services")
        if "include" in content or any(
                isinstance(s, dict) and isinstance(s.get("extends"), dict)
                and "file" in s["extends"] for s in services.values()):
            raise Refused(f"{file} pulls in other compose files, which this helper does "
                          "not support. Ask the owner to deploy it.")
        # Compose shows what is in a label file, whatever file that is.
        if any(isinstance(s, dict) and "label_file" in s for s in services.values()):
            raise Refused(f"{file} uses label_file; write the labels into it instead")

    def containers(self):
        """The containers that commands for this project name would act on."""
        done = subprocess.run(["docker", "ps", "-aq", "--filter",
                               f"label=com.docker.compose.project={self.name}"],
                              capture_output=True, text=True, env=DOCKER_ENV)
        result = [inspect_container(c) for c in done.stdout.split()]
        for info in result:
            owner = info["Config"]["Labels"].get("com.docker.compose.project.working_dir", "")
            if owner != str(self.folder):
                raise Refused(f"the project name {self.name} belongs to {owner}")
        return result

    def compose(self, *arguments):
        """A docker compose command that sees the frozen files."""
        command = ["bwrap", "--dev-bind", "/", "/", "--die-with-parent"]
        for path, copied in self.frozen.items():
            command += ["--ro-bind", str(copied), str(path)]
        command += ["--chdir", str(self.folder), "--", "docker", "compose"]
        for file in self.files:
            command += ["-f", str(file)]
        if not self.has_env:
            command += ["--env-file", "/dev/null"]
        return [*command, "--project-directory", str(self.folder), *arguments]

    def environment(self):
        """Variables a start script would set, from the places agentbox.toml names."""
        env = dict(DOCKER_ENV)
        for file in map(Path, self.rules.get("env_files", [])):
            if not file.exists():
                continue
            text = (safe_read(file) if in_reach(self.settings, file) else file.read_bytes())
            for name, value in re.findall(r"(?m)^\s*(?:export\s+)?(\w+)=(.*)$", text.decode()):
                if not name.startswith(("DOCKER_", "COMPOSE_", "LD_")) and name not in DOCKER_ENV:
                    value = re.match(r"""((?:'[^']*'|"(?:\\.|[^"\\])*"|\\.|\S|\s+(?!\#))*)""",
                                     value.strip())[1]  # up to a comment
                    try:
                        env[name] = " ".join(shlex.split(value))
                    except ValueError:
                        raise Refused(f"{file}: the quotes around {name} do not match") from None
        for name, source in self.rules.get("variables", {}).items():
            file = Path(source["file"])
            found = file.exists() and re.search(source["pattern"], file.read_text())
            env[name] = found[1] if found else ""
        return env

    def render(self):
        done = subprocess.run(
            self.compose("--profile", "*", "config", "--format", "json", "--no-env-resolution"),
            capture_output=True, text=True, env=self.environment(), stdin=subprocess.DEVNULL)
        if done.returncode:
            raise Refused(f"docker compose cannot read this project:\n{done.stderr.strip()}")
        config = json.loads(done.stdout)
        if any("provider" in s for s in config.get("services", {}).values()):
            raise Refused("a service with a provider runs a program on this machine; "
                          "this helper does not support that")
        return config

    def make_view(self):
        """The settings that need approval, and where links in them lead."""
        view = copy.deepcopy(self.config)
        paths = set()
        for service in view.get("services", {}).values():
            if not self.critical:
                service.pop("environment", None)
            if self.rules.get("free_version") and "image" in service:
                service["image"] = re.sub(r"(:[\w][\w.-]*)?(@sha256:\w+)?$", "", service["image"])
            for volume in service.get("volumes") or []:
                if volume.get("type") == "bind":
                    paths.add(volume["source"])
            build = service.get("build") or {}
            more = build.get("additional_contexts") or {}
            paths.update(more.values() if isinstance(more, dict)
                         else (c.partition("=")[2] for c in more))
            if "context" in build:
                paths.add(build["context"])
                paths.add(os.path.join(build["context"], build.get("dockerfile", "Dockerfile")))
            paths.update(e["path"] if isinstance(e, dict) else e
                         for e in service.get("env_file") or [])
        for kind in ("configs", "secrets"):
            paths.update(e["file"] for e in view.get(kind, {}).values() if "file" in e)
        if self.critical:  # where these connect to matters as much as what they mount
            view["x-files"] = {str(p): hashlib.sha256(c.read_bytes()).hexdigest()
                               for p, c in self.frozen.items() if p not in self.files}
        view["x-links"] = {p: os.path.realpath(p) for p in sorted(paths)
                           if p.startswith("/") and os.path.realpath(p) != p}
        return view

    def folders(self):
        """Mounted folders and files within an agent's reach; the sandbox keeps them in place."""
        return sorted({
            v["source"] for s in self.config.get("services", {}).values()
            for v in s.get("volumes") or [] if v.get("type") == "bind"
            and in_reach(self.settings, Path(v["source"]))
            and (Path(v["source"]).is_dir() or Path(v["source"]).is_file())})

    def save_approval(self):
        write_json(approved_file(self.folder), {
            "folder": str(self.folder), "files": [str(f) for f in self.files],
            "view": self.view, "folders": self.folders()})

    def need_approval(self, action, deploys=True):
        known = read_json(approved_file(self.folder), {})
        if known.get("view") != self.view:
            title = f"changed settings of {self.folder}" if known else f"new project {self.folder}"
            ask_owner("settings", title, digest(str(self.folder), self.view),
                      folder=str(self.folder), files=[str(f) for f in self.files],
                      old=known.get("view", {}), view=self.view, folders=self.folders())
        if self.critical or (self.asks and deploys):
            built = deploys and any("build" in s for s in self.config["services"].values())
            need_grant(f"{action} in {self.folder}"
                       + (" (check `git diff` there first, it builds from that code)" if built else ""),
                       str(self.folder), action)


def gives_control(settings, source, writable):
    """Whether mounting this path gives a container power over the machine."""
    source = os.path.normpath(source or "none")
    if writable:  # a container sees the real folders, not the drafts
        for folder in map(os.path.expanduser, settings["common"]["drafts"]):
            if f"{source}/".startswith(f"{folder}/") or f"{folder}/".startswith(f"{source}/"):
                return True
    return (source in ("/", "/run", "/var/run", "/etc", "/home", "/root", "/opt", "/var",
                       str(HOME), "/opt/secrets")
            or source.endswith(("docker.sock", "containerd.sock")))


def find_project(settings, cwd, files, folder):
    """The project a compose command means, found the way compose does."""
    start = Path(os.path.normpath(os.path.join(cwd, folder or ".")))
    if files:
        paths = [Path(os.path.normpath(os.path.join(cwd, f))) for f in files]
        start = start if folder else paths[0].parent
    else:
        paths = None
        for candidate in [start, *start.parents]:
            if any((candidate / n).exists() for n in COMPOSE_NAMES):
                start = candidate
                break
        else:
            raise Refused(f"no compose file in {start} or above it")
    if not in_reach(settings, start) or os.path.realpath(start) != str(start):
        raise Refused(f"{start} is not one of the folders you work in")
    if paths and any(not in_reach(settings, p) for p in paths):
        raise Refused("compose files must be in the folders you work in")
    project = Project(settings, start, paths)
    if paths:
        try:
            usual = project.default_files()
        except Refused:
            usual = None
        if usual == paths:
            return project
        # Another set of files is another project as far as approval goes.
        known = read_json(approved_file(start), {})
        if known and known["files"] != [str(p) for p in paths]:
            project.close()
            raise Refused(f"{start} is deployed from {', '.join(known['files'])}; "
                          "leave out -f or ask the owner")
    return project


# --- containers -----------------------------------------------------------------------

def inspect_container(name):
    done = subprocess.run(["docker", "container", "inspect", "--", name], capture_output=True,
                          text=True, env=DOCKER_ENV)
    if done.returncode:
        raise Refused(f"no such container: {name}")
    return json.loads(done.stdout)[0]


def service_rule(settings, key, service):
    """The same as container_rule, for a service in a compose file."""
    names = {key, service.get("container_name", key)}
    if (names & set(settings["deploy"]["blocked"]) or service.get("privileged")
            or service.get("use_api_socket")
            or any(gives_control(settings, v.get("source"), not v.get("read_only"))
                   for v in service.get("volumes") or [])
            or {"ALL", "SYS_ADMIN", "CAP_SYS_ADMIN"} & set(service.get("cap_add") or [])):
        return "blocked"
    if names & set(settings["deploy"]["ask"]) or service.get("pid") == "host":
        return "ask"
    return None


def container_rule(settings, info):
    """'blocked', 'ask' or None for entering a container."""
    name, host = info["Name"].lstrip("/"), info["HostConfig"]
    if (name in settings["deploy"]["blocked"] or host.get("Privileged")
            or any(gives_control(settings, m.get("Source"), m.get("RW"))
                   for m in info.get("Mounts", []))
            or {"ALL", "SYS_ADMIN", "CAP_SYS_ADMIN"} & set(host.get("CapAdd") or [])):
        return "blocked"
    if name in settings["deploy"]["ask"] or host.get("PidMode") == "host":
        return "ask"
    return None


def check_links(info):
    """A stopped container mounts its folders anew, so they must still be themselves."""
    folder = info["Config"]["Labels"].get("com.docker.compose.project.working_dir")
    known = read_json(approved_file(folder), {}) if folder else {}
    allowed = known.get("view", {}).get("x-links", {})
    for mount in info.get("Mounts", []):
        source = mount.get("Source", "")
        if mount.get("Type") == "bind" and os.path.realpath(source) != allowed.get(source, source):
            raise Refused(f"{source} now leads somewhere else; ask the owner to look at it")


# --- which commands and options are fine ----------------------------------------------

def options(arguments, plain, valued, stop_at_first=False):
    """Splits options from names; anything not listed is refused.

    Returns (options as given, option names, positional arguments).
    """
    given, names, rest = [], {}, []
    items = list(arguments)
    while items:
        item = items.pop(0)
        if item == "--":
            rest += items
            break
        if not item.startswith("-") or item == "-":
            rest.append(item)
            if stop_at_first:
                rest += items
                break
            continue
        name, equals, value = item.partition("=")
        if name in plain:
            given.append(item)
            names[name] = value or True
        elif name in valued:
            if not equals:
                if not items:
                    raise Refused(f"{name} needs a value")
                value = items.pop(0)
            given.append(f"{name}={value}" if name.startswith("--") else name)
            if not name.startswith("--"):
                given.append(value)
            names[name] = value
        elif re.match(r"-[a-zA-Z].", item) and item[:2] in valued:  # -n5
            items = [item[:2], item[2:], *items]
        elif re.match(r"-[a-zA-Z].", item) and item[:2] in plain:  # -it
            items = [item[:2], f"-{item[2:]}", *items]
        else:
            raise Refused(f"the deploy helper does not allow the option {name}")
    return given, names, rest


# Options of commands that only read. (without value, with value)
READ = {
    "ps": (["-a", "--all", "-q", "--quiet", "--no-trunc", "-s", "--size", "-l", "--latest",
            "--services", "--orphans"],
           ["-f", "--filter", "--format", "-n", "--last", "--status"]),
    "logs": (["-f", "--follow", "-t", "--timestamps", "--details", "--no-color",
              "--no-log-prefix"], ["-n", "--tail", "--since", "--until", "--index"]),
    "images": (["-a", "--all", "-q", "--quiet", "--no-trunc", "--digests"],
               ["-f", "--filter", "--format"]),
    "ls": (["-a", "--all", "-q", "--quiet", "--no-trunc"], ["-f", "--filter", "--format"]),
    "top": ([], []),
    "port": ([], ["--protocol", "--index"]),
    "stats": (["-a", "--all", "--no-stream", "--no-trunc"], ["--format"]),
    "version": (["--short"], ["-f", "--format"]),
    "info": ([], ["-f", "--format"]),
    "history": (["-q", "--quiet", "--no-trunc"], ["--format"]),
    "df": (["-v", "--verbose"], ["--format"]),
    "diff": ([], []),
}
ACT = (["--no-deps"], ["-t", "--time", "--timeout", "-s", "--signal"])
UP = (["-d", "--detach", "--build", "--force-recreate", "--no-deps", "--remove-orphans",
       "--no-build", "--wait", "--no-recreate", "--quiet-pull", "--quiet-build", "--no-start",
       "--always-recreate-deps", "--no-color", "-y", "--yes"],
      ["-t", "--timeout", "--wait-timeout", "--pull"])
CREATE = (["--build", "--force-recreate", "--remove-orphans", "--no-build", "--no-recreate",
           "--quiet-pull", "-y", "--yes"], ["--pull"])
BUILD = (["--no-cache", "--pull", "-q", "--quiet", "--with-dependencies"],
         ["--progress", "--build-arg"])
EXEC = (["-d", "--detach", "-i", "--interactive", "-t", "--tty", "-T", "--no-tty", "--no-TTY"],
        ["-u", "--user", "-w", "--workdir", "-e", "--env", "--index"])
NOT_ALLOWED = ("The deploy helper does not offer `docker {}`. It has: ps, logs, inspect, images, "
               "stats, top, port, restart, stop, start, kill, exec, manifest inspect, and for compose also up, "
               "create, build, pull, down, rm, config, ls.")


def is_pinned(image):
    """A tag with a number in it, or a digest; not latest, stable and the like."""
    if "@sha256:" in image:
        return True
    tag = image.rsplit("/", 1)[-1].partition(":")[2]
    return any(c.isdigit() for c in tag)


def exec_command(settings, info, given, inner, title):
    rule = container_rule(settings, info)
    name = info["Name"].lstrip("/")
    if rule == "blocked":
        raise Refused(f"{name} can control this machine, so agents may not enter it")
    if rule == "ask":
        need_grant(f"run in {name}: {json.dumps(inner)}", "exec", name, given, inner)
    if not inner:
        raise Refused(f"{title}: which command?")
    # There is never a terminal on this side.
    given = [g for g in given if g not in ("-t", "--tty", "-T", "--no-tty", "--no-TTY")]
    return ["docker", "exec", *given, info["Id"], *inner]


def compose_command(settings, cwd, arguments):
    """Returns the command to run and the project to close afterwards."""
    given, names, rest = [], {}, []
    files, items = [], list(arguments)
    # -f can be repeated, which options() does not keep.
    while items and items[0].startswith("-"):
        item = items.pop(0)
        name, equals, value = item.partition("=")
        if name in ("-f", "--file", "-p", "--project-name", "--project-directory", "--profile",
                    "--progress", "--ansi"):
            value = value if equals else (items.pop(0) if items else "")
            if name in ("-f", "--file"):
                files.append(value)
            else:
                names[name] = value
                if name in ("--profile", "--progress", "--ansi"):
                    given += [name, value]
        else:
            raise Refused(f"the deploy helper does not allow the option {name}")
    if not items:
        raise Refused(NOT_ALLOWED.format("compose"))
    action, rest = items[0], items[1:]
    if action == "version":
        return ["docker", "compose", "version", *options(rest, *READ["version"])[0]], None
    if action == "ls":
        return ["docker", "compose", "ls", *options(rest, *READ["ls"])[0]], None
    project = find_project(settings, cwd, files, names.get("--project-directory"))
    try:
        wanted = names.get("-p") or names.get("--project-name")
        if wanted and wanted != project.name:
            raise Refused(f"this project is called {project.name}, not {wanted}")
        return compose_action(settings, project, given, action, rest), project
    except BaseException:
        project.close()
        raise


def compose_action(settings, project, flags, action, rest):
    def run(*arguments):
        return project.compose(*flags, *arguments)

    services = project.config.get("services", {})

    def service_names(chosen):
        unknown = [s for s in chosen if s not in services]
        if unknown:
            raise Refused(f"no such service: {', '.join(unknown)}")
        return chosen

    title = f"docker compose {action} {' '.join(rest)}".strip()
    if action in ("ps", "logs", "images", "top", "port", "stats"):
        given, _, chosen = options(rest, *READ[action])
        return run(action, *given, "--", *chosen)
    if action == "config":
        if project.critical:
            raise Refused("the settings of this project can control this machine and stay hidden")
        given, _, chosen = options(rest, ["--services", "--images", "--volumes", "-q", "--quiet"],
                                   ["--format"])
        return run("config", "--no-env-resolution", *given, "--", *service_names(chosen))
    if action in ("restart", "stop", "start", "kill", "down", "rm"):
        extra = {"down": ["--remove-orphans", "-v", "--volumes"],
                 "rm": ["-f", "--force", "--stop", "-s", "-v", "--volumes"]}.get(action, [])
        valued = [] if action == "rm" else ACT[1]
        given, names, chosen = options(rest, ACT[0] + extra, valued)
        # Also for these: a changed file could add commands to run when a container stops.
        project.need_approval(title, deploys=False)
        if {"-v", "--volumes"} & set(names) and not project.critical:
            need_grant(f"{title} in {project.folder}", str(project.folder), action, rest)
        if action in ("restart", "start"):
            done = subprocess.run(run("ps", "-aq", "--", *service_names(chosen)),
                                  capture_output=True, text=True, env=project.environment())
            for container in done.stdout.split():
                check_links(inspect_container(container))
        if action == "rm" and not {"-f", "--force"} & set(names):
            given.append("--force")
        return run(action, *given, "--", *service_names(chosen))
    if action == "exec":
        given, names, rest = options(rest, *EXEC, stop_at_first=True)
        if not rest:
            raise Refused("exec: which service?")
        index = names.get("--index", "1")
        given = [g for g in given if not g.startswith("--index")]
        service = service_names(rest[:1])[0]
        done = subprocess.run(run("ps", "-q", "--", service), capture_output=True, text=True,
                              env=project.environment())
        containers = done.stdout.split()
        if not index.isdigit() or not 0 < int(index) <= len(containers):
            raise Refused(f"{service} is not running")
        # compose keeps stdin open by default, docker does not.
        if not {"-d", "--detach"} & set(names):
            given = [g for g in given if g not in ("-i", "--interactive")] + ["-i"]
        return exec_command(settings, inspect_container(containers[int(index) - 1]), given,
                            rest[1:], title)
    if action == "pull":
        given, _, chosen = options(rest, ["-q", "--quiet", "--include-deps", "--ignore-buildable",
                                          "--ignore-pull-failures"], ["--policy"])
        project.need_approval(title)
        need_pull(project, service_names(chosen) or list(services), title)
        return run("pull", *given, "--", *chosen)
    if action in ("up", "create", "build"):
        given, names, chosen = options(rest, *{"up": UP, "create": CREATE, "build": BUILD}[action])
        service_names(chosen)
        project.need_approval(title, deploys=action != "build")
        if names.get("--pull") not in (None, True, "never", "missing"):
            need_pull(project, chosen or list(services), title)
        if action == "up":
            if project.rules.get("start") is False:
                keep = [g for g in given if g.partition("=")[0] in CREATE[0] + CREATE[1]]
                return run("create", *keep, "--", *chosen)
            if not {"-d", "--detach", "--no-start", "--wait"} & set(names):
                given.append("--detach")
        return run(action, *given, "--", *chosen)
    raise Refused(NOT_ALLOWED.format(f"compose {action}"))


def need_pull(project, services, title):
    if project.rules.get("free_version") or project.critical:  # that has asked already
        return
    services = list(services)
    for name in services:  # grows: what they depend on is pulled as well
        services += [d for d in project.config["services"].get(name, {}).get("depends_on") or {}
                     if d not in services]
    floating = sorted({s["image"] for n, s in project.config["services"].items()
                       if n in services and "image" in s and "build" not in s
                       and not is_pinned(s["image"])})
    if floating:
        need_grant(f"{title} in {project.folder} (new versions of {', '.join(floating)})",
                   str(project.folder), "pull", floating)


def docker_command(settings, cwd, arguments):
    """The command to run and the project to close afterwards, or Refused."""
    used.grants = []
    command, project = check_docker(settings, cwd, arguments)
    try:
        for grant in used.grants:
            grant.unlink()
    except FileNotFoundError:
        if project:
            project.close()
        raise Refused("this approval has just been used by another command") from None
    return command, project


def check_docker(settings, cwd, arguments):
    if not arguments:
        raise Refused(NOT_ALLOWED.format(""))
    action, rest = arguments[0], arguments[1:]
    if action == "compose":
        return compose_command(settings, cwd, rest)
    if action == "manifest":
        # Only reading: the other subcommands can publish to a registry.
        if rest[:1] != ["inspect"]:
            raise Refused(NOT_ALLOWED.format(" ".join(["manifest", *rest[:1]])))
        given, _, names = options(rest[1:], ["-v", "--verbose"], [])
        return ["docker", "manifest", "inspect", *given, "--", *names], None
    group = None
    if action in ("container", "image", "network", "volume", "system") and rest:
        group, action, rest = action, rest[0], rest[1:]
        allowed = {"container": {"ls", "ps", "logs", "inspect", "stats", "top", "port", "restart",
                                 "stop", "start", "kill", "exec", "diff"},
                   "image": {"ls", "inspect", "history"}, "network": {"ls", "inspect"},
                   "volume": {"ls", "inspect"}, "system": {"df", "info"}}[group]
        if action not in allowed:
            raise Refused(NOT_ALLOWED.format(f"{group} {action}"))
        if group == "container":
            group, action = None, "ps" if action == "ls" else action
    prefix = ["docker", *([group] if group else []), action]
    if action == "inspect":
        given, _, names = options(rest, ["-s", "--size"], ["-f", "--format", "--type"])
        if not group:
            for name in names:
                try:
                    info = inspect_container(name)
                except Refused:
                    continue
                if container_rule(settings, info) == "blocked":
                    raise Refused(f"{name} can control this machine; its settings stay hidden")
        return [*prefix, *given, "--", *names], None
    if action in READ and (group or action not in ("ls", "df")):
        given, _, names = options(rest, *READ[action])
        return [*prefix, *given, *(["--", *names] if names else [])], None
    if group:
        raise Refused(NOT_ALLOWED.format(f"{group} {action}"))
    if action in ("restart", "stop", "start", "kill"):
        given, _, names = options(rest, [], ACT[1])
        for name in names:
            info = inspect_container(name)
            if container_rule(settings, info) == "blocked":
                need_grant(f"docker {action} {name}", action, name)
            if action in ("restart", "start"):
                check_links(info)
        return [*prefix, *given, "--", *names], None
    if action == "exec":
        given, _, rest = options(rest, *EXEC, stop_at_first=True)
        if not rest:
            raise Refused("exec: which container?")
        return exec_command(settings, inspect_container(rest[0]), given, rest[1:],
                            "docker exec"), None
    raise Refused(NOT_ALLOWED.format(action))


# --- git over the owner's GitHub key --------------------------------------------------

GIT = re.compile(r"(git-upload-pack|git-receive-pack) '/?([\w.-]+/[\w.-]+)'")
NOTHING = "0" * 40


def git_command(host, command):
    match = GIT.fullmatch(command)
    if host not in ("git@github.com", "github.com") or not match:
        raise Refused("only git fetch and push with github.com go through the owner's key")
    return ["ssh", "-T", "-o", "BatchMode=yes", "git@github.com", f"{match[1]} '{match[2]}'"]


def is_ancestor(settings, cwd, old, new):
    """Whether `new` builds on `old`.

    The repository belongs to the agent, and git would believe a forged history in it. So
    git only hands out the commits, in a sandbox of its own, and each hash is checked here.
    """
    command = ["bwrap", "--unshare-all", "--die-with-parent", "--clearenv",
               "--setenv", "PATH", "/usr/bin", "--setenv", "HOME", "/tmp",
               "--ro-bind", "/usr", "/usr",
               "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
               "--symlink", "usr/bin", "/bin", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for root in writable_roots(settings):
        command += ["--ro-bind-try", str(root), str(root)]
    git = subprocess.Popen([*command, "--", "git", "-C", cwd, "cat-file", "--batch"],
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL)
    queue, seen = deque([new]), {new}
    try:
        while queue:
            commit = queue.popleft()
            if commit == old:
                return True
            git.stdin.write(commit.encode() + b"\n")
            git.stdin.flush()
            head = git.stdout.readline().split()
            if head[1:] == [b"missing"]:
                continue
            if len(head) != 3 or head[1] != b"commit":
                return False
            body = git.stdout.read(int(head[2]) + 1)[:-1]
            if hashlib.sha1(b"commit %d\0" % len(body) + body).hexdigest() != commit:
                return False
            for line in body.partition(b"\n\n")[0].split(b"\n"):
                if line.startswith(b"parent ") and (parent := line[7:].decode()) not in seen:
                    seen.add(parent)
                    queue.append(parent)
        return False
    except (OSError, ValueError):
        return False
    finally:
        git.kill()
        git.communicate()


def check_push(settings, cwd, lines):
    """Refuses pushes that delete or rewrite something on GitHub."""
    for line in lines:
        if re.fullmatch(rb"shallow [0-9a-f]{40}\n?", line):
            continue
        match = re.fullmatch(r"([0-9a-f]{40}) ([0-9a-f]{40}) (\S+)",
                             line.split(b"\0")[0].decode(errors="replace").strip())
        if not match:
            raise Refused("this kind of push is not supported")
        old, new, ref = match.groups()
        if new == NOTHING:
            raise Refused(f"deleting {ref} on GitHub is left to the owner")
        if old != NOTHING and not in_reach(settings, Path(cwd)):
            raise Refused(f"cannot check this push to {ref}: {cwd} exists only in the sandbox. "
                          "Clone into one of the folders you work in and push from there")
        if old != NOTHING and not (ref.startswith("refs/heads/")
                                   and is_ancestor(settings, cwd, old, new)):
            raise Refused(f"{ref} on GitHub has commits this push would drop. Fetch and merge "
                          "first; force pushes are left to the owner")


class PushFilter:
    """Holds back a push until its list of changes has been checked."""

    def __init__(self, check):
        self.check, self.buffer, self.done = check, b"", False

    def feed(self, data):
        if self.done:
            return data
        self.buffer += data
        lines, position = [], 0
        while len(self.buffer) >= position + 4:
            try:
                size = int(self.buffer[position:position + 4], 16)
            except ValueError:
                raise Refused("this kind of push is not supported") from None
            if size == 0:
                self.check(lines)
                self.done = True
                return self.buffer
            if size < 5:
                raise Refused("this kind of push is not supported")
            if len(self.buffer) < position + size:
                break
            lines.append(self.buffer[position + 4:position + size])
            position += size
        if len(self.buffer) > 1024 * 1024:
            raise Refused("this push changes too many branches at once")
        return b""


# --- the service ----------------------------------------------------------------------
# After one line of JSON, both sides send frames: a type byte, a length, the data.
# From the agent: 0 input (empty: end of input). To the agent: 1 output, 2 errors, 3 exit code.

def send(connection, lock, kind, data):
    with lock:
        connection.sendall(struct.pack("!BI", kind, len(data)) + data)


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        lock, project, code = threading.Lock(), None, 1
        request = {}
        try:
            settings = self.server.settings()
            request = json.loads(self.rfile.readline(1024 * 1024))
            cwd = os.path.normpath(str(request["cwd"]))
            guard = None
            if request["kind"] == "git":
                command = git_command(str(request["host"]), str(request["command"]))
                if "git-receive-pack" in command[-1]:
                    guard = PushFilter(lambda lines: check_push(settings, cwd, lines))
            elif request["kind"] == "docker":
                command, project = docker_command(settings, cwd, list(map(str, request["argv"])))
            elif request["kind"] == "drafts":
                announce_drafts(settings)
            else:
                raise Refused("unknown request")
            env = project.environment() if project else DOCKER_ENV
            code = self.run(command, lock, guard, None if request["kind"] == "git" else env)
        except Refused as reason:
            self.tell(lock, str(reason))
            if getattr(reason, "news", None):
                threading.Thread(target=notify, args=(
                    settings, request.get("agent"), reason.news)).start()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as error:  # say so instead of hanging up
            self.tell(lock, f"deploy helper: {type(error).__name__}: {error}")
        finally:
            if project:
                project.close()
        print(json.dumps({"exit": code, **{k: v for k, v in request.items() if k != "kind"}}),
              flush=True)
        with contextlib.suppress(OSError):
            send(self.connection, lock, 3, struct.pack("!I", code))

    def tell(self, lock, text):
        with contextlib.suppress(OSError):
            send(self.connection, lock, 2, (text + "\n").encode())

    def run(self, command, lock, guard, env):
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, env=env, start_new_session=True)
        refused = []

        def pump(stream, kind):
            with contextlib.suppress(OSError):
                while data := stream.read1(65536):
                    send(self.connection, lock, kind, data)

        def feed():
            try:
                while True:
                    kind, size = struct.unpack("!BI", self.rfile.read(5))
                    if size == 0:
                        break
                    data = self.rfile.read(size)
                    process.stdin.write(guard.feed(data) if guard else data)
                    process.stdin.flush()
                process.stdin.close()
                if self.rfile.read(1) == b"":  # the agent is gone
                    raise EOFError
            except Refused as reason:
                refused.append(reason)
                process.terminate()
            except (struct.error, EOFError):
                process.terminate()
            except (OSError, ValueError):
                pass

        threads = [threading.Thread(target=pump, args=(process.stdout, 1), daemon=True),
                   threading.Thread(target=pump, args=(process.stderr, 2), daemon=True)]
        for thread in threads:
            thread.start()
        threading.Thread(target=feed, daemon=True).start()
        code = process.wait()
        for thread in threads:
            thread.join(timeout=5)
        if refused:
            raise refused[0]
        return code if code >= 0 else 128 - code


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    @staticmethod
    def settings():
        return load_settings()


def load_settings():
    file = os.environ.get("AGENTBOX_CONFIG", Path(__file__).resolve().parent / "agentbox.toml")
    return tomllib.loads(Path(file).read_text())


def serve():
    SOCKET.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    SOCKET.unlink(missing_ok=True)
    os.umask(0o077)
    with Server(str(SOCKET), Handler) as server:
        server.serve_forever()


# --- the owner's side -----------------------------------------------------------------

def show(request):
    print(f"\n{request['title'].encode('unicode_escape').decode()}")
    if request["kind"] == "settings":
        lines = [json.dumps(v, indent=2, sort_keys=True).splitlines()
                 for v in (request["old"], request["view"])]
        for line in list(difflib.unified_diff(*lines, "approved", "wanted", lineterm=""))[2:]:
            colour = {"+": "\033[32m", "-": "\033[31m"}.get(line[0], "")
            print(f"  {colour}{line}\033[0m")
        print("\nApproving allows these settings from now on.")
    else:
        print("Approving allows this once, within the next hour.")


def approve(file):
    request = json.loads(file.read_text())
    show(request)
    if input("Allow? [y/N] ").strip().lower() != "y":
        if input("Forget the request? [y/N] ").strip().lower() == "y":
            file.unlink()
        return
    if request["kind"] == "settings":
        write_json(approved_file(request["folder"]),
                   {k: request[k] for k in ("folder", "files", "view", "folders")})
    else:
        (STATE / "grants").mkdir(parents=True, exist_ok=True)
        (STATE / "grants" / request["key"]).touch()
    file.unlink()
    print("Allowed. The agent can repeat its command.")


def baseline(settings):
    """Approves every compose project Docker knows, as it is now."""
    done = subprocess.run(["docker", "compose", "ls", "-a", "--format", "json"],
                          capture_output=True, text=True, check=True)
    for entry in json.loads(done.stdout):
        files = [Path(f) for f in entry["ConfigFiles"].split(",")]
        try:
            project = Project(settings, files[0].parent, files)
        except Refused as reason:
            print(f"  skipped   {entry['Name']}: {reason}")
            continue
        project.save_approval()
        note = " (deploying asks)" if project.asks else ""
        note = " (always asks)" if project.critical else note
        print(f"  approved  {entry['Name']}{note}")
        project.close()


def drafts_waiting(settings):
    """Folders with a draft to look at, and those whose draft cannot be read."""
    changed, broken = [], []
    for folder in drafts.folders(settings):
        try:
            if drafts.summary(folder.sync()):
                changed.append(folder)
        except (OSError, ValueError, drafts.Problem) as error:
            broken.append((folder, error))
    return changed, broken


def command_line(settings, command, arguments):
    if os.environ.get("AGENTBOX"):
        sys.exit("agentbox: this works only outside the sandbox")
    if command == "baseline":
        baseline(settings)
        (STATE / "baseline").touch()
        return
    files = sorted((STATE / "pending").glob("*.json"), key=lambda f: f.stat().st_mtime)
    changed, broken = drafts_waiting(settings)
    if command == "pending":
        lines = [f"{f.stem}  {json.loads(f.read_text())['title']}" for f in files]
        lines += [drafts.summary(f) for f in changed]
        lines += [f"{f.title}  draft cannot be read: {error}" for f, error in broken]
        for line in lines or ["Nothing is waiting."]:
            print(drafts.printable(line))
        return
    if arguments:
        name = arguments[0].rstrip("/")
        files = [f for f in files if f.stem == name]
        changed = [f for f in changed if f.title == name]
        broken = [(f, error) for f, error in broken if f.title == name]
    if not (files or changed or broken):
        sys.exit("Nothing is waiting under that name." if arguments else "Nothing is waiting.")
    for file in files:
        approve(file)
    for folder in changed:
        drafts.approve(folder)
    for folder, error in broken:
        drafts.discard(folder, error)


if __name__ == "__main__":
    if sys.argv[1:] != ["serve"]:
        sys.exit("usage: deploy.py serve")
    serve()
