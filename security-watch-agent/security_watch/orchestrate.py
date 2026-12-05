"""Daily collection -> local research runner -> validation -> state/alerts."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from .identity import ADVISORY_TOKEN, advisory_ids, finding_key
from .inventory import InventoryError, load_inventory
from .models import Inventory, InventoryComponent, SecurityReport
from .runner_validate import (
    InputError,
    _degraded,
    _load_events,
    _load_report,
    _reconstruct,
    derive_evidence_ids,
    missing_mandates,
)
from .validation import ReportValidationError, validate_report

PROJECT_ROOT = Path(__file__).resolve().parent.parent
COLLECTION_SCRIPT = PROJECT_ROOT.parent / "scripts" / "security-watch-collect.py"
RUNNER_DIR = PROJECT_ROOT / "runner"
DEFAULT_CONFIG = Path(__file__).with_name("orchestrate.json")
MAX_COMPONENTS = 50
COVERAGE_ISSUE_LIMIT = 200
NTFY_BYTE_LIMIT = 3500
REPORT_STAMP = re.compile(r"\d{8}T\d{12}Z\.(?:json|md)\Z")
RUN_STAMP = re.compile(r"\d{8}T\d{12}Z\Z")
MAX_REPAIR_ROUNDS = 5


class OrchestrateError(RuntimeError):
    """A configuration, runner, validation, or notification failure."""


@dataclass(frozen=True)
class Collected:
    inventory: dict
    checks: dict
    dependabot: list[dict]
    dependabot_gap: str | None


@dataclass(frozen=True)
class Mapped:
    inventory: Inventory
    limitations: list[str]
    issues: list[str]
    package_ids: dict[str, str]


@dataclass(frozen=True)
class Validated:
    report: SecurityReport
    searches_attempted: int
    searches_successful: int
    evidence_entries: int
    derived_evidence_ids: int
    unattributed_searches: int
    degraded: list[str]
    searched_component_ids: list[str]


@dataclass(frozen=True)
class Scope:
    inventory: Inventory
    standing_ids: list[str]
    advisory_ids: list[str]
    changed_ids: list[str]
    baseline: bool
    anchored: bool


def load_config(path: str | Path) -> dict:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as error:
        raise OrchestrateError(f"Cannot read config: {error.strerror or error}") from None
    except UnicodeDecodeError:
        raise OrchestrateError("Config is not valid UTF-8") from None
    except ValueError as error:
        raise OrchestrateError(f"Config is not valid JSON: {error}") from None
    if not isinstance(raw, dict):
        raise OrchestrateError("Config must be a JSON object")
    return raw


def load_collector(path: str | Path | None = None):
    source = Path(path or COLLECTION_SCRIPT)
    spec = importlib.util.spec_from_file_location("security_watch_collector", source)
    if spec is None or spec.loader is None:
        raise OrchestrateError("Cannot load the collection script")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as error:  # noqa: BLE001 - import boundary
        raise OrchestrateError(f"Collection script load failed ({type(error).__name__})") from None
    return module


def _positive_int(config: dict, key: str) -> int:
    value = config[key]
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise OrchestrateError(f"{key} must be a positive integer")
    return value


def collect(collector, config: dict) -> Collected:
    adapter = {
        "host_alias": config["host_alias"],
        "exposure": config["exposure"],
        "host_packages": config["host_packages"],
        "host_package_prefixes": config.get("host_package_prefixes", []),
        "python_containers": config["python_containers"],
    }
    if config.get("remote_hosts_file"):
        adapter["remote_hosts_file"] = config["remote_hosts_file"]
    inventory = collector.collect_inventory(adapter)
    if not isinstance(inventory, dict):
        raise OrchestrateError("Collection returned an invalid inventory")
    checks = collector.advisory_checks(inventory)
    if not isinstance(checks, dict):
        raise OrchestrateError("Advisory checks returned an invalid result")
    checks["errors"] = list(checks.get("errors", [])) + list(
        inventory.get("collection_errors", [])
    )
    candidates = checks.get("kev_candidates")
    relevant = getattr(collector, "relevant_kev_candidates", None)
    if isinstance(candidates, list) and relevant is not None:
        checks["kev_candidates_total"] = len(candidates)
        checks["kev_candidates"], checks["kev_candidates_omitted"] = relevant(
            candidates, inventory
        )
    dependabot, gap = collector.collect_dependabot()
    if not isinstance(dependabot, list):
        raise OrchestrateError("Dependabot collection returned an invalid result")
    return Collected(inventory, checks, dependabot, gap)


def _clean(value: object, limit: int) -> str:
    if value is None:
        return ""
    return " ".join(str(value).replace("\x00", " ").split())[:limit]


def _version(value: object) -> str | None:
    text = " ".join(str(value or "").replace("\x00", " ").split())
    if not text or text.lower() == "unknown" or len(text) > 80:
        return None
    return text


def _slug(value: str) -> str:
    text = re.sub(r"[^a-z0-9._-]+", "-", value.lower()).strip("-._")
    if not text:
        text = "component"
    if not text[0].isalpha():
        text = "x-" + text
    text = text[:64].rstrip("-._")
    if len(text) < 2:
        text = (text or "x") + "-x"
    return text


def _unique(values: list[str]) -> list[str]:
    seen, result = set(), []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def _remote_aliases(inventory: dict) -> set[str]:
    aliases = set()
    for remote in inventory.get("remote_hosts", []):
        if isinstance(remote, dict) and isinstance(remote.get("alias"), str):
            aliases.add(remote["alias"])
    return aliases


GENERIC_IMAGE_NAMES = {
    "app",
    "api",
    "container",
    "image",
    "latest",
    "local",
    "main",
    "proxy",
    "server",
    "service",
    "web",
    "webapp",
    "web-app",
}


def _public_text(value: object, aliases: set[str], limit: int = 500) -> str:
    text = _clean(value, limit)
    for alias in aliases:
        prefix = alias + ": "
        if text.startswith(prefix):
            return text[len(prefix):]
    return re.sub(
        r"^[a-z][a-z0-9-]{0,30}: SSH inventory failed",
        "SSH inventory failed",
        text,
    )


def _host_rank(name: str, config: dict) -> int:
    wanted = config.get("host_packages", [])
    if name in wanted:
        return wanted.index(name)
    prefixes = config.get("host_package_prefixes", [])
    for index, prefix in enumerate(prefixes):
        if name.startswith(prefix):
            return len(wanted) + index
    return len(wanted) + len(prefixes)


def map_inventory(collected: Collected, config: dict) -> Mapped:
    source = collected.inventory
    cap = min(_positive_int(config, "max_components"), MAX_COMPONENTS)
    aliases = _remote_aliases(source)
    candidates: list[tuple[str, str, str, str, str | None, str]] = []
    skipped_unknown = 0

    for component in source.get("components", []):
        if not isinstance(component, dict) or component.get("state") != "running":
            continue
        version = _version(component.get("version"))
        if version is None:
            skipped_unknown += 1
            continue
        raw_id = _clean(component.get("id"), 120)
        application = raw_id.split(":")[-1] or raw_id
        image = _clean(component.get("image"), 240)
        leaf = image.split("/")[-1].split("@", 1)[0].split(":", 1)[0]
        if not leaf or leaf.lower() in GENERIC_IMAGE_NAMES or leaf in {"private-image", "local-image"}:
            leaf = application
        notes = _clean(component.get("exposure"), 300) or None
        candidates.append(
            (
                _slug(application),
                _clean(leaf, 120) or application,
                version,
                "container",
                notes,
                raw_id,
            )
        )

    # PORT NOTE: the 50-component cap cannot hold every collected container,
    # package, and OS package. Packages, the only inputs to the deterministic
    # OSV checks, are mapped before OS packages so advisory-covered versions
    # reach the model; overflow stays visible below.
    #
    # PORT NOTE: a full 50-component live run produced 456 evidence entries
    # across 64 searches against the contract's 40-ID report cap; the runner
    # could not reconcile them and validation rejected the report. The cap is
    # the only in-scope lever. The news-triage redesign resolved this before
    # the cron switch: daily scope is triage-driven, not the full inventory.
    for package in source.get("packages", []):
        if not isinstance(package, dict):
            continue
        version = _version(package.get("version"))
        name = _clean(package.get("name"), 120)
        ecosystem = package.get("ecosystem")
        if version is None or not name:
            continue
        if ecosystem not in ("PyPI", "npm", "OS", "other"):
            ecosystem = "other"
        owner = _clean(package.get("component"), 120).split(":")[-1]
        notes = (
            f"runtime package inside the {owner} container"
            if owner
            else "runtime package"
        )
        candidates.append(
            (
                _slug(name),
                name,
                version,
                ecosystem,
                _clean(notes, 300),
                _clean(package.get("component"), 120),
            )
        )

    # PORT NOTE: kernel packages are collapsed to one running-kernel component
    # and OS packages follow the curated config order, so the cap drops
    # duplicate kernel images before the configured security set.
    kernel = _version(source.get("host", {}).get("kernel"))
    if kernel:
        candidates.append(
            (
                "linux-kernel",
                "Linux kernel",
                kernel,
                "OS",
                "running host kernel",
                "host:linux-kernel",
            )
        )
    hosts = [source.get("host", {})]
    hosts += [
        item.get("host", {})
        for item in source.get("remote_hosts", [])
        if isinstance(item, dict)
    ]
    host_candidates = []
    for host in hosts:
        if not isinstance(host, dict):
            continue
        for package in host.get("packages", []):
            if not isinstance(package, dict):
                continue
            version = _version(package.get("version"))
            name = _clean(package.get("name"), 120).split(":")[0]
            if version is None or not name:
                continue
            host_candidates.append(
                (
                    _host_rank(name, config),
                    name,
                    len(host_candidates),
                    _slug("os-" + name),
                    version,
                    name,
                )
            )
    for _, name, _, component_id, version, package_id in sorted(
        host_candidates, key=lambda item: (item[0], item[1], item[2])
    ):
        candidates.append(
            (component_id, name, version, "OS", "host OS package", package_id)
        )

    components: list[InventoryComponent] = []
    # Collected package name -> mapped component id: advisory matches
    # (OSV/KEV entries) carry the collected name, not the mapped id.
    package_ids: dict[str, str] = {}
    seen: set[str] = set()
    duplicates = 0
    overflow = 0
    for component_id, name, version, ecosystem, notes, package_id in candidates:
        if package_id:
            package_ids.setdefault(package_id, component_id)
        if component_id in seen:
            duplicates += 1
            continue
        if len(components) >= cap:
            overflow += 1
            continue
        seen.add(component_id)
        components.append(
            InventoryComponent(
                id=component_id,
                name=name[:120] or component_id,
                version=version,
                ecosystem=ecosystem,
                notes=notes,
            )
        )
    if not components:
        raise OrchestrateError("No inventory components could be mapped")

    limitations = []
    limitations += [
        _public_text(item, aliases) for item in source.get("collection_errors", [])
    ]
    limitations += [
        _public_text(item, aliases) for item in source.get("coverage_gaps", [])
    ]
    if overflow:
        limitations.append(
            f"Inventory capped at {cap} components; {overflow} mapped candidates omitted."
        )
    if skipped_unknown:
        limitations.append(
            f"Skipped {skipped_unknown} running containers without a verified version."
        )
    if duplicates:
        limitations.append(
            f"Collapsed {duplicates} duplicate component ids (the same application or package was observed more than once)."
        )
    issues = []
    if overflow:
        issues.append(f"inventory: capped at {cap}; {overflow} candidates omitted")
    try:
        inventory = Inventory(schema_version=1, environment="homelab", components=components)
    except ValidationError as error:
        raise OrchestrateError(f"Mapped inventory is invalid: {error}") from None
    return Mapped(inventory, _unique(limitations), issues, package_ids)


def _bun() -> str:
    candidates = (shutil.which("bun"), os.path.expanduser("~/.bun/bin/bun"), "/usr/local/bin/bun")
    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    raise OrchestrateError("bun not found; install it from https://bun.sh")


def _tail(path: Path) -> str:
    """Last non-empty line of a log file, bounded for error messages."""

    try:
        last = ""
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip():
                last = line
        return _clean(last, 300)
    except OSError:
        return ""


class RunnerSession:
    """One runner process driven by its turn protocol.

    Each runner stdout line is a turn summary; each stdin line is a JSON
    ``{"text": ...}`` repair message re-prompted to the same in-process agent
    session. The orchestrator validates between turns and owns repair
    policy; this class only moves bytes and enforces the process lifetime.
    """

    def __init__(self, process, run_dir: Path, deadline: int, log) -> None:
        self._process = process
        self._run_dir = run_dir
        self._deadline = deadline
        self._log = log
        self._started = time.time()
        self._closed = False
        self.summary: dict = {}

    def _read_turn(self) -> dict:
        line = self._process.stdout.readline()
        if not line:
            self._wait()
            raise OrchestrateError(f"Runner exited before a turn completed: {_tail(self._run_dir / 'runner.log')}".rstrip(": "))
        try:
            summary = json.loads(line)
        except ValueError:
            raise OrchestrateError("Runner turn line is not valid JSON") from None
        if not isinstance(summary, dict) or summary.get("ok") is not True:
            detail = summary.get("error") if isinstance(summary, dict) else "invalid turn line"
            raise OrchestrateError(f"Runner turn failed: {_clean(str(detail), 300)}")
        self.summary = summary
        return summary

    def repair(self, message: str) -> dict:
        try:
            self._process.stdin.write(json.dumps({"text": message}) + "\n")
            self._process.stdin.flush()
        except OSError:
            # A dead child is reported by the informative EOF path in
            # _read_turn, not as a bare BrokenPipeError.
            pass
        return self._read_turn()

    def _wait(self) -> int:
        try:
            return self._process.wait(
                timeout=max(1.0, self._deadline + 120 - (time.time() - self._started))
            )
        except subprocess.TimeoutExpired:
            self._process.kill()
            raise OrchestrateError("Runner overran its deadline") from None

    def close(self) -> None:
        """End the session cleanly; idempotent. Raises on a failed process."""

        if self._closed:
            return
        self._closed = True
        try:
            self._process.stdin.close()
        except (OSError, ValueError):
            pass
        code = self._wait()
        self._log.close()
        if code != 0:
            raise OrchestrateError(f"Runner exited {code}: {_tail(self._run_dir / 'runner.log')}".rstrip(": "))


def run_runner(
    config: dict,
    inventory_path: Path,
    run_dir: Path,
    *,
    standing_path: Path | None = None,
    triage_path: Path | None = None,
) -> RunnerSession:
    deadline = _positive_int(config, "deadline_seconds")
    run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    events_log = Path(inventory_path).parent / "events.jsonl"
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in {"EXA_API_KEY", "OPENCODE_ENABLE_EXA"}
    }
    # The embedded host must not inherit the user's opencode instance: its
    # XDG homes point at runner-private directories (global config and all
    # data/state/cache paths), and the runner additionally creates the host
    # with project-config discovery disabled, loading only
    # runner/opencode.json. The host repo's /opt/stacks/opencode.json - its
    # MCP servers, plugins, and providers - never loads into the runner.
    xdg = RUNNER_DIR / ".state" / "xdg"
    for name in ("config", "data", "state", "cache"):
        (xdg / name).mkdir(mode=0o700, parents=True, exist_ok=True)
    environment["XDG_CONFIG_HOME"] = str(xdg / "config")
    environment["XDG_DATA_HOME"] = str(xdg / "data")
    environment["XDG_STATE_HOME"] = str(xdg / "state")
    environment["XDG_CACHE_HOME"] = str(xdg / "cache")
    command = [
        _bun(),
        "run",
        "run.ts",
        "--inventory",
        str(inventory_path),
        "--run-dir",
        str(run_dir),
        "--events-log",
        str(events_log),
        "--deadline",
        str(deadline),
    ]
    if standing_path is not None:
        command += ["--standing", str(standing_path)]
    if triage_path is not None:
        command += ["--triage", str(triage_path)]
    log = (run_dir / "runner.log").open("w", encoding="utf-8")
    try:
        process = subprocess.Popen(
            command,
            cwd=RUNNER_DIR,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            text=True,
        )
    except OSError as error:
        log.close()
        raise OrchestrateError(f"Runner failed to start ({type(error).__name__})") from None
    session = RunnerSession(process, run_dir, deadline, log)
    try:
        session.summary = session._read_turn()
    except OrchestrateError:
        try:
            session.close()
        except OrchestrateError:
            pass
        raise
    return session


def validate_run(
    report_path: Path,
    inventory_path: Path,
    events_path: Path,
    mandated_queries: list[str] | None = None,
) -> Validated:
    try:
        inventory = load_inventory(inventory_path)
        report = _load_report(Path(report_path))
        events = _load_events(Path(events_path))
        reconstruction = _reconstruct(events, inventory)
        derived = derive_evidence_ids(report, reconstruction.ledger)
        missing = missing_mandates(
            list(mandated_queries or []), reconstruction.successful_queries
        )
        if missing:
            raise OrchestrateError(
                "Report validation failed: missing mandated news searches: "
                + ", ".join(missing)
            )
        validate_report(report, inventory, reconstruction.ledger)
    except (InventoryError, InputError, KeyError, TypeError, ReportValidationError) as error:
        raise OrchestrateError(f"Report validation failed: {error}") from None
    return Validated(
        report=report,
        searches_attempted=reconstruction.attempted,
        searches_successful=reconstruction.successful,
        evidence_entries=len(reconstruction.ledger.evidence),
        derived_evidence_ids=derived,
        unattributed_searches=reconstruction.unattributed,
        degraded=_degraded(True, reconstruction),
        searched_component_ids=reconstruction.ledger.successful_component_ids,
    )


def _read_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise OrchestrateError(f"Invalid state file {path.name}: {error}") from None


def _news_queries(config: dict) -> list[str]:
    value = config.get("news_queries")
    if not isinstance(value, list) or not value:
        raise OrchestrateError("news_queries must be a non-empty list")
    queries: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item) > 200:
            raise OrchestrateError("news_queries entries must be short non-empty strings")
        queries.append(item.strip())
    return queries


def _load_standing(path: Path) -> dict[str, dict]:
    data = _read_json(path, {})
    if not isinstance(data, dict):
        raise OrchestrateError("standing.json is invalid")
    for key, item in data.items():
        if not isinstance(key, str) or not isinstance(item, dict):
            raise OrchestrateError("standing.json is invalid")
        for field in (
            "component_id",
            "title",
            "severity",
            "status",
            "advisory",
            "installed_version",
            "first_seen",
            "last_checked",
            "fingerprint",
        ):
            if not isinstance(item.get(field), str) or not item[field]:
                raise OrchestrateError("standing.json is invalid")
        sources = item.get("sources")
        if not isinstance(sources, list) or not sources or not all(
            isinstance(source, str) and source for source in sources
        ):
            raise OrchestrateError("standing.json is invalid")
    # Keys are derived, not trusted: _canonicalize_standing re-keys the items
    # from their content, which also migrates old title keys.
    return data


def _canonicalize_standing(
    stored: dict[str, dict],
) -> tuple[dict[str, dict], dict[str, str], dict[str, str]]:
    """Re-key items by canonical identity; return items, key map, survivors.

    Keys are derived from item content, so old title-keyed files migrate on
    load. Two keys that collapse into one keep the earliest first_seen and the
    latest last_checked; the most recently checked snapshot wins the content,
    and its old key is recorded as the survivor so delivery fingerprints can
    follow it unambiguously.
    """

    canonical: dict[str, dict] = {}
    key_map: dict[str, str] = {}
    survivors: dict[str, str] = {}
    for key, item in stored.items():
        new_key = _snapshot_key(item)
        key_map[key] = new_key
        previous = canonical.get(new_key)
        if previous is None:
            canonical[new_key] = item
            survivors[new_key] = key
            continue
        latest = (
            previous if previous["last_checked"] >= item["last_checked"] else item
        )
        merged = dict(latest)
        merged["first_seen"] = min(previous["first_seen"], item["first_seen"])
        merged["last_checked"] = max(previous["last_checked"], item["last_checked"])
        canonical[new_key] = merged
        survivors[new_key] = survivors[new_key] if latest is previous else key
    return canonical, key_map, survivors


def _load_snapshot(path: Path) -> Inventory | None:
    if not path.exists():
        return None
    try:
        return load_inventory(path)
    except InventoryError as error:
        raise OrchestrateError(f"Inventory snapshot is invalid: {error}") from None


def _words_key(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _advisory_component_ids(collected: Collected, mapped: Mapped) -> set[str]:
    inventory_ids = set(mapped.inventory.component_ids())
    by_package = {
        (component.name, component.version, component.ecosystem): component.id
        for component in mapped.inventory.components
    }
    found: set[str] = set()
    for match in collected.checks.get("osv_matches", []):
        if not isinstance(match, dict):
            continue
        package = (
            _clean(match.get("name"), 120),
            _clean(match.get("version"), 80),
            _clean(match.get("ecosystem"), 40),
        )
        raw = _clean(match.get("component"), 120)
        candidate = (
            by_package.get(package)
            or mapped.package_ids.get(raw)
            or _slug(raw.split(":")[-1])
        )
        if candidate in inventory_ids:
            found.add(candidate)
    for candidate in collected.checks.get("kev_candidates", []):
        if not isinstance(candidate, dict):
            continue
        product = _words_key(candidate.get("product"))
        if len(product) < 4:
            continue
        for component in mapped.inventory.components:
            aliases = {_words_key(component.id), _words_key(component.name)} - {""}
            if any(
                len(alias) >= 4 and (product in alias or alias in product)
                for alias in aliases
            ):
                found.add(component.id)
    return found


def _changed_ids(mapped: Mapped, snapshot: Inventory | None) -> tuple[list[str], bool]:
    # PORT NOTE: an absent baseline is treated as "no change candidates"
    # rather than "everything is new", so the first manual run stays bounded.
    # The first successful --notify run commits the baseline.
    if snapshot is None:
        return [], False
    old = {
        component.id: (component.name, component.version, component.ecosystem)
        for component in snapshot.components
    }
    changed = [
        component.id
        for component in mapped.inventory.components
        if old.get(component.id)
        != (component.name, component.version, component.ecosystem)
    ]
    return changed, True


def build_scope(
    mapped: Mapped,
    standing: dict[str, dict],
    collected: Collected,
    snapshot: Inventory | None,
) -> Scope:
    order = mapped.inventory.component_ids()
    inventory_ids = set(order)
    standing_ids = {
        item["component_id"]
        for item in standing.values()
        if item["component_id"] in inventory_ids
    }
    advisory_ids = _advisory_component_ids(collected, mapped)
    changed_ids, baseline = _changed_ids(mapped, snapshot)
    selected = standing_ids | advisory_ids | set(changed_ids)
    anchored = False
    if not selected:
        # PORT NOTE: a valid Inventory needs one component. Quiet days keep a
        # single deterministic anchor instead of emitting an invalid empty
        # contract inventory.
        selected = {order[0]}
        anchored = True
    components = [
        component for component in mapped.inventory.components if component.id in selected
    ]
    try:
        inventory = Inventory(
            schema_version=1,
            environment=mapped.inventory.environment,
            components=components,
        )
    except ValidationError as error:
        raise OrchestrateError(f"Daily scope is invalid: {error}") from None
    return Scope(
        inventory=inventory,
        standing_ids=[item for item in order if item in standing_ids],
        advisory_ids=[item for item in order if item in advisory_ids],
        changed_ids=[item for item in order if item in set(changed_ids)],
        baseline=baseline,
        anchored=anchored,
    )


def check_scope(base: Inventory, final: Inventory, mapped: Mapped) -> None:
    for component in base.components:
        target = final.get_component(component.id)
        if target is None:
            raise OrchestrateError(
                f"Final scope removed base component {component.id}"
            )
        if target.model_dump() != component.model_dump():
            raise OrchestrateError(
                f"Final scope rewrote base component {component.id}"
            )
    for component in final.components:
        target = mapped.inventory.get_component(component.id)
        if target is None:
            raise OrchestrateError(
                f"Final scope added unknown component {component.id}"
            )
        if target.model_dump() != component.model_dump():
            raise OrchestrateError(
                f"Final scope rewrote component {component.id}"
            )


def _load_notified(path: Path) -> dict[str, str]:
    data = _read_json(path, {})
    if not isinstance(data, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in data.items()
    ):
        raise OrchestrateError("notified.json is invalid")
    return data


def _load_branches(path: Path) -> set[str]:
    data = _read_json(path, [])
    if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
        raise OrchestrateError("dependabot.json is invalid")
    return set(data)


def _load_issue_keys(path: Path) -> set[str]:
    data = _read_json(path, [])
    if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
        raise OrchestrateError("coverage_notified.json is invalid")
    return set(data)


def _atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as output:
            temporary = output.name
            output.write(text)
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def _atomic_json(path: Path, data) -> None:
    _atomic_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _finding_key(finding) -> str:
    return finding_key(finding.component_id, finding.title, finding.advisory)


def _snapshot_key(item: dict) -> str:
    return finding_key(item["component_id"], item["title"], item.get("advisory"))


def _alert_fingerprint(severity: str, status: str) -> str:
    return hashlib.sha256(json.dumps([severity, status]).encode()).hexdigest()


def _fingerprint(finding) -> str:
    # Severity and status only: source lists churn between runs as the model
    # re-picks URLs, and title re-wording is already absorbed by the identity.
    return _alert_fingerprint(finding.severity, finding.status)


def _first_advisory(title: str) -> str:
    match = ADVISORY_TOKEN.search(title)
    return match.group(0) if match else "not stated"


def _installed_version(mapped: Mapped, component_id: str) -> str:
    component = mapped.inventory.get_component(component_id)
    if component is None:
        return "not stated"
    return _clean(component.version, 120) or "not stated"


def _standing_snapshot(
    finding,
    mapped: Mapped,
    checked_at: str,
    first_seen: str,
) -> dict:
    return {
        "component_id": finding.component_id,
        "title": finding.title,
        "severity": finding.severity,
        "status": finding.status,
        "advisory": finding.advisory or _first_advisory(finding.title),
        "sources": [str(url) for url in finding.sources],
        "installed_version": finding.installed_version
        or _installed_version(mapped, finding.component_id),
        "affected_versions": finding.affected_versions or "not stated",
        "fixed_version": finding.fixed_version or "not stated",
        "exploited": finding.exploited or "unknown",
        "confidence": finding.confidence
        or {"confirmed": "high", "possible": "medium", "unverified": "low"}[
            finding.status
        ],
        "impact": finding.impact,
        "recommendation": finding.recommendation,
        "first_seen": first_seen,
        "last_checked": checked_at,
        "fingerprint": _fingerprint(finding),
    }


def _match_standing(
    findings: list,
    stored: dict[str, dict],
) -> tuple[dict[int, str], dict[int, list[str]]]:
    """Match findings to standing items by identity, then by shared advisory IDs.

    The model re-cites advisories with drifting identifier sets: a GHSA one
    day, its CVE the next, both the day after. Exact identity keys would turn
    each drift into a resolve-plus-re-alert pair. A non-empty advisory
    intersection on the same component means the report is describing the
    same open item, so the finding adopts the stored key's history and the
    stored item is consumed instead of resolved. Returns the per-finding
    matches (finding index -> stored key) and absorbed keys (finding index ->
    stored keys folded into that finding).
    """

    ids_by_key = {
        key: advisory_ids(item.get("advisory"), item["title"])
        for key, item in stored.items()
    }
    ids_by_finding = [
        advisory_ids(finding.advisory, finding.title) for finding in findings
    ]
    matches: dict[int, str] = {}
    taken: set[str] = set()
    for index, finding in enumerate(findings):
        key = _finding_key(finding)
        if key in stored:
            matches[index] = key
            taken.add(key)
            continue
        identifiers = ids_by_finding[index]
        if not identifiers:
            continue
        for stored_key, item in stored.items():
            if stored_key in taken or item["component_id"] != finding.component_id:
                continue
            if ids_by_key[stored_key] & identifiers:
                matches[index] = stored_key
                taken.add(stored_key)
                break
    absorbed: dict[int, list[str]] = {}
    for stored_key, item in stored.items():
        if stored_key in taken or not ids_by_key[stored_key]:
            continue
        for index, finding in enumerate(findings):
            if index not in matches or item["component_id"] != finding.component_id:
                continue
            if ids_by_key[stored_key] & ids_by_finding[index]:
                absorbed.setdefault(index, []).append(stored_key)
                taken.add(stored_key)
                break
    return matches, absorbed


def _reconcile_standing(
    stored: dict[str, dict],
    findings: list,
    matches: dict[int, str],
    absorbed: dict[int, list[str]],
    mapped: Mapped,
    checked_at: str,
    final_ids: set[str],
    searched_ids: set[str],
) -> tuple[dict[str, dict], list[dict]]:
    next_items: dict[str, dict] = {}
    for index, finding in enumerate(findings):
        prior: list[dict] = []
        matched_key = matches.get(index)
        if matched_key is not None and matched_key in stored:
            prior.append(stored[matched_key])
        for absorbed_key in absorbed.get(index, []):
            if absorbed_key in stored:
                prior.append(stored[absorbed_key])
        first_seen = min(
            (item["first_seen"] for item in prior), default=checked_at
        )
        next_items[_finding_key(finding)] = _standing_snapshot(
            finding,
            mapped,
            checked_at,
            first_seen,
        )
    resolved: list[dict] = []
    handled = set(matches.values())
    for keys in absorbed.values():
        handled.update(keys)
    for key, item in stored.items():
        if key in handled or key in next_items:
            continue
        component_id = item["component_id"]
        if component_id in final_ids and component_id in searched_ids:
            resolved.append(
                {
                    **item,
                    "resolution": (
                        f"Successful re-check of {component_id} reported no matching "
                        "finding in this run."
                    ),
                    "resolved_at": checked_at,
                }
            )
        else:
            next_items[key] = item
    return next_items, resolved


def _dashboard_status(status: str) -> str:
    return {
        "confirmed": "confirmed",
        "possible": "possible",
        "unverified": "unknown",
    }.get(status, "unknown")


def _dashboard_priority(severity: str, status: str) -> str:
    if status == "confirmed" and severity in {"critical", "high"}:
        return "act_now"
    if severity == "critical" or (status == "confirmed" and severity == "medium") or (
        status == "possible" and severity == "high"
    ):
        return "update_soon"
    return "monitor"


def _dashboard_confidence(status: str, confidence: str | None) -> str:
    return confidence or {
        "confirmed": "high",
        "possible": "medium",
        "unverified": "low",
    }.get(status, "low")


def _dashboard_finding(
    *,
    component_id: str,
    title: str,
    severity: str,
    status: str,
    impact: str,
    recommendation: str,
    sources: list,
    advisory: str | None,
    installed_version: str | None,
    affected_versions: str | None,
    fixed_version: str | None,
    exploited: str | None,
    confidence: str | None,
) -> dict:
    return {
        "component": component_id,
        "advisory": advisory or "not stated",
        "title": title,
        "severity": severity,
        "installed_version": installed_version or "not stated",
        "affected_versions": affected_versions or "not stated",
        "fixed_version": fixed_version or "not stated",
        "reason": impact,
        "action": recommendation,
        "priority": _dashboard_priority(severity, status),
        "status": _dashboard_status(status),
        "exploited": exploited or "unknown",
        "confidence": _dashboard_confidence(status, confidence),
        "sources": [str(source) for source in sources],
    }


def _archive_finding(finding, mapped: Mapped) -> dict:
    return _dashboard_finding(
        component_id=finding.component_id,
        title=finding.title,
        severity=finding.severity,
        status=finding.status,
        impact=finding.impact,
        recommendation=finding.recommendation,
        sources=finding.sources,
        advisory=finding.advisory or _first_advisory(finding.title),
        installed_version=finding.installed_version
        or _installed_version(mapped, finding.component_id),
        affected_versions=finding.affected_versions,
        fixed_version=finding.fixed_version,
        exploited=finding.exploited,
        confidence=finding.confidence,
    )


def _archive_resolved(item: dict) -> dict:
    return {
        **_dashboard_finding(
            component_id=item["component_id"],
            title=item["title"],
            severity=item["severity"],
            status=item["status"],
            impact=item.get("impact")
            or "Previously reported finding; the successful re-check found no match.",
            recommendation=item.get("recommendation")
            or "No action from this run; verify remediation independently.",
            sources=item.get("sources", []),
            advisory=item.get("advisory"),
            installed_version=item.get("installed_version"),
            affected_versions=item.get("affected_versions"),
            fixed_version=item.get("fixed_version"),
            exploited=item.get("exploited"),
            confidence=item.get("confidence"),
        ),
        "resolution": item["resolution"],
        "resolved_at": item["resolved_at"],
    }


def _urgent(findings: list) -> bool:
    return any(
        finding.severity == "critical"
        or (finding.severity == "high" and finding.status == "confirmed")
        for finding in findings
    )


def _issue_key(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()


def _coverage_issues(
    collected: Collected, mapped: Mapped, validated: Validated
) -> list[str]:
    aliases = _remote_aliases(collected.inventory)
    labels = [
        "error: " + _public_text(item, aliases, 300)
        for item in collected.checks.get("errors", [])
    ]
    if collected.dependabot_gap:
        labels.append(_public_text(collected.dependabot_gap, aliases, 300))
    labels += ["validation: " + _clean(item, 300) for item in validated.degraded]
    labels += mapped.issues
    return _unique(labels)


def _short_branch(branch: str) -> str:
    return re.sub(r"^dependabot/[^/]+/", "", branch)


def _dependabot_lines(open_branches: list[dict], new_branches: list[dict]) -> list[str]:
    if not open_branches:
        return []
    if not new_branches:
        return [f"Dependabot update PRs: {len(open_branches)} open, none new."]
    names = [_short_branch(str(entry.get("branch", ""))) for entry in new_branches]
    overflow = f" (+{len(names) - 5} more in the local report)" if len(names) > 5 else ""
    return [
        f"Dependabot update PRs: {len(names)} new of {len(open_branches)} open — "
        + ", ".join(names[:5])
        + overflow
    ]


def _notification_body(
    alerts: list,
    open_branches: list[dict],
    new_branches: list[dict],
    new_issue_labels: list[str],
    unchanged_issue_count: int,
    latest_path: Path,
    resolved: list[dict] | None = None,
) -> str:
    resolved = list(resolved or [])
    lines = [
        f"{len(alerts)} new/changed findings; {len(resolved)} resolved. "
        f"Full report: {latest_path}"
    ]
    ordered = sorted(
        alerts,
        key=lambda finding: (
            ["critical", "high", "medium", "low", "info"].index(finding.severity),
            _finding_key(finding),
        ),
    )
    notices = []
    if new_issue_labels:
        labels = [_clean(label, 80) for label in new_issue_labels[:3]]
        more = len(new_issue_labels) - len(labels)
        notices.append(
            f"New coverage issues: {len(new_issue_labels)} ({'; '.join(labels)}"
            + (f"; +{more} more" if more else "")
            + "); inspect the local report."
        )
    if unchanged_issue_count:
        notices.append(
            f"Coverage remains partial: {unchanged_issue_count} unchanged issue(s) in the local report."
        )
    updates = _dependabot_lines(open_branches, new_branches)
    resolved_lines: list[str] = []
    if resolved:
        resolved_lines.append(
            f"Resolved: {len(resolved)} standing finding(s) re-checked with no match."
        )
        resolved_lines += [
            f"- {_clean(item['component_id'], 80)} / {_clean(item['title'], 120)}"
            for item in resolved[:3]
        ]
        if len(resolved) > 3:
            resolved_lines.append(f"- +{len(resolved) - 3} more in the local report.")
    shown = 0
    for finding in ordered[:8]:
        line = (
            f"{finding.severity}: {finding.component_id} / {_clean(finding.title, 120)} "
            f"({finding.status}); {len(finding.sources)} source(s)"
        )
        reserve = (
            [f"+ {len(ordered)} additional findings in the local report."]
            + updates
            + notices
            + resolved_lines
        )
        if len("\n".join(lines + [line] + reserve + notices).encode()) > NTFY_BYTE_LIMIT:
            break
        lines.append(line)
        shown += 1
    if shown < len(ordered):
        lines.append(f"+ {len(ordered) - shown} additional findings in the local report.")
    return "\n".join(lines + resolved_lines + updates + notices)


def _copy_runner_artifacts(run_dir: Path, staging: Path) -> None:
    run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in ("report.json", "events.jsonl", "runner.log", "scope.json"):
        source = staging / name
        if source.exists():
            shutil.copy2(source, run_dir / name)


def _archive(
    checked_at: str,
    collected: Collected,
    mapped: Mapped,
    validated: Validated,
    scope: Scope,
    final_scope: Inventory,
    runner_summary: dict,
    alerts: list,
    resolved: list[dict],
    new_branches: list[dict],
    notification: dict,
    limitations: list[str],
) -> dict:
    report = validated.report
    aliases = _remote_aliases(collected.inventory)
    matches = []
    for item in collected.checks.get("osv_matches", []):
        if not isinstance(item, dict):
            continue
        advisory = _clean(item.get("advisory"), 150)
        url = _clean(item.get("url"), 2000)
        if not advisory or not url:
            continue
        entry = {"advisory": advisory, "url": url}
        for key, limit in (
            ("component", 120),
            ("ecosystem", 40),
            ("name", 120),
            ("version", 80),
        ):
            value = _clean(item.get(key), limit)
            if value:
                entry[key] = value
        matches.append(entry)
    kev_candidates = []
    for item in collected.checks.get("kev_candidates", []):
        if not isinstance(item, dict):
            continue
        cve = _clean(item.get("cveID"), 40)
        if not cve:
            continue
        kev_candidates.append(
            {
                "cveID": cve,
                **{
                    key: _clean(item.get(key), 300)
                    for key in (
                        "vendorProject",
                        "product",
                        "dateAdded",
                        "knownRansomwareCampaignUse",
                    )
                },
            }
        )
    advisory_checks = {
        "osv_matches": matches,
        "kev_candidates": kev_candidates,
        "osv_query_count": len(collected.checks.get("osv_queries", [])),
        "errors": [
            _public_text(item, aliases, 300)
            for item in collected.checks.get("errors", [])
        ],
    }
    if collected.checks.get("checked_at"):
        advisory_checks["checked_at"] = collected.checks["checked_at"]
    if collected.checks.get("kev_source"):
        advisory_checks["kev_source"] = collected.checks["kev_source"]
    if collected.checks.get("kev_catalog_version"):
        advisory_checks["kev_catalog_version"] = collected.checks[
            "kev_catalog_version"
        ]

    searches = runner_summary.get("searches")
    if not isinstance(searches, int):
        searches = validated.searches_successful
    usage = {"searches": searches, "evidence_entries": validated.evidence_entries}
    for key in ("elapsed_ms", "session"):
        if runner_summary.get(key) is not None:
            usage[key] = runner_summary[key]
    payload = {
        "checked_at": checked_at,
        "environment": mapped.inventory.environment,
        "assessment": report.assessment,
        "summary": report.summary,
        "checked_components": list(report.checked_component_ids),
        "limitations": _unique(limitations),
        "findings": [_archive_finding(finding, mapped) for finding in report.findings],
        "searches": searches,
        "usage": usage,
        "inventory": collected.inventory,
        "advisory_checks": advisory_checks,
        "dependabot": {
            "open": collected.dependabot,
            "new": new_branches,
            "gap": collected.dependabot_gap,
        },
        "evidence_ids": list(report.evidence_ids),
        "sources": [str(url) for url in report.sources],
        "research_notes": report.research_notes,
        "evidence": {
            "searches_attempted": validated.searches_attempted,
            "searches_successful": validated.searches_successful,
            "evidence_entries": validated.evidence_entries,
            "derived_evidence_ids": validated.derived_evidence_ids,
            "unattributed_searches": validated.unattributed_searches,
            "degraded": validated.degraded,
        },
        "runner": {
            "searches": runner_summary.get("searches"),
            "elapsed_ms": runner_summary.get("elapsed_ms"),
            "session": runner_summary.get("session"),
        },
        "scope": {
            "base_component_ids": scope.inventory.component_ids(),
            "final_component_ids": final_scope.component_ids(),
            "added_component_ids": [
                component_id
                for component_id in final_scope.component_ids()
                if component_id not in set(scope.inventory.component_ids())
            ],
            "standing_component_ids": scope.standing_ids,
            "advisory_component_ids": scope.advisory_ids,
            "changed_component_ids": scope.changed_ids,
            "baseline": scope.baseline,
            "anchored": scope.anchored,
            "full_component_count": len(mapped.inventory.components),
        },
        "alerts": [
            {
                "component_id": finding.component_id,
                "title": finding.title,
                "severity": finding.severity,
                "status": finding.status,
                "sources": [str(url) for url in finding.sources],
                "fingerprint": _fingerprint(finding),
            }
            for finding in alerts
        ],
        "notification": notification,
    }
    if resolved:
        payload["resolved_findings"] = [
            _archive_resolved(item) for item in resolved
        ]
    return payload


def _md(value: object, limit: int = 500) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value))
    return text.replace("`", "'").replace("<", "&lt;").replace(">", "&gt;")[:limit]


def _md_url(value: object) -> str:
    text = str(value)
    if text.startswith(("https://", "http://")) and not any(char in text for char in "<>"):
        return f"<{text}>"
    return ""


def _markdown(archive: dict) -> str:
    findings = archive["findings"]
    ordered = sorted(
        findings,
        key=lambda finding: (
            ["act_now", "update_soon", "monitor"].index(finding["priority"]),
            finding["component"],
            finding["title"],
        ),
    )
    lines = [
        "# Security watch",
        "",
        f"Checked: {archive['checked_at']}",
        "",
        f"Assessment: {archive['assessment']}",
        "",
        archive["summary"],
        "",
        "Advisory synthesis, not a full vulnerability scan or an all-clear certificate.",
        "",
        f"## Findings ({len(findings)})",
    ]
    if not ordered:
        lines.append("No actionable findings reported; this is not an all-clear.")
    for finding in ordered:
        sources = [_md_url(url) for url in finding["sources"]]
        lines += [
            "",
            f"### {finding['priority'].upper()} / {finding['status']}: "
            f"{_md(finding['component'], 80)} — {_md(finding['title'], 200)}",
            "",
            "Advisory: " + _md(finding["advisory"], 150),
            "",
            "Installed: " + _md(finding["installed_version"], 120)
            + "; affected: " + _md(finding["affected_versions"], 200)
            + "; fixed: " + _md(finding["fixed_version"], 120),
            "",
            "Reason: " + _md(finding["reason"], 1000),
            "",
            "Action: " + _md(finding["action"], 1000),
            "",
            "Exploited: " + _md(finding["exploited"], 20)
            + "; confidence: " + _md(finding["confidence"], 20),
            "",
            "Sources:",
            *[f"- {url}" for url in sources if url],
        ]

    resolved = archive.get("resolved_findings", [])
    if resolved:
        lines += ["", f"## Resolved ({len(resolved)})"]
        for finding in resolved:
            lines += [
                "",
                f"### {_md(finding['component'], 80)} — {_md(finding['title'], 200)}",
                "",
                "Resolution: " + _md(finding["resolution"], 500),
                "",
                "Resolved at: " + _md(finding["resolved_at"], 40),
            ]

    scope = archive["scope"]
    lines += [
        "",
        "## Coverage",
        "",
        f"Checked components: {len(archive['checked_components'])}; "
        f"daily scope: {len(scope['base_component_ids'])}; "
        f"final scope: {len(scope['final_component_ids'])}; "
        f"inventory components: {scope['full_component_count']}.",
        f"Search attempts: {archive['evidence']['searches_attempted']}; "
        f"successful: {archive['evidence']['searches_successful']}; "
        f"evidence entries: {archive['evidence']['evidence_entries']}; "
        f"derived evidence ids: {archive['evidence']['derived_evidence_ids']}; "
        f"unattributed searches: {archive['evidence']['unattributed_searches']}.",
    ]
    if archive["checked_components"]:
        lines += [
            "",
            "Checked: " + ", ".join(archive["checked_components"]),
        ]
    if scope["added_component_ids"]:
        lines += [
            "",
            "Added by news triage: " + ", ".join(scope["added_component_ids"]),
        ]

    osv = archive["advisory_checks"]
    matches = osv["osv_matches"]
    kev_candidates = osv["kev_candidates"]
    lines += [
        "",
        "## Deterministic advisory checks",
        "",
        f"OSV: {osv['osv_query_count']} package-version queries; "
        f"{len(matches)} match receipts across "
        f"{len({match.get('component') for match in matches})} components.",
        f"CISA KEV: catalog {osv.get('kev_catalog_version') or 'unavailable'}; "
        f"{len(kev_candidates)} inventory-relevant candidates.",
    ]
    if matches:
        lines += ["", "### OSV package matches (applicability unverified)"]
        grouped: dict[tuple[str, str, str, str], list[dict]] = {}
        for match in matches:
            key = (
                match.get("component", ""),
                match.get("name", ""),
                match.get("version", ""),
                match.get("ecosystem", ""),
            )
            grouped.setdefault(key, []).append(match)
        for key in sorted(grouped):
            component, name, version, ecosystem = key
            lines.append(
                f"- {_md(component, 120)} / {_md(name, 120)} {_md(version, 80)} "
                f"({_md(ecosystem, 40)}):"
            )
            for match in sorted(grouped[key], key=lambda item: item["advisory"]):
                url = _md_url(match["url"])
                lines.append(
                    f"  - {_md(match['advisory'], 150)}" + (f" {url}" if url else "")
                )
    if kev_candidates:
        lines += ["", "### CISA KEV candidates"]
        for candidate in kev_candidates:
            lines.append(
                f"- {_md(candidate['cveID'], 40)} "
                f"{_md(candidate.get('vendorProject'), 80)} "
                f"{_md(candidate.get('product'), 120)} "
                f"(added {_md(candidate.get('dateAdded'), 40)}; "
                f"ransomware {_md(candidate.get('knownRansomwareCampaignUse'), 20)})"
            )

    dependabot = archive["dependabot"]
    lines += ["", "## Dependabot update branches"]
    if dependabot["gap"]:
        lines.append(_md(dependabot["gap"]))
    elif not dependabot["open"]:
        lines.append("No open Dependabot update branches.")
    else:
        fresh = {entry.get("branch") for entry in dependabot["new"]}
        for entry in dependabot["open"]:
            lines.append(
                f"- {'NEW ' if entry.get('branch') in fresh else ''}"
                f"{_md(_short_branch(str(entry.get('branch', ''))), 160)} — "
                f"opened {_md(entry.get('opened'), 40)}, tip {_md(entry.get('tip'), 40)}"
            )

    lines += ["", "## Coverage and limitations"]
    limitations = _unique(archive["limitations"])
    lines += [f"- {_md(item, 500)}" for item in limitations]
    lines += [f"- validation: {_md(item, 500)}" for item in archive["evidence"]["degraded"]]
    if not (limitations or archive["evidence"]["degraded"]):
        lines.append("- None recorded.")

    notification = archive["notification"]
    resolved_count = notification.get("resolved", 0)
    if notification["requested"]:
        lines.append(
            f"Requested; alertable: {notification['alerts']} finding(s), "
            f"{resolved_count} resolved, "
            f"{notification['new_branches']} new Dependabot branch(es), "
            f"{notification['new_coverage_issues']} new coverage issue(s); "
            f"urgent: {'yes' if notification['urgent'] else 'no'}."
        )
    else:
        lines.append(
            f"Not requested (manual run); would alert: {notification['alerts']} finding(s), "
            f"{resolved_count} resolved, "
            f"{notification['new_branches']} new Dependabot branch(es), "
            f"{notification['new_coverage_issues']} new coverage issue(s); "
            f"urgent: {'yes' if notification['urgent'] else 'no'}."
        )
    return "\n".join(lines) + "\n"


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def run(
    config: dict,
    send_notifications: bool = False,
    *,
    collector,
    runner=None,
    validator=None,
    notifier=None,
) -> int:
    runner = runner or run_runner
    validator = validator or validate_run
    notifier = notifier or collector.notify

    state = Path(config["state_dir"]).expanduser()
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state / "run.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise OrchestrateError("Another security-watch run is already active") from None

        stamp = _stamp()
        collected = collect(collector, config)
        mapped = map_inventory(collected, config)
        news_queries = _news_queries(config)
        run_dir = state / "runs" / stamp
        run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        inventory_path = run_dir / "inventory.json"
        _atomic_json(inventory_path, mapped.inventory.model_dump(mode="json"))

        snapshot_path = state / "inventory.json"
        snapshot = _load_snapshot(snapshot_path)
        standing_path = state / "standing.json"
        stored_standing, standing_key_map, standing_survivors = (
            _canonicalize_standing(_load_standing(standing_path))
        )
        scope = build_scope(mapped, stored_standing, collected, snapshot)
        _atomic_json(
            run_dir / "base_scope.json", scope.inventory.model_dump(mode="json")
        )

        # PORT NOTE: the runner's edit permission is workspace-relative
        # (runner/.state/**), so the agent can only write report.json and the
        # scope file inside the runner tree. Both are copied to the state run;
        # the events log and full mapped inventory live in state.
        staging = RUNNER_DIR / ".state" / "runs" / stamp
        staging.mkdir(mode=0o700, parents=True, exist_ok=True)
        scope_path = staging / "scope.json"
        _atomic_json(scope_path, scope.inventory.model_dump(mode="json"))
        standing_input_path = staging / "standing.json"
        _atomic_json(standing_input_path, list(stored_standing.values()))
        triage_path = staging / "triage.json"
        _atomic_json(
            triage_path,
            {
                "components": [
                    component.model_dump(mode="json")
                    for component in mapped.inventory.components
                ],
                "news_queries": news_queries,
            },
        )
        session = runner(
            config,
            scope_path,
            staging,
            standing_path=standing_input_path,
            triage_path=triage_path,
        )
        try:
            summary = session.summary
            repairs = 0
            while True:
                _copy_runner_artifacts(run_dir, staging)
                final_path = run_dir / "scope.json"
                try:
                    final_scope = load_inventory(final_path)
                except InventoryError as error:
                    raise OrchestrateError(f"Final scope is invalid: {error}") from None
                # Scope containment is terminal, not repairable: a report
                # rejection is a clerical miss, an escaped scope is the agent
                # leaving its box.
                check_scope(scope.inventory, final_scope, mapped)
                try:
                    validated = validator(
                        run_dir / "report.json",
                        final_path,
                        run_dir / "events.jsonl",
                        mandated_queries=news_queries,
                    )
                    break
                except OrchestrateError as error:
                    # A rejected report is mechanical: the runner session
                    # holds the research context, so send the exact errors
                    # back over the turn protocol instead of discarding the
                    # run. The gate stays binary - only a fully revalidated
                    # report publishes.
                    if repairs >= MAX_REPAIR_ROUNDS:
                        raise
                    repairs += 1
                    summary = session.repair(
                        "Your report was rejected: "
                        + str(error).removeprefix("Report validation failed: ")
                        + " Correct it from your search and rewrite report.json"
                        " at the same path."
                    )
        finally:
            session.close()
            _copy_runner_artifacts(run_dir, staging)
            shutil.rmtree(staging, ignore_errors=True)
        checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        limitations = list(mapped.limitations)
        if not scope.baseline:
            limitations.append(
                "No committed inventory baseline; new/changed-component scope "
                "was unavailable this run."
            )
        if scope.anchored:
            limitations.append(
                "No standing, advisory, or inventory-change scope; anchored on "
                + scope.inventory.component_ids()[0]
                + "."
            )
        if collected.dependabot_gap:
            limitations.append(
                _public_text(
                    collected.dependabot_gap,
                    _remote_aliases(collected.inventory),
                )
            )
        final_ids = final_scope.component_ids()
        if len(final_ids) < len(mapped.inventory.components):
            limitations.append(
                f"Daily scope covered {len(final_ids)} of "
                f"{len(mapped.inventory.components)} inventory components; "
                "components outside the final scope were not researched this run."
            )
        unchecked_scope = sorted(
            set(final_ids) - set(validated.report.checked_component_ids)
        )
        if unchecked_scope:
            limitations.append(
                "Scope components not successfully checked: "
                + ", ".join(unchecked_scope)
            )
        orphaned = sorted(
            {
                item["component_id"]
                for item in stored_standing.values()
                if item["component_id"] not in set(mapped.inventory.component_ids())
            }
        )
        if orphaned:
            limitations.append(
                "Standing items whose component is no longer inventoried: "
                + ", ".join(orphaned)
            )
        limitations += ["Validation degraded: " + item for item in validated.degraded]
        limitations = _unique(limitations)

        notified_path = state / "notified.json"
        # Migration: title keys follow their items to the canonical key. When
        # several old keys collapse, only the surviving snapshot's delivered
        # fingerprint may carry over, independent of file order.
        stored_notified = {}
        for key, value in _load_notified(notified_path).items():
            new_key = standing_key_map.get(key, key)
            if standing_survivors.get(new_key, key) != key:
                continue
            stored_notified[new_key] = value
        # Migration: fingerprints written by the retired source-list format
        # can never equal the current severity/status hash. An entry that
        # mirrors its standing item's recorded fingerprint provably describes
        # that delivered snapshot, so it is rewritten in the current format;
        # diverged entries (a manual run moved the snapshot) still alert.
        for key, item in stored_standing.items():
            if stored_notified.get(key) == item.get("fingerprint"):
                stored_notified[key] = _alert_fingerprint(
                    item.get("severity"), item.get("status")
                )
        matches, absorbed = _match_standing(
            validated.report.findings, stored_standing
        )
        # A matched finding compares its fingerprint against the notified
        # entry of the standing item it adopts, so advisory-set drift re-keys
        # the item silently instead of alerting as new.
        alerts = [
            finding
            for index, finding in enumerate(validated.report.findings)
            if stored_notified.get(matches.get(index, _finding_key(finding)))
            != _fingerprint(finding)
        ]
        # PORT NOTE: the report contract has no priority field; every validated
        # finding is eligible for new/changed delivery. The retired pipeline
        # alerted only act_now/update_soon findings.

        standing_next, resolved = _reconcile_standing(
            stored_standing,
            validated.report.findings,
            matches,
            absorbed,
            mapped,
            checked_at,
            set(final_ids),
            set(validated.searched_component_ids),
        )

        delivered_path = state / "dependabot.json"
        delivered = _load_branches(delivered_path)
        new_branches = [
            entry
            for entry in collected.dependabot
            if isinstance(entry, dict)
            and isinstance(entry.get("branch"), str)
            and entry["branch"] not in delivered
        ]

        coverage_path = state / "coverage_notified.json"
        stored_issues = _load_issue_keys(coverage_path)
        issue_labels = _coverage_issues(collected, mapped, validated)
        issue_by_key = {_issue_key(label): label for label in issue_labels}
        new_issue_keys = sorted(set(issue_by_key) - stored_issues)
        new_issue_labels = [issue_by_key[key] for key in new_issue_keys]
        unchanged_issues = len(issue_by_key) - len(new_issue_keys)

        notification = {
            "requested": send_notifications,
            "alerts": len(alerts),
            "resolved": len(resolved),
            "new_branches": len(new_branches),
            "new_coverage_issues": len(new_issue_labels),
            "urgent": _urgent(alerts),
        }
        archive = _archive(
            checked_at,
            collected,
            mapped,
            validated,
            scope,
            final_scope,
            summary,
            alerts,
            resolved,
            new_branches,
            notification,
            limitations,
        )
        reports = state / "reports"
        reports.mkdir(mode=0o700, parents=True, exist_ok=True)
        _atomic_json(reports / (stamp + ".json"), archive)
        rendered = _markdown(archive)
        _atomic_text(reports / (stamp + ".md"), rendered)
        _atomic_json(state / "latest.json", archive)
        _atomic_text(state / "latest.md", rendered)

        if send_notifications:
            if alerts or new_branches or new_issue_labels or resolved:
                # PORT NOTE: resolutions share the one ntfy delivery instead of
                # sending a second notification; state commits after success.
                body = _notification_body(
                    alerts,
                    collected.dependabot,
                    new_branches,
                    new_issue_labels,
                    unchanged_issues,
                    state / "latest.md",
                    resolved,
                )
                try:
                    notifier(config, body, _urgent(alerts))
                except Exception as error:  # noqa: BLE001 - delivery boundary
                    raise OrchestrateError(
                        f"Notification failed ({type(error).__name__})"
                    ) from None
            # Notified mirrors the active standing items: one entry per
            # finding, under its (possibly re-keyed) identity.
            delivered_notified = {
                _finding_key(finding): _fingerprint(finding)
                for finding in validated.report.findings
            }
            _atomic_json(notified_path, delivered_notified)
            _atomic_json(
                delivered_path,
                [
                    entry["branch"]
                    for entry in collected.dependabot
                    if isinstance(entry, dict) and isinstance(entry.get("branch"), str)
                ],
            )
            _atomic_json(
                coverage_path, sorted(issue_by_key)[:COVERAGE_ISSUE_LIMIT]
            )
            _atomic_json(standing_path, standing_next)
            _atomic_json(snapshot_path, mapped.inventory.model_dump(mode="json"))

        cutoff = time.time() - int(config["retention_days"]) * 86400
        for path in reports.iterdir():
            if REPORT_STAMP.fullmatch(path.name) and path.stat().st_mtime < cutoff:
                path.unlink()
        for path in (state / "runs").iterdir():
            if (
                path.is_dir()
                and RUN_STAMP.fullmatch(path.name)
                and path.stat().st_mtime < cutoff
            ):
                shutil.rmtree(path, ignore_errors=True)

        partial = bool(
            collected.checks.get("errors")
            or collected.inventory.get("collection_errors")
            or collected.dependabot_gap
        )
        print(f"Report: {reports / (stamp + '.md')}")
        print(
            f"Findings: {len(validated.report.findings)}; "
            f"standing: {len(standing_next)}; resolved: {len(resolved)}; "
            f"new/changed alerts: {len(alerts)}; "
            f"scope: {len(final_ids)}/{len(mapped.inventory.components)}; "
            f"source errors: {len(collected.checks.get('errors', []))}; "
            f"Dependabot new: {len(new_branches)}; "
            f"repair rounds: {repairs}; "
            f"notification: {'requested' if send_notifications else 'manual'}"
        )
        return 2 if partial else 0


def _alarm(*_) -> None:
    raise OrchestrateError("Run exceeded its deadline")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m security_watch.orchestrate",
        description=(
            "Collect the inventory, run the local research runner, validate "
            "the report, and write/alert the daily state."
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help=f"orchestration config (default: {DEFAULT_CONFIG})",
    )
    parser.add_argument(
        "--notify",
        action="store_true",
        help="deliver new/changed and resolved findings, Dependabot branches, and coverage issues",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    os.umask(0o077)
    config = None
    collector = None
    try:
        config = load_config(args.config)
        collector = load_collector()
        signal.signal(signal.SIGALRM, _alarm)
        signal.alarm(_positive_int(config, "deadline_seconds") + 300)
        try:
            return run(config, args.notify, collector=collector)
        finally:
            signal.alarm(0)
    except (OrchestrateError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        message = (
            str(error)
            if isinstance(error, OrchestrateError)
            else f"Local operation/configuration error ({type(error).__name__})"
        )
        print("Security watch failed: " + message, file=sys.stderr)
        if args.notify and config and collector is not None:
            try:
                collector.notify(config, "Security check FAILED; no all-clear result. " + message)
            except Exception:  # noqa: BLE001 - best-effort failure delivery
                print("Failure notification could not be delivered", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
