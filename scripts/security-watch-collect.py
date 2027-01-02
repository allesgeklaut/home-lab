#!/usr/bin/python3 -S
"""Read-only security collection for the security-watch agent.

Inventories the main host and configured SSH hosts (Docker containers with
runtime binary/Python/npm probes, host OS packages), queries OSV for the
selected packages, fetches CISA's known-exploited catalog, and lists the
repository's Dependabot branches. Standard library only: no LLM calls and no
model output is ever executed; the collection path reads no credential values
(notify() reads only its ntfy token). The successor
(security-watch-agent/) imports this script's collection functions plus the
ntfy notify() helper and owns the 07:00 cron; running this file directly
prints the sanitized inventory for debugging. Remote collection ships a
fixed, read-only collector over SSH.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
import inspect
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent


OSV = "https://api.osv.dev/v1/querybatch"


OSV_VULN = "https://api.osv.dev/v1/vulns/"


RECEIPT_DETAIL_CAP = 600  # Distinct advisory detail fetches per run; beyond it receipts carry ids only.
RECEIPT_DETAIL_WORKERS = 8
# The daily run shares its time limit with the review: a slow database must not
# spend it. What is not read by then counts as unread.
DETAIL_BUDGET_SECONDS = 150
CLOSURE_BUDGET_SECONDS = 30
# Short, so that requests already in flight end soon after a budget does.
DETAIL_TIMEOUT_SECONDS = 10


KEV = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"


VERSION = re.compile(r"v?([0-9][A-Za-z0-9_.+~:!-]{0,100})\Z")


PYTHON_PACKAGES = (
    "open-webui", "mcpo", "open-terminal", "litellm", "cryptography",
    "fastapi", "starlette", "mcp", "fastmcp", "httpx", "aiohttp",
    "brotli", "brotlicffi",
)


BINARY_PROBES = {
    "paperless-ngx": ["python", "-S", "-c", "import runpy; print(runpy.run_path('/usr/src/paperless/src/paperless/version.py')['__full_version_str__'])"],
    "postgres": ["postgres", "--version"],
    "redis": ["redis-server", "--version"],
    "valkey": ["valkey-server", "--version"],
    "cloudflared": ["cloudflared", "--version"],
    "adguardhome": ["/opt/adguardhome/AdGuardHome", "--version"],
}


DEPENDABOT_REFSPEC = "+refs/heads/dependabot/*:refs/remotes/origin/dependabot/*"


PROBE_PYTHON = """
import importlib.metadata as m, json, sys
result = {}
for name in sys.argv[1:]:
    try: result[name] = m.version(name)
    except m.PackageNotFoundError: pass
print(json.dumps(result))
"""


PROBE_NPM = """
import glob, json, re
result = set()
for path in glob.glob('/proc/[0-9]*/cmdline'):
    try:
        command = open(path, 'rb').read().replace(b'\\0', b' ').decode()
    except (OSError, UnicodeError): continue
    if command.startswith('npm exec '):
        result.update(re.findall(r'([@a-zA-Z0-9_/.-]+)@(\\d+\\.\\d+\\.\\d+(?:[-+][a-zA-Z0-9.-]+)?)', command))
print(json.dumps(sorted(result)))
"""


KEV_TOKEN_ALIASES = {"postgresql": "postgres"}


KEV_GENERIC_TOKENS = frozenset({
    "aio", "all", "and", "api", "app", "application", "applications", "base",
    "bin", "built", "ce", "center", "cli", "client", "cloud", "code", "common",
    "community", "components", "core", "daemon", "data", "database", "datacenter",
    "db", "edition", "ee", "enterprise", "for", "gateway", "image", "in", "io",
    "js", "library", "linux", "manager", "management", "multiple", "node",
    "office", "on", "one", "online", "open", "os", "oss", "package", "platform",
    "plug", "plugin", "product", "products", "proxy", "runtime", "secure",
    "security", "server", "service", "services", "software", "source", "suite",
    "system", "systems", "the", "tool", "tools", "ui", "web", "webserver",
    "with",
})


class WatchError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward authentication to a redirect target.


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def version(value):
    match = VERSION.fullmatch(str(value or ""))
    return match.group(1) if match else None


def probe_version(output):
    r"""Version from a runtime probe's output, or None.

    The optional leading "v" must be consumed before the digits: "AdGuard
    Home, version v1.0.1" has no word boundary between "v" and "1", so a
    bare \b form would capture the tail ("0.1") instead of the version.
    """
    match = re.search(r"\bv?(\d+\.\d+(?:\.\d+)?(?:[-+][A-Za-z0-9.-]+)?)\b", output)
    return match[1] if match else None


def command(args, timeout=15):
    try:
        return subprocess.run(args, check=True, capture_output=True, text=True, timeout=timeout,
                              env={**os.environ, "LC_ALL": "C"}).stdout
    except (OSError, subprocess.SubprocessError):
        raise WatchError(f"Local probe failed: {args[0]}") from None


def read_key(path):
    try:
        value = Path(path).expanduser().read_text().strip()
    except OSError:
        raise WatchError(f"Cannot read credential file: {path}") from None
    if not value or "\n" in value or "\r" in value:
        raise WatchError("Missing or invalid credential")
    return value


def request_json(url, payload=None, timeout=30, retry=False, method=None):
    headers = {"Accept": "application/json", "User-Agent": "homelab-security-watch/1"}
    data = None if payload is None else json.dumps(payload).encode()
    if data is not None:
        headers["Content-Type"] = "application/json"
    for attempt in range(2 if retry else 1):
        try:
            with build_opener(NoRedirect()).open(Request(url, data=data, headers=headers, method=method), timeout=timeout) as response:
                raw = response.read(8_000_001)
                if len(raw) > 8_000_000:
                    raise WatchError("API response exceeds size limit")
                return json.loads(raw)
        except HTTPError as error:
            if attempt == 0 and retry and error.code in (429, 500, 502, 503, 504):
                time.sleep(2)
                continue
            raise WatchError(f"{urlsplit(url).hostname}: HTTP {error.code}") from None
        except (URLError, TimeoutError, OSError, HTTPException):
            if attempt == 0 and retry:
                time.sleep(2)
                continue
            raise WatchError(f"{urlsplit(url).hostname}: network failure") from None
        except (ValueError, UnicodeError):
            raise WatchError(f"{urlsplit(url).hostname}: invalid JSON") from None


def public_url(value):
    if not isinstance(value, str) or len(value) > 2000 or any(c.isspace() for c in value):
        return False
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return False
    try:
        host = parsed.hostname.lower()
    except ValueError:
        return False
    try:
        ipaddress.ip_address(host)
        return False  # Reports should cite public named advisory sites, not IPs.
    except ValueError:
        return "." in host and not host.endswith((".local", ".internal", ".localhost"))


def product_normalized(value):
    text = re.sub(r"[^a-z0-9]+", "", str(value or "").lower())
    return KEV_TOKEN_ALIASES.get(text, text)


def product_tokens(value):
    tokens = set()
    for token in re.findall(r"[a-z0-9]+", str(value or "").lower()):
        token = KEV_TOKEN_ALIASES.get(token, token)
        if len(token) >= 2 and token not in KEV_GENERIC_TOKENS:
            tokens.add(token)
    return tokens


def product_keys(value):
    keys = product_tokens(value)
    normalized = product_normalized(value)
    if normalized and normalized not in KEV_GENERIC_TOKENS:
        keys.add(normalized)
    return keys


def inventory_product_keys(inventory):
    keys = set()

    def add(value):
        keys.update(product_keys(value))

    def add_normalized(value):
        normalized = product_normalized(value)
        if normalized and normalized not in KEV_GENERIC_TOKENS:
            keys.add(normalized)

    for component in inventory.get("components", []):
        image = str(component.get("image", ""))
        reference = image.split("@", 1)[0]
        parts = reference.split("/")
        # Drop a registry host, but keep the repository path as one exact key.
        if len(parts) > 1 and ("." in parts[0] or ":" in parts[0] or parts[0] == "localhost"):
            parts = parts[1:]
        leaf = parts[-1].split(":", 1)[0]
        add(leaf)
        # Keep the full repository path as one exact key. Do not add arbitrary
        # namespace tokens (e.g. "apache" for apache/tika): they over-match
        # unrelated KEV products such as Apache HTTP Server.
        add_normalized("/".join(parts).split(":", 1)[0])
        add(str(component.get("id", "")).split(":")[-1])
    for package in inventory.get("packages", []):
        add(package.get("name", ""))
    for package in inventory.get("host", {}).get("packages", []):
        add(str(package.get("name", "")).split(":")[0])
    for remote in inventory.get("remote_hosts", []):
        for package in remote.get("host", {}).get("packages", []):
            add(str(package.get("name", "")).split(":")[0])
    return keys


def host_has_kernel(inventory):
    hosts = [inventory.get("host", {})] + [remote.get("host", {}) for remote in inventory.get("remote_hosts", [])]
    if any(str(host.get("kernel", "")).strip() not in ("", "unknown") for host in hosts):
        return True
    return any(str(package.get("name", "")).split(":")[0].startswith("linux-image")
               for host in hosts for package in host.get("packages", []))


def host_has_docker_engine(inventory):
    hosts = [inventory.get("host", {})] + [remote.get("host", {}) for remote in inventory.get("remote_hosts", [])]
    for host in hosts:
        for package in host.get("packages", []):
            name = str(package.get("name", "")).split(":")[0]
            if name == "docker-ce":
                return True
    return False


def kev_relevant(entry, inventory_keys, kernel, docker_engine):
    vendor = product_normalized(entry.get("vendorProject"))
    product = product_normalized(entry.get("product"))
    if kernel and vendor == "linux" and product == "kernel":
        return True
    if docker_engine and vendor == "docker" and product == "dockerengine":
        return True
    if product and product in inventory_keys:
        return True
    tokens = product_tokens(entry.get("product"))
    return bool(tokens) and tokens <= inventory_keys


def relevant_kev_candidates(candidates, inventory):
    keys = inventory_product_keys(inventory)
    kernel = host_has_kernel(inventory)
    docker_engine = host_has_docker_engine(inventory)
    relevant = [entry for entry in candidates
                if isinstance(entry, dict) and kev_relevant(entry, keys, kernel, docker_engine)]
    return relevant, len(candidates) - len(relevant)


def image_reference(raw):
    # Public registry references only; do not disclose private registry domains.
    raw = str(raw)
    if not re.fullmatch(r"[A-Za-z0-9_./:@-]{1,240}", raw):
        return "local-image"
    first = raw.split("/")[0]
    public = {"ghcr.io", "docker.io", "quay.io", "lscr.io", "mcr.microsoft.com", "registry.gitlab.com"}
    if "/" in raw and ("." in first or ":" in first) and first not in public:
        return "private-image"
    if re.fullmatch(r"(?:sha256:)?[0-9a-f]{12,64}", raw):
        return "local-image"
    return raw


def label_matches_image(image, source):
    # Locally built images often inherit Ubuntu/uv's OCI version labels.
    # Only use a label as an application hint if its source matches the image.
    ignored = {"docker", "server", "image", "library", "linuxserver", "local"}
    words = lambda text: {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) >= 4} - ignored
    if not public_url(source or ""):
        return False
    return bool(words(image.split(":")[0]) & words(urlsplit(source).path))


def exposure(ports, network, override=None):
    if override:
        return override
    if network == "host":
        return "host networking; external reachability unknown"
    bindings = [binding for group in (ports or {}).values() if group for binding in group]
    if not bindings:
        return "unpublished; proxy/tunnel access unknown"
    if all(binding.get("HostIp") in ("127.0.0.1", "::1") for binding in bindings):
        return "loopback-published; proxy/tunnel access unknown"
    return "network-published; external reachability unknown"


def collect_local_inventory(config):
    os_info = {}
    for line in Path("/etc/os-release").read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep:
            os_info[key] = value.strip('"')
    inventory = {
        "collected_at": now(),
        "host": {
            "alias": config["host_alias"], "distribution": os_info.get("ID", "unknown"),
            "release": os_info.get("VERSION_ID", "unknown"),
            "base_release": os_info.get("UBUNTU_CODENAME", "unknown"),
            "kernel": command(["uname", "-r"]).strip(), "packages": [],
        },
        "components": [], "packages": [], "package_probes": [],
        "coverage_gaps": [
            "Selected host/Python packages and MCP direct dependencies only; no full image/transitive scan.",
            "Custom application dependencies and host services outside Docker are not fully inventoried.",
            "Host package applicability requires distro advisory research; apt cache is not refreshed by this script.",
        ],
    }
    installed = command(["dpkg-query", "-W", "-f=${binary:Package}\t${Version}\t${db:Status-Status}\t${source:Package}\n"])
    for row in installed.splitlines():
        name, installed_version, status, source = row.split("\t")
        base = name.split(":")[0]
        if (base in config["host_packages"] or any(base.startswith(p) for p in config.get("host_package_prefixes", []))) and status == "installed":
            # "name" keeps the :arch suffix dpkg reported; receipts join on
            # the arch-stripped name. "source" is the dpkg source package -
            # OSV's distro data is source-indexed.
            inventory["host"]["packages"].append(
                {"name": name, "version": installed_version, "source": source or base}
            )
    # InRelease mtime is the upstream publication date, NOT last apt update.
    stamp = Path("/var/lib/apt/periodic/update-success-stamp")
    inventory["host"]["apt_last_successful_refresh"] = (
        datetime.fromtimestamp(stamp.stat().st_mtime, timezone.utc).isoformat() if stamp.exists() else "unknown"
    )
    try:
        updates = command(["apt", "list", "--upgradable"])
        inventory["host"]["pending_updates_from_local_cache"] = [
            {"name": match[1], "candidate": match[2], "installed": match[3]}
            for line in updates.splitlines()
            if (match := re.match(r"^([^/]+)/\S+\s+(\S+)\s+\S+\s+\[upgradable from: ([^\]]+)\]", line))
        ]
    except WatchError:
        inventory["coverage_gaps"].append("Host: pending package updates could not be read.")
    try:
        ids = command(["docker", "ps", "-aq"]).split()
    except WatchError:
        inventory["coverage_gaps"].append("Docker inventory unavailable (not installed or existing user lacks access); no sudo attempted.")
        return inventory
    fmt = ('{"id":{{json .Name}},"image":{{json .Config.Image}},"state":{{json .State.Status}},'
           '"image_id":{{json .Image}},"network":{{json .HostConfig.NetworkMode}},"ports":{{json .NetworkSettings.Ports}}}')
    rows = command(["docker", "inspect", "--format", fmt, *ids]).splitlines() if ids else []
    images = {}
    for row in rows:
        item = json.loads(row)
        name = item["id"].lstrip("/")
        if item["image_id"] not in images:
            try:
                label_fmt = ('{"version":{{json (index .Config.Labels "org.opencontainers.image.version")}},'
                             '"source":{{json (index .Config.Labels "org.opencontainers.image.source")}},'
                             '"revision":{{json (index .Config.Labels "org.opencontainers.image.revision")}}}')
                images[item["image_id"]] = json.loads(command(["docker", "image", "inspect", "--format", label_fmt, item["image_id"]]))
            except WatchError:
                images[item["image_id"]] = {}
                inventory["coverage_gaps"].append(f"{name}: deployed image metadata unavailable.")
        labels = images[item["image_id"]]
        label_version = version(labels.get("version")) if label_matches_image(item["image"], labels.get("source")) else None
        tag_version = version(item["image"].rsplit(":", 1)[-1]) if ":" in item["image"].split("/")[-1] else None
        component = {
            "id": name, "image": image_reference(item["image"]), "state": item["state"],
            "version": label_version or tag_version or "unknown",
            "version_source": "matching image source label (application unverified)" if label_version else "image tag (may not be application version)",
            "exposure": exposure(item["ports"], item["network"], config["exposure"].get(name)),
        }
        source_label = labels.get("source", "") or ""
        if label_matches_image(item["image"], source_label):
            component["upstream"] = source_label
        revision = labels.get("revision", "") or ""
        if re.fullmatch(r"[0-9a-f]{7,64}", revision):
            component["revision"] = revision
        inventory["components"].append(component)
        binary = BINARY_PROBES.get(item["image"].split("/")[-1].split(":")[0])
        if binary and item["state"] == "running":
            try:
                output = command(["docker", "exec", name, *binary])
                match = probe_version(output)
                if match:
                    component.update(version=match, version_source="runtime binary --version")
            except WatchError:
                inventory["coverage_gaps"].append(f"{name}: binary runtime version unavailable.")
        if name in config["python_containers"] and item["state"] == "running":
            try:
                packages = json.loads(command(["docker", "exec", name, "python", "-B", "-c", PROBE_PYTHON, *PYTHON_PACKAGES]))
                if (not isinstance(packages, dict) or any(p not in PYTHON_PACKAGES or not isinstance(v, str)
                                                          or not version(v) for p, v in packages.items())):
                    raise WatchError("Invalid Python metadata probe")
                for package, package_version in packages.items():
                    if version(package_version):
                        inventory["packages"].append({"component": name, "ecosystem": "PyPI", "name": package, "version": package_version, "source": "runtime Python metadata"})
                inventory["package_probes"].append({"component": name, "ecosystem": "PyPI",
                                                    "names": list(PYTHON_PACKAGES),
                                                    "missing": sorted(set(PYTHON_PACKAGES) - set(packages))})
                if name in packages:
                    component.update(version=packages[name], version_source="runtime Python metadata")
            except (WatchError, ValueError, TypeError):
                inventory["coverage_gaps"].append(f"{name}: Python runtime versions could not be read.")
    if any(c["id"] == "mcpo" and c["state"] == "running" for c in inventory["components"]):
        try:
            packages = json.loads(command(["docker", "exec", "mcpo", "python", "-B", "-c", PROBE_NPM]))
            for package, package_version in packages:
                inventory["packages"].append({"component": "mcpo", "ecosystem": "npm", "name": package, "version": package_version, "source": "running npm process"})
            if not packages:
                inventory["coverage_gaps"].append("mcpo: no running npm package versions detected.")
        except WatchError:
            inventory["coverage_gaps"].append("mcpo: npm runtime versions unavailable.")
        requirements = Path("/opt/stacks/webui/mcpo/requirements.txt")
        if requirements.is_file():
            for line in requirements.read_text().splitlines():
                match = re.fullmatch(r"([A-Za-z0-9_.-]+)==([0-9][A-Za-z0-9_.+-]*)", line)
                if match:
                    inventory["packages"].append({"component": "mcpo", "ecosystem": "PyPI", "name": match[1], "version": match[2], "source": "declared tool requirement; runtime environment not verified"})
    inventory["components"].sort(key=lambda c: c["id"])
    return inventory


def remote_collector_source(config):
    """Ship only our fixed, read-only collector; no agent/API/credential code."""
    source = "import json, os, re, subprocess, ipaddress\nfrom pathlib import Path\nfrom datetime import datetime, timezone\nfrom urllib.parse import urlsplit\n"
    for name in ("VERSION",):
        source += f"{name} = re.compile({globals()[name].pattern!r})\n"
    for name in ("PYTHON_PACKAGES", "BINARY_PROBES", "PROBE_PYTHON", "PROBE_NPM"):
        source += f"{name} = {globals()[name]!r}\n"
    source += "class WatchError(Exception): pass\n"
    for function in (now, version, probe_version, command, public_url, image_reference, label_matches_image, exposure, collect_local_inventory):
        source += inspect.getsource(function) + "\n"
    return source + f"print(json.dumps(collect_local_inventory({config!r})))\n"


def collect_inventory(config):
    inventory = collect_local_inventory(config)
    inventory["remote_hosts"] = []
    inventory["collection_errors"] = []
    hosts_file = config.get("remote_hosts_file")
    if not hosts_file:
        return inventory
    try:
        hosts = json.loads(Path(hosts_file).expanduser().read_text())
        if not isinstance(hosts, list):
            raise ValueError()
        aliases = set()
        for host in hosts:
            alias, target = host["alias"], host["target"]
            if (not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", alias) or alias in aliases
                    or alias in ("host", config["host_alias"])
                    or not re.fullmatch(r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9][A-Za-z0-9_.-]*", target)):
                raise ValueError()
            aliases.add(alias)
    except (OSError, ValueError, TypeError, KeyError):
        inventory["collection_errors"].append("Remote host configuration unavailable or invalid; remote coverage missing.")
        inventory["coverage_gaps"] += inventory["collection_errors"]
        return inventory
    for host in hosts:
        alias = host["alias"]
        remote_config = {
            "host_alias": alias, "host_packages": config["host_packages"] + ["docker.io", "openssh-client"],
            "host_package_prefixes": ["openmediavault", "php", "linux-image"],
            "exposure": {}, "python_containers": [],
        }
        args = ["ssh", "-T", "-x", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
                "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes", "-o", "ControlMaster=no",
                "-o", "ControlPath=none", "--", host["target"], "python3 -S -B -"]
        try:
            result = subprocess.run(args, input=remote_collector_source(remote_config), check=True,
                                    capture_output=True, text=True, timeout=120,
                                    env={**os.environ, "LC_ALL": "C"})
            if len(result.stdout) > 500_000:
                raise ValueError()
            remote = json.loads(result.stdout)
            # Rebuild the envelope: never forward SSH targets/stderr or arbitrary
            # top-level remote data into a prompt or a failure notification.
            inventory["remote_hosts"].append({"alias": alias, "host": remote["host"], "collected_at": remote["collected_at"]})
            for component in remote["components"]:
                inventory["components"].append({**component, "id": alias + ":" + component["id"]})
            for package in remote["packages"]:
                inventory["packages"].append({**package, "component": alias + ":" + package["component"]})
            for probe in remote.get("package_probes", []):
                inventory["package_probes"].append({**probe, "component": alias + ":" + probe["component"]})
            inventory["coverage_gaps"] += [alias + ": " + gap for gap in remote["coverage_gaps"]]
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            message = alias + ": SSH inventory failed (connection, authentication, host-key, timeout or collector error)."
            inventory["collection_errors"].append(message)
            inventory["coverage_gaps"].append(message)
    return inventory


def distro_ecosystem(distribution, release):
    """OSV distro ecosystem for a collected host, or None when unmappable.

    Pop!_OS tracks Ubuntu's archive and release numbering (ID_LIKE includes
    ubuntu), so its packages query Ubuntu's ecosystem.
    """
    distribution = str(distribution or "").strip().lower()
    release = str(release or "").strip()
    if distribution in ("ubuntu", "pop") and re.fullmatch(r"\d{2}\.\d{2}", release):
        return f"Ubuntu:{release}"
    if distribution == "debian" and re.fullmatch(r"\d{1,3}", release):
        return f"Debian:{release}"
    return None


# A distro revision marker inside the dpkg version: Ubuntu builds carry
# "-0ubuntu3", "+ubuntu1"; Debian security updates carry "+deb13u7",
# "-1~deb13u1". The marker is one-directional: a match proves a distro
# build, but its absence does NOT prove upstream. Plain-revision Debian
# archive builds (e.g. "3.13.5-1", "2:8.4+96") also miss the marker, are
# classified "upstream", and therefore get no daily receipt - they wait
# for the recency-ledger rotation instead (roughly a week at the current
# fleet size). Upstream/third-party builds (nodesource "26.14.0-
# 1nodesource1", docker "~ubuntu.24.04", Armbian/RPi kernels, tailscale)
# never match, and Ubuntu's OSV data is indexed by SOURCE package name, so
# distro receipts are only trustworthy when both signals hold.
DISTRO_REVISION = {
    "ubuntu": re.compile(r"ubuntu\d"),
    "debian": re.compile(r"deb\d"),
}


def _distro_build(ecosystem, version):
    """True when the version is a genuine build of the distro ecosystem."""
    family = ecosystem.split(":", 1)[0].lower() if ecosystem else ""
    marker = DISTRO_REVISION.get(family)
    return bool(marker) and bool(marker.search(version))


def _receipt_rows(inventory):
    """Receipt rows for every advisory-checkable package-version.

    Runtime container packages use their probe ecosystem. Host OS packages
    query their host's distro ecosystem by SOURCE package name (OSV distro
    data is source-indexed), but only when the dpkg version carries the
    distro's revision marker - a third-party build (nodesource, docker,
    OMV, RPi/Armbian kernels) is not the distro's lineage and must not read
    as a clean check; those rows are marked "upstream" and fall back to the
    orchestrator's recency ledger. A host with an unmappable distro
    contributes "error" rows so its packages fall back to agent research.
    """
    rows = []
    skipped = []
    for package in inventory.get("packages", []):
        if not isinstance(package, dict):
            continue
        rows.append(
            {
                "name": str(package.get("name", "")),
                "version": str(package.get("version", "")),
                "ecosystem": str(package.get("ecosystem", "")),
                "origin": str(package.get("component", "")),
            }
        )
    hosts = [inventory.get("host", {})]
    hosts += [
        remote.get("host", {})
        for remote in inventory.get("remote_hosts", [])
        if isinstance(remote, dict)
    ]
    for host in hosts:
        if not isinstance(host, dict):
            continue
        alias = str(host.get("alias") or "host")
        ecosystem = distro_ecosystem(host.get("distribution"), host.get("release"))
        seen: set[tuple[str, str]] = set()
        for package in host.get("packages", []):
            if not isinstance(package, dict):
                continue
            name = str(package.get("name", "")).split(":")[0]  # Strip :arch only.
            version = str(package.get("version", ""))
            source = str(package.get("source", "")).split(":")[0] or name
            if not name or not version or (name, version) in seen:
                continue
            seen.add((name, version))
            row = {
                "name": name,
                "version": version,
                "source": source,
                "origin": f"host:{alias}",
            }
            if ecosystem is None:
                row["ecosystem"] = "unknown"
                row["error"] = f"distro ecosystem unknown for host {alias}"
                skipped.append(row)
            elif not _distro_build(ecosystem, version):
                row["ecosystem"] = ecosystem
                row["status"] = "upstream"
                row["note"] = (
                    f"upstream/third-party build {version!r} is not a {ecosystem} "
                    "archive package; distro receipt not trustworthy"
                )
                skipped.append(row)
            else:
                row["ecosystem"] = ecosystem
                rows.append(row)
    return rows, skipped


def release_key(ecosystem, name):
    """Join key for one package in one release, spelled as OSV spells PyPI."""
    if ecosystem == "PyPI":
        name = re.sub(r"[-_.]+", "-", name).lower()
    return f"{ecosystem}|{name}"


def _releases(advisory):
    """Fix and priority per package release the collector can ask about.

    "fixed" is empty when the record lists the release without a fix. Ubuntu
    Pro releases are left out: their fixes are not installable without it.
    """
    overall = str((advisory.get("database_specific") or {}).get("severity") or "")
    ubuntu = next(
        (str(item.get("score") or "") for item in advisory.get("severity") or []
         if isinstance(item, dict) and item.get("type") == "Ubuntu"),
        "",
    )
    releases = {}
    for affected in advisory.get("affected", []):
        if not isinstance(affected, dict) or not isinstance(affected.get("package"), dict):
            continue
        ecosystem = str(affected["package"].get("ecosystem") or "")
        match = re.match(r"(Debian:\d+|Ubuntu:\d\d\.\d\d|PyPI$|npm$)", ecosystem)
        if not match:
            continue
        fixed = [
            event["fixed"]
            # A GIT range names commits, not versions.
            for event_range in affected.get("ranges", [])
            if isinstance(event_range, dict) and event_range.get("type") != "GIT"
            for event in event_range.get("events", [])
            if isinstance(event, dict) and isinstance(event.get("fixed"), str)
        ]
        urgency = str((affected.get("ecosystem_specific") or {}).get("urgency") or "")
        key = release_key(match[1], str(affected["package"].get("name") or ""))
        # A package is listed once per release branch: keep every branch's fix.
        fixes = list(dict.fromkeys(
            releases.get(key, {}).get("fixes", []) + [value[:120] for value in fixed]
        ))[:12]
        releases[key] = {
            "fixed": fixes[-1] if fixes else "",
            "fixes": fixes,
            "priority": (urgency or ubuntu or overall).lower()[:20],
        }
    return releases


def _kernel_ranges(advisory):
    """Affected upstream kernel versions as [introduced, fixed] pairs.

    Empty when the record uses anything this cannot read, so nothing is
    concluded from part of a record.
    """
    ranges = []
    for affected in advisory.get("affected", []):
        package = affected.get("package") if isinstance(affected, dict) else None
        if not isinstance(package, dict) or package.get("ecosystem") != "Linux":
            continue
        if package.get("name") != "Kernel":
            continue
        for event_range in affected.get("ranges", []):
            if not isinstance(event_range, dict) or event_range.get("type") == "GIT":
                continue
            introduced, fixed = None, ""
            for event in event_range.get("events", []):
                if not isinstance(event, dict) or set(event) - {"introduced", "fixed"}:
                    return []
                if "introduced" in event:
                    if introduced is not None:
                        ranges.append([introduced, fixed])
                    introduced, fixed = str(event["introduced"])[:40], ""
                else:
                    fixed = str(event["fixed"])[:40]
            if introduced is not None:
                ranges.append([introduced, fixed])
    return ranges[:60]


def closure_records(identifiers):
    """Where each identifier is fixed, for items that are already open.

    A lookup that no longer lists a flaw proves little, so closing asks the
    record itself. An identifier whose record cannot be read is left out.
    """
    wanted = sorted(set(identifiers))[:RECEIPT_DETAIL_CAP]
    deadline = time.monotonic() + CLOSURE_BUDGET_SECONDS

    def fetch(identifier):
        if time.monotonic() > deadline:
            return identifier, None
        try:
            advisory = request_json(
                OSV_VULN + identifier, retry=True, timeout=DETAIL_TIMEOUT_SECONDS
            )
            if not isinstance(advisory, dict):
                return identifier, None
        except (WatchError, ValueError, TypeError):
            return identifier, None
        return identifier, {
            "url": "https://osv.dev/vulnerability/" + identifier,
            "releases": _releases(advisory),
            "kernel": _kernel_ranges(advisory),
        }

    with ThreadPoolExecutor(RECEIPT_DETAIL_WORKERS) as pool:
        return {key: record for key, record in pool.map(fetch, wanted) if record}


def _advisory_detail(identifier, deadline=None):
    """One OSV advisory distilled to bounded receipt fields.

    A fetch failure returns fetched=False with the canonical URL only: the
    advisory id itself is already validated evidence, and the agent can
    still cite the URL after confirming details with its own searches.
    """
    entry = {"url": "https://osv.dev/vulnerability/" + identifier, "fetched": False}
    if deadline is not None and time.monotonic() > deadline:
        return entry
    try:
        advisory = request_json(
            OSV_VULN + identifier, retry=True, timeout=DETAIL_TIMEOUT_SECONDS
        )
        if not isinstance(advisory, dict):
            raise WatchError("OSV advisory is not an object")
    except (WatchError, ValueError, TypeError):
        return entry
    summary = str(advisory.get("summary") or advisory.get("details") or "")
    if summary:
        entry["summary"] = summary[:400]
    aliases = [
        str(alias) for alias in advisory.get("aliases", []) if isinstance(alias, str)
    ]
    if aliases:
        entry["aliases"] = aliases[:8]
    affected_versions = "not stated"
    fixed_version = "not stated"
    for affected in advisory.get("affected", []):
        if not isinstance(affected, dict):
            continue
        for event_range in affected.get("ranges", []):
            if not isinstance(event_range, dict):
                continue
            introduced = None
            fixed = []
            for event in event_range.get("events", []):
                if not isinstance(event, dict):
                    continue
                if isinstance(event.get("introduced"), str):
                    introduced = event["introduced"]
                if isinstance(event.get("fixed"), str):
                    fixed.append(event["fixed"])
            if introduced is None and not fixed:
                continue
            parts = []
            if introduced is not None:
                parts.append(">= " + introduced)
            if fixed:
                parts.append("< " + fixed[-1])
                fixed_version = fixed[-1][:120]
            affected_versions = ", ".join(parts)[:200]
            break
        if affected_versions != "not stated":
            break
    entry["affected_versions"] = affected_versions
    entry["fixed_version"] = fixed_version
    entry["releases"] = _releases(advisory)
    entry["fetched"] = True
    return entry


def advisory_checks(inventory):
    result = {
        "checked_at": now(),
        "osv_matches": [],
        "osv_queries": [],
        "kev_candidates": [],
        "errors": [],
        "receipts": {"queries": [], "advisory_details": {}},
    }
    rows, skipped = _receipt_rows(inventory)
    for row in skipped:
        if row.get("error"):
            result["errors"].append(
                f"{row['origin']}: {row['error']}; host packages fall back to agent research"
            )
    try:
        # Host rows query by dpkg source package name (Ubuntu/Debian OSV data
        # is source-indexed); the receipt keeps the binary name for joins.
        queries = [
            {
                "package": {"name": (row.get("source") or row["name"]), "ecosystem": row["ecosystem"]},
                # Raspberry Pi rebuilds: with "+rpt2" before "+deb13u6" the
                # lookup sorts past Debian's later fixes and hides them.
                "version": re.sub(r"\+rp[ti]\d+(?:\.\d+)*", "", row["version"]),
            }
            for row in rows
        ]
        response = request_json(OSV, {"queries": queries}, retry=True) if queries else {"results": []}
        if not isinstance(response, dict) or not isinstance(response.get("results", []), list) or len(response["results"]) != len(rows):
            raise WatchError("OSV returned incomplete results")
        successful_queries = []
        for row, matches in zip(rows, response["results"]):
            receipt = {
                "name": row["name"][:120],
                "version": row["version"][:80],
                "ecosystem": row["ecosystem"][:40],
                "origin": row["origin"][:120],
                "queried": (row.get("source") or row["name"])[:120],
                "status": "ok",
                "advisories": [],
            }
            if not isinstance(matches, dict) or not isinstance(matches.get("vulns", []), list):
                receipt["status"] = "error"
                receipt["error"] = "OSV returned malformed results"
                result["errors"].append(
                    f"{row['origin']}: OSV returned malformed results for {row['name']}"
                )
                result["receipts"]["queries"].append(receipt)
                continue
            if matches.get("next_page_token"):
                # A missing advisory must never read as a cleared one.
                receipt["status"] = "error"
                receipt["error"] = "OSV returned a partial advisory list"
                result["errors"].append(
                    f"{row['origin']}: OSV returned a partial advisory list for {row['name']}"
                )
                result["receipts"]["queries"].append(receipt)
                continue
            identifiers = []
            for match in matches.get("vulns", []):
                if not isinstance(match, dict) or not isinstance(match.get("id"), str):
                    receipt["status"] = "error"
                    receipt["error"] = "OSV returned an invalid advisory id"
                    result["errors"].append(
                        f"{row['origin']}: OSV returned an invalid advisory id for {row['name']}"
                    )
                    break
                identifier = match["id"]
                if not re.fullmatch(r"[A-Za-z0-9_.-]{1,150}", identifier):
                    receipt["status"] = "error"
                    receipt["error"] = "OSV returned an invalid advisory id"
                    result["errors"].append(
                        f"{row['origin']}: OSV returned an invalid advisory id for {row['name']}"
                    )
                    break
                identifiers.append(identifier)
                result["osv_matches"].append(
                    {
                        "component": row["origin"],
                        "ecosystem": row["ecosystem"],
                        "name": row["name"],
                        "version": row["version"],
                        "advisory": identifier,
                        "url": "https://osv.dev/vulnerability/" + identifier,
                    }
                )
            if receipt["status"] == "error":
                result["receipts"]["queries"].append(receipt)
                continue
            receipt["advisories"] = identifiers
            result["receipts"]["queries"].append(receipt)
            successful_queries.append(
                {
                    "component": row["origin"],
                    "ecosystem": row["ecosystem"],
                    "name": row["name"],
                    "version": row["version"],
                    "advisories": identifiers,
                }
            )
        # Publish receipts only after the entire response was validated.
        result["osv_queries"] = successful_queries
    except (WatchError, KeyError, TypeError) as error:
        message = str(error) if isinstance(error, WatchError) else "OSV returned malformed results"
        result["errors"].append(message)
        for row in rows:
            result["receipts"]["queries"].append(
                {
                    "name": row["name"][:120],
                    "version": row["version"][:80],
                    "ecosystem": row["ecosystem"][:40],
                    "origin": row["origin"][:120],
                    "queried": (row.get("source") or row["name"])[:120],
                    "status": "error",
                    "advisories": [],
                    "error": message,
                }
            )
    for row in skipped:
        if row.get("status") == "upstream":
            # Routine skip by design, not an error: the orchestrator maps
            # these to its recency ledger instead of agent research.
            result["receipts"]["queries"].append(
                {
                    "name": row["name"][:120],
                    "version": row["version"][:80],
                    "ecosystem": row["ecosystem"][:40],
                    "origin": row["origin"][:120],
                    "status": "upstream",
                    "advisories": [],
                    "note": row.get("note", "upstream build; distro receipt not applicable"),
                }
            )
            continue
        result["receipts"]["queries"].append(
            {
                "name": row["name"][:120],
                "version": row["version"][:80],
                "ecosystem": row["ecosystem"][:40],
                "origin": row["origin"][:120],
                "status": "error",
                "advisories": [],
                "error": row.get("error", "distro receipt unavailable"),
            }
        )
    # Component-fair detail fetches: interleave each origin's advisory list so
    # one component with many advisories cannot starve the others under
    # RECEIPT_DETAIL_CAP. Deduplicate by first occurrence.
    per_origin = {}
    for receipt in result["receipts"]["queries"]:
        for identifier in receipt["advisories"]:
            per_origin.setdefault(receipt["origin"], []).append(identifier)
    identifiers = []
    for position in range(max((len(ids) for ids in per_origin.values()), default=0)):
        for origin in per_origin:
            if position < len(per_origin[origin]):
                identifier = per_origin[origin][position]
                if identifier not in identifiers:
                    identifiers.append(identifier)
    wanted = identifiers[:RECEIPT_DETAIL_CAP]
    deadline = time.monotonic() + DETAIL_BUDGET_SECONDS
    with ThreadPoolExecutor(RECEIPT_DETAIL_WORKERS) as pool:
        details = pool.map(lambda identifier: _advisory_detail(identifier, deadline), wanted)
        for identifier, detail in zip(wanted, details):
            result["receipts"]["advisory_details"][identifier] = detail
    for identifier in identifiers[RECEIPT_DETAIL_CAP:]:
        result["receipts"]["advisory_details"][identifier] = {
            "url": "https://osv.dev/vulnerability/" + identifier,
            "fetched": False,
        }
    try:
        feed = request_json(KEV, retry=True)
        cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).date().isoformat()
        products = [re.sub(r"[^a-z0-9]", "", c["image"].split("/")[-1].split(":")[0].lower()) for c in inventory["components"]]
        products += [p["name"].lower() for p in inventory["host"]["packages"]]
        products += [p["name"].lower() for remote in inventory.get("remote_hosts", []) for p in remote["host"]["packages"]]
        for entry in feed["vulnerabilities"]:
            product = re.sub(r"[^a-z0-9]", "", entry["product"].lower())
            if entry["dateAdded"] >= cutoff or (len(product) >= 4 and any(product in p or p in product for p in products if len(p) >= 4)):
                result["kev_candidates"].append({key: entry[key] for key in ("cveID", "vendorProject", "product", "dateAdded", "knownRansomwareCampaignUse")})
        result["kev_ids"] = [str(entry["cveID"])[:40] for entry in feed["vulnerabilities"]]
        result["kev_source"] = KEV
        result["kev_catalog_version"] = feed["catalogVersion"]
    except (WatchError, KeyError, TypeError) as error:
        result["kev_unavailable"] = True
        result["errors"].append(str(error) if isinstance(error, WatchError) else "CISA returned malformed results")
    return result


def collect_dependabot():
    """Fetch and list origin's Dependabot update branches.

    The scoped refspec fetches and prunes only refs/remotes/origin/dependabot,
    leaving the working tree and unrelated remote refs untouched. A fetch
    failure returns an explicit gap instead of a list: the remote state is
    unknown, which must never read as an all-clear or produce a false
    new-branch storm on the next successful fetch.
    """
    repo = ROOT.parent
    try:
        command(["git", "-C", str(repo), "fetch", "--quiet", "--prune", "--no-tags",
                 "origin", DEPENDABOT_REFSPEC], timeout=90)
        listing = command(["git", "-C", str(repo), "for-each-ref",
                           "refs/remotes/origin/dependabot",
                           "--format=%(refname:short)%09%(committerdate:short)%09%(objectname:short)"])
    except WatchError:
        return [], "Dependabot branches could not be fetched; pending update PRs are unknown this run."
    entries = []
    for row in listing.splitlines():
        if not row.strip():
            continue
        fields = [field.strip() for field in row.split("\t", 2)]
        if len(fields) != 3:
            # Never let one malformed line fail the whole watch.
            continue
        ref, opened, tip = fields
        entries.append({"branch": ref.removeprefix("origin/"), "opened": opened, "tip": tip})
    return entries, None


def notify(config, body, urgent=False):
    if len(body.encode()) > 3500:
        raise WatchError("Notification exceeds byte budget; refusing to truncate")
    key = read_key(config["ntfy_token_file"])
    request = Request(config["ntfy_url"], data=body.encode(), headers={
        "Authorization": "Bearer " + key, "Title": "Security watch: main",
        "Priority": "high" if urgent else "default", "Tags": "shield",
        "Content-Type": "text/plain; charset=utf-8",
    })
    try:
        with build_opener(NoRedirect()).open(request, timeout=15) as response:
            response.read(4096)
    except (HTTPError, URLError, TimeoutError, OSError):
        raise WatchError("ntfy delivery failed") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "security-watch-collect.json")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        config = json.loads(args.config.read_text())
        print(json.dumps(collect_inventory(config), indent=2))
        return 0
    except (WatchError, OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        message = str(error) if isinstance(error, WatchError) else f"Local operation/configuration error ({type(error).__name__})"
        print("Security watch collection failed: " + message, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
