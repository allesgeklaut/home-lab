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
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from .followup import (
    fix_keys,
    fix_notices,
    NOT_RECHECKED,
    merge_findings,
    package_updates,
    urgent_notices,
)
from .groups import flaw_id, for_release, is_quiet, notable
from .identity import ADVISORY_TOKEN, advisory_ids, clean_title, finding_key
from .inventory import InventoryError, load_inventory
from .modelview import model_facts
from .models import MAX_COMPONENTS, Inventory, InventoryComponent, SecurityReport
from .prune import closure_ids, prune
from .review import Journal, annotate, verify_references
from .runner_validate import (
    RESEARCH_FILE,
    InputError,
    ReportInputError,
    _degraded,
    _load_candidate,
    _load_events,
    _reconstruct,
    derive_evidence_ids,
    record_facts_receipts,
)
from .storage import atomic_json as _atomic_json
from .storage import atomic_text as _atomic_text
from .validation import ReportValidationError, validate_report

PROJECT_ROOT = Path(__file__).resolve().parent.parent
COLLECTION_SCRIPT = PROJECT_ROOT.parent / "scripts" / "security-watch-collect.py"
RUNNER_DIR = PROJECT_ROOT / "runner"
DEFAULT_CONFIG = Path(__file__).with_name("orchestrate.json")
COVERAGE_ISSUE_LIMIT = 200
NTFY_BYTE_LIMIT = 3500
REPORT_STAMP = re.compile(r"\d{8}T\d{12}Z\.(?:json|md)\Z")
RUN_STAMP = re.compile(r"\d{8}T\d{12}Z\Z")
MAX_REPAIR_ROUNDS = 5
# Design epoch for the committed state (snapshot + verification ledger).
# Bump on any change to the component-id or state scheme: the first run of
# a new epoch treats today as the baseline (no new/changed history, no
# ledger due), so a redesign can never produce a research spike.
CURRENT_EPOCH = 2


class OrchestrateError(RuntimeError):
    """A configuration, runner, validation, or notification failure."""


class RunnerDeadline(OrchestrateError):
    """The review used up its time."""


# run.ts exits with this when its deadline passes.
DEADLINE_EXIT = 4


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
    instance_keys: dict[tuple[str, str, str], str]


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
    incomplete: bool = False  # time ran out; this is what had been saved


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
    # The product filter below trims what is shown, not what counts as
    # exploited: it misses names such as "GNU C Library".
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


def _host_aliases(inventory: dict) -> list[str]:
    hosts = [inventory.get("host", {})] + [
        item.get("host", {})
        for item in inventory.get("remote_hosts", [])
        if isinstance(item, dict)
    ]
    return [
        _slug(_clean(host.get("alias"), 60) or "host")
        for host in hosts
        if isinstance(host, dict)
    ]


def _hosts_complete(collected: Collected, mapped: Mapped) -> bool:
    """Absence is only meaningful after a full read without omissions."""
    return not collected.inventory.get("collection_errors") and not mapped.issues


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
    # One instance per real thing: a container, a package inside a
    # container, or a host's package - scoped by its owner, so two hosts
    # running "curl" are two components and never one merged entry.
    # instance_keys joins receipt rows to instances by (origin, name,
    # version); both sides come from the same collected inventory.
    candidates: list[
        tuple[str, str, str, str, str | None, tuple[str, str, str] | None]
    ] = []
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
        # A remote container is its host's instance: host-scope the id.
        scope = raw_id.split(":", 1)[0] if ":" in raw_id else ""
        instance_id = _slug(f"{scope}-{application}" if scope else application)
        image = _clean(component.get("image"), 240)
        leaf = image.split("/")[-1].split("@", 1)[0].split(":", 1)[0]
        if not leaf or leaf.lower() in GENERIC_IMAGE_NAMES or leaf in {"private-image", "local-image"}:
            leaf = application
        notes = _clean(component.get("exposure"), 300) or None
        candidates.append(
            (
                instance_id,
                _clean(leaf, 120) or application,
                version,
                "container",
                notes,
                None,
            )
        )

    # PORT NOTE: the component cap bounds the prompt-facing inventory. Runtime
    # packages are mapped before OS packages so advisory-receipt-covered
    # versions reach the model; overflow stays visible below. The receipt
    # design keeps the agent's research bounded by actual advisories, not by
    # inventory size.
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
        owner = _clean(package.get("component"), 120)
        # Each container's copy of a package is its own instance.
        instance_id = _slug(f"{owner.replace(':', '-')}-{name}")
        notes = (
            f"runtime package inside the {owner.split(':')[-1]} container"
            if owner
            else "runtime package"
        )
        candidates.append(
            (
                instance_id,
                name,
                version,
                ecosystem,
                _clean(notes, 300),
                (owner, name, version),
            )
        )

    kernel = _version(source.get("host", {}).get("kernel"))
    if kernel:
        candidates.append(
            (
                "linux-kernel",
                "Linux kernel",
                kernel,
                "OS",
                "running host kernel",
                None,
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
        alias = _clean(host.get("alias"), 60) or "host"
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
                    _slug(f"{alias}-{name}"),
                    version,
                    (f"host:{alias}", name, version),
                )
            )
    for _, name, _, component_id, version, key in sorted(
        host_candidates, key=lambda item: (item[0], item[1], item[2])
    ):
        candidates.append((component_id, name, version, "OS", "host package", key))

    components: list[InventoryComponent] = []
    # Receipt rows join instances by (origin, name, version); only instances
    # that made it past the cap are registered.
    instance_keys: dict[tuple[str, str, str], str] = {}
    seen: set[str] = set()
    duplicates = 0
    overflow = 0
    for component_id, name, version, ecosystem, notes, key in candidates:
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
        if key is not None:
            instance_keys.setdefault(key, component_id)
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
    return Mapped(inventory, _unique(limitations), issues, instance_keys)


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

    Dispatch serialized tool requests until the runner returns a turn
    summary. Final validation and repair stay outside this loop.
    """

    def __init__(self, process, run_dir: Path, deadline: int, log) -> None:
        self._process = process
        self._run_dir = run_dir
        self._deadline = deadline
        self._log = log
        self._started = time.time()
        self._closed = False
        self.summary: dict = {}
        self.journal: Journal | None = None
        self.archive = run_dir

    def _read_turn(self) -> dict:
        while True:
            line = self._process.stdout.readline()
            if not line:
                code = self._wait()
                kind = RunnerDeadline if code == DEADLINE_EXIT else OrchestrateError
                raise kind(f"Runner exited before a turn completed: {_tail(self._run_dir / 'runner.log')}".rstrip(": "))
            try:
                summary = json.loads(line)
            except ValueError:
                raise OrchestrateError("Runner turn line is not valid JSON") from None
            if not isinstance(summary, dict) or "method" not in summary:
                break
            if self.journal is None:
                self.journal = Journal(self._run_dir, self.archive, self._started + self._deadline)
            result = self.journal.call(summary["method"], summary.get("input"))
            try:
                self._process.stdin.write(json.dumps({"result": result}) + "\n")
                self._process.stdin.flush()
            except OSError:
                pass  # The runner has gone; the next read says why.
        if not isinstance(summary, dict) or summary.get("ok") is not True:
            detail = summary.get("error") if isinstance(summary, dict) else "invalid turn line"
            raise OrchestrateError(f"Runner turn failed: {_clean(str(detail), 300)}")
        self.summary = summary
        return summary

    def resolutions(self, events_path, inventory):
        return self.journal.resolutions(events_path, inventory) if self.journal else {}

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
            raise RunnerDeadline("Runner overran its deadline") from None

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
            kind = RunnerDeadline if code == DEADLINE_EXIT else OrchestrateError
            raise kind(f"Runner exited {code}: {_tail(self._run_dir / 'runner.log')}".rstrip(": "))


def run_runner(
    config: dict,
    inventory_path: Path,
    run_dir: Path,
    *,
    events_log: Path,
    standing_path: Path | None = None,
    facts_path: Path | None = None,
) -> RunnerSession:
    deadline = _positive_int(config, "deadline_seconds")
    run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    events_log.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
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
    if facts_path is not None:
        command += ["--facts", str(facts_path)]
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
    session.archive = events_log.parent
    try:
        session.summary = session._read_turn()
    except Exception:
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
    *,
    facts: dict | None = None,
) -> Validated:
    try:
        inventory = load_inventory(inventory_path)
        events = _load_events(Path(events_path))
        reconstruction = _reconstruct(events, inventory)
        journal_path = Path(events_path).parent / "review.json"
        if journal_path.exists():
            verify_references(_read_json(journal_path, {}), reconstruction.ledger, facts)
        if facts is not None:
            record_facts_receipts(reconstruction.ledger, facts)
        report, finding_lines = _load_candidate(Path(report_path), inventory)
        derived = derive_evidence_ids(report, reconstruction.ledger)
        validate_report(report, inventory, reconstruction.ledger, finding_lines=finding_lines)
    except (InventoryError, InputError, KeyError, TypeError, ReportValidationError) as error:
        raise OrchestrateError(f"Report validation failed: {error}") from error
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
        item = dict(item, title=clean_title(item["title"]))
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
    """Committed inventory baseline; None when absent or epoch changed.

    The snapshot carries the design epoch it was written under. A new
    epoch means the old component ids describe a different world: no
    new/changed flags, and the ledger resets - today is the baseline.
    """
    if not path.exists():
        return None
    data = _read_json(path, {})
    if not isinstance(data, dict) or data.get("epoch") != CURRENT_EPOCH:
        return None
    try:
        return Inventory.model_validate(data.get("inventory"))
    except ValidationError as error:
        raise OrchestrateError(f"Inventory snapshot is invalid: {error}") from None


def _words_key(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _change_flags(
    mapped: Mapped, snapshot: Inventory | None
) -> tuple[set[str], set[str], bool]:
    """(new ids, changed ids, baseline present) against the last snapshot.

    An absent baseline is treated as "no flags" rather than "everything is
    new", so the first run stays bounded. The first successful --notify run
    commits the baseline.
    """
    if snapshot is None:
        return set(), set(), False
    old = {
        component.id: (component.name, component.version, component.ecosystem)
        for component in snapshot.components
    }
    new_ids: set[str] = set()
    changed_ids: set[str] = set()
    for component in mapped.inventory.components:
        if component.id not in old:
            new_ids.add(component.id)
        elif old[component.id] != (
            component.name,
            component.version,
            component.ecosystem,
        ):
            changed_ids.add(component.id)
    return new_ids, changed_ids, True


def _unchecked_components(mapped: Mapped) -> list[InventoryComponent]:
    """Components with no structured advisory source.

    Container images and other-ecosystem packages have no advisory database;
    the running kernel has no per-version distro row either. These rely on
    news triage, KEV matching, and the verification-recency ledger.
    """
    return [
        component
        for component in mapped.inventory.components
        if component.ecosystem not in ("PyPI", "npm", "OS")
        or component.id == "linux-kernel"
    ]


def _receipt_facts(
    collected: Collected, mapped: Mapped
) -> tuple[dict[str, dict], list[dict]]:
    """Attach every receipt row to its instance.

    Receipt rows and instances come from the same collected inventory, so
    the (origin, name, version) key joins one-to-one and every advisory
    lands on the exact instance it affects. A row that joins nothing
    means the cap dropped the instance or collector and mapper disagree;
    it is returned as a safety net and surfaces as a run issue, never a
    silent drop.
    """
    checks = collected.checks if isinstance(collected.checks, dict) else {}
    receipts = checks.get("receipts")
    if not isinstance(receipts, dict):
        return {}, []
    details = receipts.get("advisory_details")
    details = details if isinstance(details, dict) else {}
    joined: dict[str, dict] = {}
    unjoined: list[dict] = []
    for row in receipts.get("queries", []):
        if not isinstance(row, dict):
            continue
        origin = _clean(row.get("origin"), 120)
        name = _clean(row.get("name"), 120)
        version = _clean(row.get("version"), 80)
        if row.get("status") == "upstream":
            # Third-party build (nodesource, docker, OMV, vendor kernels):
            # no advisory database speaks for its lineage, so it must never
            # read as a clean check - the recency ledger covers it instead.
            component_id = mapped.instance_keys.get((origin, name, version))
            if component_id is not None:
                joined[component_id] = {
                    "status": "unchecked",
                    "advisories": [],
                    "error": "",
                }
            continue
        status = "clean" if row.get("status") == "ok" else "error"
        error = ""
        if status == "error":
            error = _clean(row.get("error"), 200) or "receipt query failed"
        advisories: list[dict] = []
        if status == "clean":
            raw = row.get("advisories")
            if isinstance(raw, list) and raw:
                status = "affected"
                for identifier in raw:
                    identifier = _clean(identifier, 150)
                    if not identifier:
                        continue
                    detail = details.get(identifier)
                    detail = detail if isinstance(detail, dict) else {}
                    url = _clean(detail.get("url"), 2000) or (
                        "https://osv.dev/vulnerability/" + identifier
                    )
                    listed = {
                            "id": identifier,
                            "url": url,
                            "summary": _clean(detail.get("summary"), 400),
                            "affected_versions": _clean(
                                detail.get("affected_versions"), 200
                            )
                            or "not stated",
                            "fixed_version": _clean(detail.get("fixed_version"), 120)
                            or "not stated",
                        }
                    listed["flaw"] = flaw_id(identifier, detail)
                    advisories.append(
                        for_release(
                            listed,
                            detail,
                            _clean(row.get("ecosystem"), 40),
                            _clean(row.get("queried"), 120) or name,
                            version,
                        )
                    )
        component_id = mapped.instance_keys.get((origin, name, version))
        if component_id is None:
            if advisories:
                unjoined.append(
                    {
                        "name": name,
                        "version": version,
                        "ecosystem": _clean(row.get("ecosystem"), 40),
                        "origin": origin,
                        "advisory_count": len(advisories),
                        "advisories": [
                            advisory["id"] for advisory in advisories[:10]
                        ],
                    }
                )
            continue
        joined[component_id] = {
            "status": status,
            "advisories": advisories,
            "error": error,
            "package": _clean(row.get("queried"), 120) or name,
            "release": _clean(row.get("ecosystem"), 40),
        }
    return joined, unjoined


def _ledger_components(
    mapped: Mapped, receipts: dict[str, dict]
) -> list[InventoryComponent]:
    """Recency-ledger components.

    Base set: components with no structured advisory source (containers,
    running kernel). Extended with upstream-build host packages, whose
    distro receipt is deliberately not trustworthy (collector status
    "upstream") - they are checked on the recency cadence, not daily.
    """
    base = _unchecked_components(mapped)
    base_ids = {component.id for component in base}
    upstream_ids = {
        component_id
        for component_id, receipt in receipts.items()
        if receipt["status"] == "unchecked"
    }
    return base + [
        component
        for component in mapped.inventory.components
        if component.id in upstream_ids and component.id not in base_ids
    ]


def _kev_facts(collected: Collected, mapped: Mapped) -> dict[str, list[dict]]:
    """Attribute collected KEV candidates to inventory components (fuzzy)."""
    attributed: dict[str, list[dict]] = {}
    for candidate in collected.checks.get("kev_candidates", []):
        if not isinstance(candidate, dict):
            continue
        product = _words_key(candidate.get("product"))
        if len(product) < 4:
            continue
        for component in mapped.inventory.components:
            aliases = {_words_key(component.id), _words_key(component.name)} - {""}
            if not any(
                len(alias) >= 4 and (product in alias or alias in product)
                for alias in aliases
            ):
                continue
            attributed.setdefault(component.id, []).append(
                {
                    "cve": _clean(candidate.get("cveID"), 40),
                    "product": _clean(candidate.get("product"), 120),
                    "dateAdded": _clean(candidate.get("dateAdded"), 40),
                    "knownRansomwareCampaignUse": _clean(
                        candidate.get("knownRansomwareCampaignUse"), 40
                    ),
                }
            )
    return attributed


def _due_unchecked(
    unchecked: list[InventoryComponent],
    verification: dict[str, dict],
    *,
    recency_days: int,
    cap: int,
) -> tuple[set[str], int]:
    """Recency-due ledger instances, plus how many the cap deferred.

    An instance with no ledger entry or a changed version is due
    immediately and never deferred; staleness is capped per run, oldest
    verification first, so a fleet change cannot explode one run. On an
    epoch reset the caller passes fresh entries for every instance, so
    nothing is due from history - a design change can never spike a run.
    """
    now_dt = datetime.now(timezone.utc)
    due: set[str] = set()
    stale: list[tuple[str, str]] = []
    for component in unchecked:
        entry = verification.get(component.id)
        if entry is None or entry.get("version") != component.version:
            due.add(component.id)
            continue
        last_text = str(entry.get("last_verified", ""))
        try:
            last = datetime.fromisoformat(last_text)
        except ValueError:
            last = None
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if last is None or (now_dt - last).days >= recency_days:
            stale.append((last_text, component.id))
    stale.sort()
    added = 0
    deferred = 0
    for _, component_id in stale:
        if added >= cap:
            deferred += 1
            continue
        due.add(component_id)
        added += 1
    return due, deferred


def _build_facts(
    collected: Collected,
    mapped: Mapped,
    snapshot: Inventory | None,
    standing_ids: set[str],
    verification: dict[str, dict],
    epoch_reset: bool,
    config: dict,
) -> tuple[dict, dict]:
    """Build the runner facts payload; return (payload, notes).

    Receipts are the collector's authoritative affected-version answers,
    joined per instance. A missing receipt on a receipt-capable instance
    is an error status - a lost receipt must never read as a clean check.
    On an epoch reset the ledger restarts from today: nothing is due from
    history, so a design change can never spike a run. The payload is
    data, not instructions: the agent decides what to do with it, and the
    validator judges the report, not the workflow.
    """
    new_ids, changed_ids, baseline = _change_flags(mapped, snapshot)
    receipts, unjoined_receipts = _receipt_facts(collected, mapped)
    kev = _kev_facts(collected, mapped)
    unchecked = _ledger_components(mapped, receipts)
    unchecked_ids = {component.id for component in unchecked}
    if epoch_reset:
        # Today is the baseline: every ledger instance counts as verified
        # now; the weekly rotation restarts from today.
        now_text = datetime.now(timezone.utc).isoformat(timespec="seconds")
        verification = {
            component.id: {
                "version": component.version,
                "last_verified": now_text,
            }
            for component in unchecked
        }
    due, deferred = _due_unchecked(
        unchecked,
        verification,
        recency_days=_positive_int(config, "recency_days"),
        cap=_positive_int(config, "recency_cap"),
    )
    raw_by_id: dict[str, dict] = {}
    for raw in collected.inventory.get("components", []):
        if isinstance(raw, dict) and isinstance(raw.get("id"), str):
            raw_by_id[_slug(str(raw["id"]).replace(":", "-"))] = raw
    components: dict[str, dict] = {}
    attention: set[str] = set(standing_ids)
    exploited = _exploited_cves(collected)
    # Without the exploited list, no flaw can be set aside as unexploited.
    kev_read = not collected.checks.get("kev_unavailable")
    for component in mapped.inventory.components:
        entry = {
            "advisories": [],
            "receipt_status": "unchecked",
            "receipt_error": "",
            "kev": kev.get(component.id, []),
            "new": component.id in new_ids,
            "changed": component.id in changed_ids,
            "due": component.id in due,
            "image": None,
            "upstream": None,
        }
        raw = raw_by_id.get(component.id)
        if component.ecosystem == "container" and raw is not None:
            entry["image"] = _clean(raw.get("image"), 240) or None
            entry["upstream"] = _clean(raw.get("upstream"), 2000) or None
        receipt_capable = (
            component.ecosystem in ("PyPI", "npm", "OS")
            and component.id != "linux-kernel"
        )
        if receipt_capable:
            receipt = receipts.get(component.id)
            if receipt is None:
                entry["receipt_status"] = "error"
                entry["receipt_error"] = (
                    "collector receipt unavailable for this instance"
                )
            else:
                entry["receipt_status"] = receipt["status"]
                entry["advisories"] = []
                for row in receipt["advisories"]:
                    if advisory_ids(row["id"], row.get("flaw")) & exploited:
                        row = dict(row, exploited=True)
                    elif (
                        kev_read
                        # Distribution backlog only: a PyPI or npm record without
                        # a fix or rating can be malware.
                        and component.ecosystem == "OS"
                        and is_quiet(row, exploited)
                    ):
                        row = dict(row, quiet=True)
                    entry["advisories"].append(row)
                entry["receipt_error"] = receipt["error"]
                # Clean instances keep these too: closing an item needs them.
                if receipt.get("package"):
                    entry["package"] = receipt["package"]
                    entry["release"] = receipt["release"]
                    entry["version"] = component.version
        components[component.id] = entry
        if entry["receipt_status"] == "error" or (
            entry["receipt_status"] == "affected" and notable(entry)
        ):
            attention.add(component.id)
        if entry["kev"] or component.id in due:
            attention.add(component.id)
    payload = {
        "components": components,
        "attention": [
            component_id
            for component_id in mapped.inventory.component_ids()
            if component_id in attention
        ],
    }
    notes = {
        "baseline": baseline,
        "epoch_reset": epoch_reset,
        "deferred": deferred,
        "receipt_components": sum(
            1
            for entry in components.values()
            if entry["receipt_status"] in ("affected", "clean")
        ),
        "unjoined_receipts": len(unjoined_receipts),
        "ledger_ids": sorted(unchecked_ids),
        "unchecked_count": len(unchecked_ids),
        "due": sorted(due),
    }
    return payload, notes


def _load_verification(path: Path) -> tuple[dict[str, dict], bool]:
    """Load the verification ledger; (entries, epoch reset needed).

    The ledger carries the design epoch it was written under. A new epoch
    means "today is the baseline": the caller counts every ledger instance
    as verified today, so no history can spike a run.
    """
    if not path.exists():
        return {}, True
    data = _read_json(path, {})
    if not isinstance(data, dict):
        raise OrchestrateError("verification.json is invalid")
    if data.get("epoch") != CURRENT_EPOCH:
        return {}, True
    instances = data.get("instances")
    if not isinstance(instances, dict) or not instances:
        return {}, True
    for key, item in instances.items():
        if (
            not isinstance(key, str)
            or not key
            or not isinstance(item, dict)
            or not isinstance(item.get("version"), str)
            or not isinstance(item.get("last_verified"), str)
        ):
            raise OrchestrateError("verification.json is invalid")
    return instances, False


def _write_verification(
    path: Path, mapped: Mapped, entries: dict[str, dict]
) -> None:
    inventory_ids = set(mapped.inventory.component_ids())
    pruned = {
        key: {"version": value["version"], "last_verified": value["last_verified"]}
        for key, value in entries.items()
        if key in inventory_ids
    }
    # Never leave an empty ledger behind: an empty file must keep epoch-reset
    # semantics instead of reading as "everything never verified".
    if not pruned:
        if path.exists():
            path.unlink()
        return
    _atomic_json(path, {"epoch": CURRENT_EPOCH, "instances": pruned})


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


def _review_signatures(inventory: Inventory, facts: dict) -> dict[str, str]:
    """Compare actual evidence, excluding scheduling flags and receipt order."""
    signatures = {}
    for component in inventory.components:
        entry = facts["components"][component.id]
        if entry["receipt_status"] not in {"affected", "unchecked", "clean"}:
            continue
        evidence = [
            component.model_dump(),
            entry["receipt_status"],
            entry.get("image"),
            entry.get("upstream"),
        ]
        for field in ("advisories", "kev"):
            evidence.append(
                sorted(json.dumps(row, sort_keys=True) for row in entry[field])
            )
        signatures[component.id] = hashlib.sha256(
            json.dumps(evidence, sort_keys=True).encode()
        ).hexdigest()
    return signatures


def _restore_signatures(state: Path, standing: dict) -> None:
    """Bootstrap old snapshots only from the report that actually checked them."""
    pending = {}
    for item in standing.values():
        if "review_signature" not in item:
            pending.setdefault(item["last_checked"], []).append(item)
    if not pending:
        return
    for path in sorted((state / "reports").glob("*.json"), reverse=True):
        if not REPORT_STAMP.fullmatch(path.name):
            continue
        try:
            checked = _read_json(path, {})["checked_at"]
            if checked not in pending:
                continue
            root = state / "runs" / path.stem
            signatures = _review_signatures(
                load_inventory(root / "inventory.json"),
                _read_json(root / "facts.json", {}),
            )
        except (InventoryError, OrchestrateError, KeyError, TypeError, AttributeError):
            continue  # Missing history means a fresh review.
        for item in pending.pop(checked):
            item["review_signature"] = signatures.get(item["component_id"])
        if not pending:
            break


def _review_scope(inventory: Inventory, facts: dict, standing: dict, signatures: dict):
    """Only skip an instance when all its open findings have unchanged evidence."""
    skip = {item["component_id"] for item in standing.values()}
    for item in standing.values():
        cid = item["component_id"]
        entry = facts["components"].get(cid)
        if (
            not entry
            or entry["new"]
            or entry["changed"]
            or entry["due"]
            or not signatures.get(cid)
            or item.get("review_signature") != signatures[cid]
            or item["installed_version"] in {"unknown", "not stated"}
            or inventory.get_component(cid).version != item["installed_version"]
        ):
            skip.discard(cid)
    components = dict(facts["components"])
    for cid in skip:
        components[cid] = dict(
            components[cid], receipt_status="carried", advisories=[], kev=[]
        )
    scoped = dict(
        facts,
        components=components,
        attention=[cid for cid in facts["attention"] if cid not in skip],
    )
    return scoped, skip


def _standing_snapshot(
    finding,
    mapped: Mapped,
    checked_at: str,
    first_seen: str,
) -> dict:
    return {
        "component_id": finding.component_id,
        "ecosystem": getattr(
            mapped.inventory.get_component(finding.component_id), "ecosystem", None
        ),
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
            # An older item without identifiers is adopted by its title.
            if ids_by_key[stored_key] & identifiers or (
                not ids_by_key[stored_key]
                and item["title"].strip().casefold() == finding.title.strip().casefold()
            ):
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
    inventory_ids: set[str],
    resolutions: dict[str, str],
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
        # Journal.resolutions already verified the cited search or fetch for this item.
        if component_id in inventory_ids and key in resolutions:
            resolved.append(
                {
                    **item,
                    "resolution": resolutions[key],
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


@dataclass(frozen=True)
class Urgency:
    """What today's collection says about how pressing a finding is."""

    installable: frozenset = frozenset()
    exploited_cves: frozenset = frozenset()

    def exploited(self, advisory: str | None, reported: str | None) -> str:
        cited = re.findall(r"CVE-\d{4}-\d+", advisory or "", re.IGNORECASE)
        if any(cve.upper() in self.exploited_cves for cve in cited):
            return "yes"
        return reported or "unknown"


def _exploited_cves(collected: Collected) -> set[str]:
    """Every CVE on CISA's list, not only those matched to a product name."""
    checks = collected.checks
    found = [
        item.get("cveID")
        for item in checks.get("kev_candidates", [])
        if isinstance(item, dict)
    ] + list(checks.get("kev_ids", []))
    return {_clean(value, 40).upper() for value in found if value}


def _urgency(collected: Collected) -> Urgency:
    """Waiting updates per host package, and CVEs on CISA's exploited list.

    Updates come from each host's local apt cache. Container libraries never
    count as installable: that needs a newer image, which apt cannot tell.
    """
    source = collected.inventory
    hosts = [source.get("host", {})] + [
        item.get("host", {})
        for item in source.get("remote_hosts", [])
        if isinstance(item, dict)
    ]
    installable = set()
    for position, host in enumerate(hosts):
        if not isinstance(host, dict):
            continue
        alias = _clean(host.get("alias"), 60) or "host"
        for update in host.get("pending_updates_from_local_cache", []):
            if not isinstance(update, dict):
                continue
            name = _clean(update.get("name"), 120).split(":")[0]
            if not name:
                continue
            installable.add(_slug(f"{alias}-{name}"))
            # The running kernel is the first host's, under its own id.
            if position == 0 and name.startswith("linux-image"):
                installable.add("linux-kernel")
    return Urgency(frozenset(installable), frozenset(_exploited_cves(collected)))


def _dashboard_priority(
    severity: str, status: str, exploited: str | None = None, installable: bool = False
) -> str:
    """act_now: confirmed and exploited, critical, or high with a waiting update."""
    if status == "confirmed" and (
        exploited == "yes"
        or severity == "critical"
        or (severity == "high" and installable)
    ):
        return "act_now"
    if severity == "critical" or (status == "confirmed" and severity in {"high", "medium"}) or (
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
    urgency: Urgency,
) -> dict:
    exploited = urgency.exploited(advisory, exploited)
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
        "priority": _dashboard_priority(
            severity, status, exploited, component_id in urgency.installable
        ),
        "status": _dashboard_status(status),
        "exploited": exploited,
        "confidence": _dashboard_confidence(status, confidence),
        "sources": [str(source) for source in sources],
    }


def _archive_finding(finding, mapped: Mapped, urgency: Urgency) -> dict:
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
        urgency=urgency,
    )


def _archive_standing(item: dict, urgency: Urgency) -> dict:
    return _dashboard_finding(
        component_id=item["component_id"],
        title=item["title"],
        severity=item["severity"],
        status=item["status"],
        impact=item.get("impact") or "Previously reported finding.",
        recommendation=item.get("recommendation")
        or "Verify remediation independently.",
        sources=item.get("sources", []),
        advisory=item.get("advisory"),
        installed_version=item.get("installed_version"),
        affected_versions=item.get("affected_versions"),
        fixed_version=item.get("fixed_version"),
        exploited=item.get("exploited"),
        confidence=item.get("confidence"),
        urgency=urgency,
    )


def _archive_resolved(item: dict, urgency: Urgency) -> dict:
    return {
        **_archive_standing(item, urgency),
        "resolution": item["resolution"],
        "resolved_at": item["resolved_at"],
    }


def _finding_priority(finding, urgency: Urgency) -> str:
    advisory = finding.advisory or _first_advisory(finding.title)
    return _dashboard_priority(
        finding.severity,
        finding.status,
        urgency.exploited(advisory, finding.exploited),
        finding.component_id in urgency.installable,
    )


def _urgent(findings: list, urgency: Urgency) -> bool:
    return any(
        finding.severity == "critical"
        or _finding_priority(finding, urgency) == "act_now"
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
    followups: list[str] | None = None,
) -> str:
    resolved = list(resolved or [])
    lines = [
        f"{len(alerts)} new/changed findings; {len(resolved)} resolved. "
        f"Full report: {latest_path}"
    ]
    lines += [_clean(line, 160) for line in followups or []]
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
    # events.jsonl is written straight into the state run dir by the runner
    # (--events-log); copying it onto itself would raise SameFileError.
    for name in (RESEARCH_FILE, "runner.log"):
        source = staging / name
        if source.exists():
            shutil.copy2(source, run_dir / name)


def _research_repair_message(error: OrchestrateError, research_path: Path, facts: dict) -> str:
    detail = str(error).removeprefix("Report validation failed: ")
    message = (
        f"Your research submission was rejected: {detail}\n"
        f"Correct only the affected records in {RESEARCH_FILE}. "
        "Read only the cited lines if needed, or add records for missing coverage. "
        "Preserve the other lines and keep one JSON object per line."
    )
    line_numbers = list(dict.fromkeys(re.findall(r"\bresearch line (\d+)\b", detail)))[:3]
    if not line_numbers:
        return message

    lines = research_path.read_text(encoding="utf-8", errors="replace").split("\n")
    receipts: dict[str, list[str]] = {}
    excerpts = []
    for number in line_numbers:
        index = int(number) - 1
        if 0 <= index < len(lines):
            line = lines[index]
            excerpt = json.dumps(line[:1200], ensure_ascii=False)
            suffix = " (truncated)" if len(line) > 1200 else ""
            excerpts.append(f"Line {number}: {excerpt}{suffix}")
            try:
                record = json.loads(line)
            except ValueError:
                record = None
            component_id = record.get("component_id") if isinstance(record, dict) else None
            if isinstance(component_id, str) and component_id not in receipts:
                component = facts.get("components", {}).get(component_id) or {}
                urls: list[str] = []
                for advisory in component.get("advisories") or []:
                    url = advisory.get("url") if isinstance(advisory, dict) else None
                    if isinstance(url, str) and url not in urls:
                        urls.append(url)
                receipts[component_id] = urls[:6]
    receipt_lines = [
        f"Receipt URLs for {component_id} (copy verbatim, never construct URLs): "
        f"{json.dumps(urls)}"
        for component_id, urls in receipts.items()
        if urls
    ]
    return "\n".join([message, *excerpts, *receipt_lines])


def _archive(
    checked_at: str,
    collected: Collected,
    mapped: Mapped,
    validated: Validated,
    coverage: dict,
    runner_summary: dict,
    alerts: list,
    resolved: list[dict],
    new_branches: list[dict],
    notification: dict,
    limitations: list[str],
) -> dict:
    report = validated.report
    aliases = _remote_aliases(collected.inventory)
    urgency = _urgency(collected)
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
        "limitations": _unique([*limitations, *report.limitations]),
        "findings": [
            _archive_finding(finding, mapped, urgency) for finding in report.findings
        ],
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
        "coverage": {
            "receipt_components": coverage["receipt_components"],
            "unchecked_components": coverage["unchecked_components"],
            "attention": coverage["attention"],
            "due_components": coverage["due_components"],
            "receipt_status": coverage["receipt_status"],
            "full_component_count": coverage["full_component_count"],
        },
        "alerts": [
            {
                "component_id": finding.component_id,
                "title": finding.title,
                "severity": finding.severity,
                "status": finding.status,
                "priority": _finding_priority(finding, urgency),
                "sources": [str(url) for url in finding.sources],
                "fingerprint": _fingerprint(finding),
            }
            for finding in alerts
        ],
        "notification": notification,
    }
    if resolved:
        payload["resolved_findings"] = [
            _archive_resolved(item, urgency) for item in resolved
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


def _standing_summary(archive: dict, open_count: int, unresolved: int) -> str:
    """Publish reconciled outcomes. The original model summary stays in run/report.json."""
    resolved = archive.get("resolved_findings", [])
    alerts = archive["alerts"]
    parts = [
        f"{len(alerts)} new or changed, {len(resolved)} resolved, {open_count} still open."
    ]
    if unresolved:
        parts.append(f"Open findings awaiting verification: {unresolved}.")
    if resolved:
        labels = [
            f"{item['component']} ({_md(item['advisory'], 80)})"
            for item in resolved[:5]
        ]
        parts.append("Verified fixes or exclusions for " + ", ".join(labels) + ".")
    priorities = ("act_now", "update_soon", "monitor")
    ranked = sorted(
        alerts,
        key=lambda a: priorities.index(a["priority"]),
    )
    for alert in ranked[:3]:
        parts.append(f"{alert['component_id']} — {_md(alert['title'], 180)}")
    return "\n".join(parts)


def _markdown_updates(updates: list[dict]) -> list[str]:
    if not updates:
        return []
    lines = [f"## Updates that fix listed flaws ({len(updates)})", ""]
    for update in updates:
        if update["release"] in ("PyPI", "npm"):
            state = "inside a container; needs a newer image"
        elif update["update_waiting"]:
            state = "an update is waiting"
        else:
            state = "not in the host's package list yet"
        lines.append(
            f"- {_md(update['package'], 80)} {_md(update['version'], 60)} "
            f"({_md(update['release'], 30)}): {update['flaws']} flaw(s), fixed in "
            f"{_md(', '.join(update['fixed_versions']), 120)}; on "
            f"{_md(', '.join(update['instances']), 300)}; {state}."
        )
    return [*lines, ""]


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
        *_markdown_updates(archive.get("package_updates", [])),
        f"## Findings ({len(findings)})",
    ]
    if not ordered:
        lines.append("No new actionable findings reported. See limitations for outstanding checks.")
    for finding in ordered:
        sources = [_md_url(url) for url in finding["sources"]]
        lines += [
            "",
            f"### {finding['priority'].upper()} / {finding['status']}: "
            f"{_md(finding['component'], 400)} — {_md(finding['title'], 200)}",
            "",
            "Advisory: " + _md(finding["advisory"], 150),
            "",
            "Installed: " + _md(finding["installed_version"], 120)
            + "; affected: " + _md(finding["affected_versions"], 200)
            + "; fixed: " + _md(finding["fixed_version"], 120),
            "",
            # A merged entry carries the text of each component.
            "Reason: " + _md(finding["reason"], 3000 if "components" in finding else 1000),
            "",
            "Action: " + _md(finding["action"], 3000 if "components" in finding else 1000),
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
                "Resolution: " + _md(finding["resolution"], 1000),
                "",
                "Resolved at: " + _md(finding["resolved_at"], 40),
            ]

    coverage = archive["coverage"]
    lines += [
        "",
        "## Coverage",
        "",
        f"Agent-searched components: {len(archive['checked_components'])}; "
        f"advisory receipts: {coverage['receipt_components']}; "
        f"no structured advisory source: {coverage['unchecked_components']}; "
        f"inventory components: {coverage['full_component_count']}.",
        f"Attention this run: {len(coverage['attention'])} "
        f"instance(s); recency-due: {len(coverage['due_components'])}.",
        f"Search attempts: {archive['evidence']['searches_attempted']}; "
        f"successful: {archive['evidence']['searches_successful']}; "
        f"evidence entries: {archive['evidence']['evidence_entries']}; "
        f"derived evidence ids: {archive['evidence']['derived_evidence_ids']}; "
        f"unattributed searches: {archive['evidence']['unattributed_searches']}.",
    ]
    if archive["checked_components"]:
        lines += [
            "",
            "Agent-searched: " + ", ".join(archive["checked_components"]),
        ]
    if coverage["attention"]:
        lines += [
            "",
            "Attention: " + ", ".join(coverage["attention"]),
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


def _salvage(staging, run_dir, events, inventory, facts, validator, cause):
    """A partial report from what the review had saved when time ran out."""
    try:
        # The runner is killed at its deadline and may leave half an event.
        data = events.read_bytes()
        if data and not data.endswith(b"\n"):
            events.write_bytes(data[: data.rfind(b"\n") + 1])
        journal = Journal(staging, events.parent, time.time())
        journal.close_partial()
        _copy_runner_artifacts(run_dir, staging)
        validated = validator(run_dir / RESEARCH_FILE, inventory, events, facts=facts)
    except Exception as error:  # noqa: BLE001 - the time limit stays the failure
        raise OrchestrateError(f"{cause}; no partial report: {error}") from error
    return journal, replace(validated, incomplete=True)


def review_run(config, staging, run_dir, facts, standing, runner, validator):
    """Run the same evidence checks in isolated evaluation and production."""
    inventory = run_dir / "inventory.json"
    events = run_dir / "events.jsonl"
    staged_facts = json.loads(json.dumps(facts))
    staged_standing = [dict(item) for item in standing]
    for item in staged_standing:
        item.pop("review_signature", None)
    annotate(staged_facts, staged_standing)
    _atomic_json(staging / "facts.json", staged_facts)
    _atomic_json(staging / "standing.json", staged_standing)
    # The model reads a capped copy; the checks keep the full facts.
    view = model_facts(staged_facts, staged_standing)
    _atomic_json(staging / "model-facts.json", view)
    _atomic_json(run_dir / "model-facts.json", view)
    shutil.copyfile(inventory, staging / "inventory.json")
    validated = session = None
    attempt = 0
    started = time.time()
    try:
        session = runner(
            config,
            staging / "inventory.json",
            staging,
            events_log=events,
            standing_path=staging / "standing.json",
            facts_path=staging / "model-facts.json",
        )
        try:
            summary = session.summary
            for attempt in range(MAX_REPAIR_ROUNDS + 1):
                _copy_runner_artifacts(run_dir, staging)
                try:
                    validated = validator(
                        run_dir / RESEARCH_FILE, inventory, events, facts=facts
                    )
                    break
                except OrchestrateError as error:
                    if attempt == MAX_REPAIR_ROUNDS or not isinstance(
                        error.__cause__, (ReportInputError, ReportValidationError)
                    ):
                        raise
                    message = (
                        f"Review rejected: {error}. Use review_status, correct records with tools and finish_review."
                        if getattr(session, "journal", None)
                        else _research_repair_message(error, run_dir / RESEARCH_FILE, facts)
                    )
                    summary = session.repair(message)
        finally:
            session.close()
    except RunnerDeadline as error:
        # A review that passed and then overran on the way out still counts.
        if validated is None:
            journal, validated = _salvage(
                staging, run_dir, events, inventory, facts, validator, error
            )
            session, summary = journal, getattr(session, "summary", None) or {
                "elapsed_ms": int((time.time() - started) * 1000)
            }
    finally:
        _copy_runner_artifacts(run_dir, staging)
    resolutions = (
        session.resolutions(events, load_inventory(inventory))
        if hasattr(session, "resolutions") else {}
    )
    _atomic_json(run_dir / "report.json", validated.report.model_dump(mode="json"))
    return validated, summary, resolutions, attempt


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
        standing_ids = {
            item["component_id"]
            for item in stored_standing.values()
            if item["component_id"] in set(mapped.inventory.component_ids())
        }

        verification_path = state / "verification.json"
        verification, epoch_reset = _load_verification(verification_path)
        facts, facts_notes = _build_facts(
            collected,
            mapped,
            snapshot,
            standing_ids,
            verification,
            epoch_reset,
            config,
        )
        _restore_signatures(state, stored_standing)
        # Settle what inventory and lookups already answer before the review,
        # so the agent only sees open questions.
        fetch_records = getattr(collector, "closure_records", None)
        wanted = closure_ids(stored_standing, mapped.inventory, facts)
        records = fetch_records(wanted) if fetch_records and wanted else {}
        stored_standing, pruned = prune(
            stored_standing,
            mapped.inventory,
            facts,
            _host_aliases(collected.inventory),
            _hosts_complete(collected, mapped),
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
            records,
        )
        signatures = _review_signatures(mapped.inventory, facts)
        scoped, skipped = _review_scope(mapped.inventory, facts, stored_standing, signatures)
        pending = [
            item for item in stored_standing.values() if item["component_id"] not in skipped
        ]
        if skipped:
            _atomic_json(run_dir / "collected-facts.json", facts)
        _atomic_json(run_dir / "facts.json", scoped)
        if epoch_reset and send_notifications:
            # Seed the ledger at the new epoch before the runner starts: a
            # failed live run must not re-reset with a later date and lose
            # today's baseline. Manual runs never write state.
            now_text = datetime.now(timezone.utc).isoformat(timespec="seconds")
            for component_id in facts_notes["ledger_ids"]:
                component = mapped.inventory.get_component(component_id)
                if component is None:
                    continue
                verification[component_id] = {
                    "version": component.version,
                    "last_verified": now_text,
                }
            _write_verification(verification_path, mapped, verification)

        # Stage the inputs for the runner's per-file permissions; the state
        # run dir keeps the archive copies.
        # The events log stays in state for the orchestrator.
        staging = RUNNER_DIR / ".state" / "runs" / stamp
        staging.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            validated, summary, resolutions, repairs = review_run(
                config, staging, run_dir, scoped, pending, runner, validator
            )
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        limitations = list(mapped.limitations)
        if validated.incomplete:
            limitations.append(
                "The review ran out of time, so this report is incomplete. "
                "Open items it did not reach are unchanged."
            )
        if not facts_notes["baseline"]:
            limitations.append(
                "No committed inventory baseline (first run of a design "
                "epoch); new/changed flags were unavailable this run."
            )
        if collected.dependabot_gap:
            limitations.append(
                _public_text(
                    collected.dependabot_gap,
                    _remote_aliases(collected.inventory),
                )
            )
        if facts_notes["epoch_reset"]:
            limitations.append(
                "State epoch reset this run (design change): today is the "
                "baseline - no new/changed history, and the weekly "
                "rotation counts from today."
            )
        if facts_notes["deferred"]:
            limitations.append(
                f"{facts_notes['deferred']} ledger instances are due for "
                "research but deferred by the per-run recency cap; they "
                "return on the rotation as the cap recycles over the "
                "following runs."
            )
        quiet = {
            row.get("flaw", row["id"])
            for entry in facts["components"].values()
            for row in entry.get("advisories") or []
            if row.get("quiet")
        }
        if quiet:
            limitations.append(
                f"{len(quiet)} listed distribution flaws have no fix yet, are not on the "
                "exploited list and are not rated high by the distribution (severity "
                "scores are not read); they are not reported as findings."
            )
        if facts_notes["unjoined_receipts"]:
            # By construction every receipt row joins an instance; a
            # non-empty count means the cap dropped an instance or the
            # collector and mapper disagree - disclosed, never silent.
            limitations.append(
                f"{facts_notes['unjoined_receipts']} collector receipt rows "
                "carrying advisories have no inventory instance "
                "(component cap or collector/mapper disagreement)"
            )
        limitations.append(
            f"Advisory receipts cover {facts_notes['receipt_components']} of "
            f"{len(mapped.inventory.components)} inventory instances; "
            f"{facts_notes['unchecked_count']} instances have no structured "
            "advisory source or an upstream build outside the distro "
            "archive, and rely on news triage, KEV matching, and recency "
            "checks."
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
            set(mapped.inventory.component_ids()),
            resolutions,
        )
        reported = {_finding_key(finding) for finding in validated.report.findings}
        resolved = [
            item for item in pruned if _snapshot_key(item) not in reported
        ] + resolved
        carried = set(stored_standing).intersection(standing_next) - set(matches.values())
        for finding in validated.report.findings:
            # A cut-off review may have got through only part of an instance,
            # so it stays due. None, not absent: absent would be restored.
            standing_next[_finding_key(finding)]["review_signature"] = (
                None if validated.incomplete else signatures.get(finding.component_id)
            )
        unchanged = [
            stored_standing[key]
            for key in sorted(carried)
            if stored_standing[key]["component_id"] in skipped
        ]
        # Open, reviewed or due today, but not reported: still shown.
        unconfirmed = [
            stored_standing[key]
            for key in sorted(carried - reported)
            if stored_standing[key]["component_id"] not in skipped
        ]
        unresolved = len(unconfirmed)
        if unresolved:
            limitations.append(
                f"{unresolved} prior findings remain open without a verified disposition."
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
            "urgent": _urgent(alerts, _urgency(collected)),
        }
        coverage = {
            "receipt_components": facts_notes["receipt_components"],
            "unchecked_components": facts_notes["unchecked_count"],
            "attention": list(scoped["attention"]),
            "due_components": facts_notes["due"],
            "receipt_status": {
                component_id: entry["receipt_status"]
                for component_id, entry in facts["components"].items()
            },
            "full_component_count": len(mapped.inventory.components),
        }
        archive = _archive(
            checked_at,
            collected,
            mapped,
            validated,
            coverage,
            summary,
            alerts,
            resolved,
            new_branches,
            notification,
            limitations,
        )
        if stored_standing or pruned:
            archive["summary"] = _standing_summary(archive, len(standing_next), unresolved)
            if unresolved and archive["assessment"] == "no_actionable_findings" and not unchanged:
                archive["assessment"] = "inconclusive"
        if validated.incomplete:
            archive["summary"] = "Incomplete, the review ran out of time. " + archive["summary"]
        if unchanged:
            if archive["assessment"] == "no_actionable_findings":
                archive["assessment"] = "actionable_findings"
            for item in unchanged:
                prior = _archive_standing(item, _urgency(collected))
                prior["last_checked"] = item["last_checked"]
                prior["reason"] = f"Carried forward from {item['last_checked']}. " + prior["reason"]
                archive["findings"].append(prior)
        for item in unconfirmed:
            prior = _archive_standing(item, _urgency(collected))
            prior["last_checked"] = item["last_checked"]
            prior["title"] += NOT_RECHECKED
            prior["reason"] = (
                f"Still open, but the last review did not confirm it; last confirmed "
                f"{item['last_checked']}. " + prior["reason"]
            )
            archive["findings"].append(prior)
        archive["findings"] = merge_findings(archive["findings"])
        urgency = _urgency(collected)
        updates = package_updates(facts, urgency.installable)
        archive["package_updates"] = updates
        fixes_path = state / "fixes_notified.json"
        act_now_path = state / "act_now_notified.json"
        stored_fixes = _load_issue_keys(fixes_path)
        current_fixes = fix_keys(facts, stored_fixes)
        new_fixes = current_fixes - stored_fixes
        act_now = {
            key: item
            for key, item in standing_next.items()
            if _archive_standing(item, urgency)["priority"] == "act_now"
        }
        told = _load_issue_keys(act_now_path)
        told = {standing_key_map.get(key, key) for key in told}
        # A finding cited differently today is still the item already told.
        for index, finding in enumerate(validated.report.findings):
            if told & {matches.get(index), *absorbed.get(index, [])}:
                told.add(_finding_key(finding))
        already = told | {_finding_key(finding) for finding in alerts}
        newly_urgent = [act_now[key] for key in sorted(set(act_now) - already)]
        notices = urgent_notices(newly_urgent) + fix_notices(updates, new_fixes)
        if validated.incomplete:
            notices.insert(0, "The review ran out of time: this report is incomplete.")
        notification["new_fixes"] = len(new_fixes)
        notification["newly_urgent"] = len(newly_urgent)
        notification["urgent"] = notification["urgent"] or bool(newly_urgent)
        reports = state / "reports"
        reports.mkdir(mode=0o700, parents=True, exist_ok=True)
        _atomic_json(reports / (stamp + ".json"), archive)
        rendered = _markdown(archive)
        _atomic_text(reports / (stamp + ".md"), rendered)
        _atomic_json(state / "latest.json", archive)
        _atomic_text(state / "latest.md", rendered)

        if send_notifications:
            if alerts or new_branches or new_issue_labels or resolved or notices:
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
                    notices,
                )
                try:
                    notifier(config, body, notification["urgent"])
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
            for key in carried:
                if key in stored_notified:
                    delivered_notified[key] = stored_notified[key]
            _atomic_json(notified_path, delivered_notified)
            _atomic_json(fixes_path, sorted(current_fixes))
            # Kept while the item is open: missing data can lower it for a day.
            _atomic_json(act_now_path, sorted(set(act_now) | (told & set(standing_next))))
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
            # After a cut-off review, today's changes are still changes tomorrow.
            if not validated.incomplete:
                _atomic_json(
                    snapshot_path,
                    {
                        "epoch": CURRENT_EPOCH,
                        "inventory": mapped.inventory.model_dump(mode="json"),
                    },
                )
            verification_next = dict(verification)
            # Evidence over self-report: only components with a successful,
            # attributed search advance the rotation - checked_component_ids
            # alone is the agent's claim about its own workflow.
            searched = set() if validated.incomplete else set(validated.searched_component_ids)
            for component_id in (
                set(validated.report.checked_component_ids) & searched
            ):
                component = mapped.inventory.get_component(component_id)
                if component is None or component.id not in set(
                    facts_notes["ledger_ids"]
                ):
                    continue
                verification_next[component_id] = {
                    "version": component.version,
                    "last_verified": checked_at,
                }
            _write_verification(verification_path, mapped, verification_next)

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
            or validated.incomplete
        )
        if validated.incomplete:
            print("The review ran out of time; the report holds what it had saved.")
        print(f"Report: {reports / (stamp + '.md')}")
        print(
            f"Findings: {len(archive['findings'])}; carried: {len(unchanged)}; "
            f"standing: {len(standing_next)}; resolved: {len(resolved)}; "
            f"new/changed alerts: {len(alerts)}; "
            f"research: {len(scoped['attention'])}; "
            f"receipts: {facts_notes['receipt_components']}/{len(mapped.inventory.components)}; "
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
        signal.alarm(_positive_int(config, "deadline_seconds") + 900)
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
