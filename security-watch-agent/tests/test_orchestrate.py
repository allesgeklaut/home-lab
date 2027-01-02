from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from security_watch import orchestrate
from security_watch.models import Inventory, InventoryComponent, SecurityReport
from security_watch.validation import ReportValidationError

from .helpers import URL1, URL2, report, report_payload

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "collected_inventory.json"
DASHBOARD_REPORT = Path("/opt/stacks/dashboard/app/security_report.py")


def dashboard_module():
    assert DASHBOARD_REPORT.exists(), (
        "dashboard security_report.py is missing; compatibility is fail-closed"
    )
    spec = importlib.util.spec_from_file_location(
        "security_watch_dashboard_contract", DASHBOARD_REPORT
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

CLEAN_INVENTORY = {
    "collected_at": "2026-11-30T06:00:00+00:00",
    "host": {
        "alias": "main",
        "packages": [{"name": "openssl", "version": "3.0.13"}],
    },
    "components": [
        {
            "id": "web-app",
            "image": "ghcr.io/acme/web-app:2.4.1",
            "state": "running",
            "version": "2.4.1",
            "version_source": "image tag (may not be application version)",
            "exposure": "internal only",
        }
    ],
    "packages": [
        {
            "component": "web-app",
            "ecosystem": "PyPI",
            "name": "cryptography",
            "version": "48.0.1",
        }
    ],
    "package_probes": [],
    "coverage_gaps": [],
    "collection_errors": [],
    "remote_hosts": [],
}


def config(tmp_path: Path, **overrides) -> dict:
    value = {
        "host_alias": "main",
        "remote_hosts_file": str(tmp_path / "hosts.json"),
        "exposure": {},
        "host_packages": [],
        "host_package_prefixes": ["linux-image"],
        "python_containers": [],
        "state_dir": str(tmp_path / "state"),
        "retention_days": 30,
        "ntfy_url": "http://127.0.0.1:1/topic",
        "ntfy_token_file": str(tmp_path / "token"),
        "deadline_seconds": 5,
        "max_components": 50,
        "recency_days": 7,
        "recency_cap": 8,
        "news_queries": ["recent CVE advisories", "supply chain attack"],
    }
    value.update(overrides)
    return value


def collected(inventory: dict | None = None, checks: dict | None = None, **kwargs) -> orchestrate.Collected:
    return orchestrate.Collected(
        json.loads(json.dumps(inventory if inventory is not None else CLEAN_INVENTORY)),
        json.loads(json.dumps(checks if checks is not None else {"errors": []})),
        kwargs.get("dependabot", []),
        kwargs.get("gap"),
    )


def fake_collector(
    inventory: dict | None = None,
    checks: dict | None = None,
    dependabot: list | None = None,
    gap: str | None = None,
):
    state = {"notify": []}

    def notify(cfg, body, urgent=False):
        state["notify"].append({"body": body, "urgent": urgent})

    module = SimpleNamespace(
        collect_inventory=lambda cfg: json.loads(
            json.dumps(inventory if inventory is not None else CLEAN_INVENTORY)
        ),
        advisory_checks=lambda inv: json.loads(
            json.dumps(checks if checks is not None else {"errors": []})
        ),
        collect_dependabot=lambda: (list(dependabot or []), gap),
        notify=notify,
    )
    return module, state


class FakeRunnerSession:
    """Turn-protocol fake: records repair messages, returns summaries."""

    def __init__(self, summary: dict, messages: list) -> None:
        self.summary = summary
        self.messages = messages

    def repair(self, message: str) -> dict:
        self.messages.append(message)
        return self.summary

    def close(self) -> None:
        pass


def fake_runner(calls: list | None = None, summary: dict | None = None):
    calls = calls if calls is not None else []
    messages: list = []

    def runner(cfg, inventory_path: Path, run_dir: Path, **kwargs):
        calls.append((inventory_path, run_dir, kwargs))
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / orchestrate.RESEARCH_FILE).write_text("{}\n")
        kwargs["events_log"].write_text("")
        return FakeRunnerSession(
            summary or {
                "ok": True,
                "searches": 2,
                "research": str(run_dir / orchestrate.RESEARCH_FILE),
                "session": "ses_test",
                "elapsed_ms": 10,
            },
            messages,
        )

    runner.messages = messages
    return runner


def fake_validator(
    value: SecurityReport | None = None,
    degraded: list | None = None,
    calls: list | None = None,
    failures: list | None = None,
):
    calls = calls if calls is not None else []
    value = value or report()
    degraded = list(degraded or [])
    failures = list(failures or [])

    def validator(
        report_path: Path,
        inventory_path: Path,
        events_path: Path,
        mandated_queries: list[str] | None = None,
        *,
        facts: dict | None = None,
    ) -> orchestrate.Validated:
        calls.append((report_path, inventory_path, events_path, mandated_queries, facts))
        if failures:
            # Production wraps report-content rejections as OrchestrateError
            # chained from ReportValidationError; the repair loop only
            # repairs those.
            message = failures.pop(0)
            raise orchestrate.OrchestrateError(
                message
            ) from orchestrate.ReportValidationError(message)
        return orchestrate.Validated(
            report=value,
            searches_attempted=2,
            searches_successful=2,
            evidence_entries=2,
            derived_evidence_ids=2,
            unattributed_searches=0,
            degraded=degraded,
            searched_component_ids=["web-app"],
        )

    return validator


def finding_report(**overrides) -> SecurityReport:
    payload = report_payload()
    payload["findings"][0].update(overrides)
    return SecurityReport.model_validate(payload)


def run_once(
    tmp_path: Path,
    *,
    notify: bool = False,
    inventory: dict | None = None,
    checks: dict | None = None,
    dependabot: list | None = None,
    gap: str | None = None,
    value: SecurityReport | None = None,
    degraded: list | None = None,
    failures: list | None = None,
    notifier=None,
    resolutions=None,
):
    cfg = config(tmp_path)
    collector, state = fake_collector(inventory, checks, dependabot, gap)
    base_runner = fake_runner()

    def runner(*args, **kwargs):
        session = base_runner(*args, **kwargs)
        session.resolutions = lambda *_: resolutions or {}
        return session

    validator = fake_validator(value, degraded, failures=failures)
    code = orchestrate.run(
        cfg,
        notify,
        collector=collector,
        runner=runner,
        validator=validator,
        notifier=notifier or collector.notify,
    )
    return code, cfg, state


def test_config_ports_collection_values() -> None:
    cfg = orchestrate.load_config(orchestrate.DEFAULT_CONFIG)
    assert cfg["host_alias"] == "main"
    assert cfg["state_dir"] == "~/.local/state/security-watch"
    assert cfg["max_components"] == 200
    assert cfg["deadline_seconds"] > 0
    assert "news_queries" not in cfg
    assert "ntfy_token_file" in cfg


def test_map_inventory_containers_packages_and_os_packages(tmp_path: Path) -> None:
    source = json.loads(FIXTURE.read_text())
    mapped = orchestrate.map_inventory(collected(source), config(tmp_path))
    components = {component.id: component for component in mapped.inventory.components}

    # One instance per real thing: remote containers and every host's
    # packages are scoped by their owner, never merged.
    assert list(components)[:4] == [
        "web-app",
        "worker",
        "edge-remote-app",
        "local-tool",
    ]
    assert components["web-app"].ecosystem == "container"
    assert components["web-app"].notes == "Cloudflare Access; single user"
    assert components["edge-remote-app"].name == "remote-app"
    assert components["local-tool"].name == "local-tool"
    assert "unknown-app" not in components
    assert "stopped-app" not in components
    # Two containers running the same package are two instances.
    assert components["web-app-cryptography"].version == "48.0.1"
    assert components["worker-cryptography"].version == "50.0.0"
    assert components["web-app-cryptography"].ecosystem == "PyPI"
    assert components["web-app-fastapi"].version == "0.136.3"
    assert components["worker-left-pad"].ecosystem == "npm"
    assert components["main-openssl"].ecosystem == "OS"
    assert components["main-libc6"].version == "2.39-0ubuntu8.12"
    # Every host keeps its own package instances.
    assert components["edge-openssh-server"].version == "9.2p1-2"
    assert components["linux-kernel"].version == "7.2.15-76070215-generic"
    for component in components.values():
        assert re.fullmatch(r"^[a-z][a-z0-9._-]{1,63}$", component.id)

    serialized = json.dumps(mapped.inventory.model_dump())
    assert "stale-host" not in serialized
    assert "/home/" not in serialized
    assert mapped.inventory.environment == "homelab"
    assert any("SSH inventory failed" in item for item in mapped.limitations)
    assert any("Custom application dependencies" in item for item in mapped.limitations)


def test_map_inventory_caps_after_containers_and_packages(tmp_path: Path) -> None:
    source = json.loads(FIXTURE.read_text())
    mapped = orchestrate.map_inventory(
        collected(source), config(tmp_path, max_components=6)
    )
    ids = [component.id for component in mapped.inventory.components]

    assert ids == [
        "web-app",
        "worker",
        "edge-remote-app",
        "local-tool",
        "web-app-cryptography",
        "worker-cryptography",
    ]
    assert any("capped at 6" in item for item in mapped.limitations)
    assert any("capped at 6" in item for item in mapped.issues)
    assert "worker-left-pad" not in ids
    assert not any(component_id.startswith("os-") for component_id in ids)


def test_map_inventory_requires_at_least_one_component(tmp_path: Path) -> None:
    with pytest.raises(orchestrate.OrchestrateError):
        orchestrate.map_inventory(
            collected({"components": [], "host": {"packages": []}, "packages": []}),
            config(tmp_path),
        )


def test_collect_uses_collector_functions_with_adapter(tmp_path: Path) -> None:
    seen = {}
    inventory = json.loads(json.dumps(CLEAN_INVENTORY))
    inventory["collection_errors"] = ["edge: SSH inventory failed (timeout)."]
    def collect_inventory(cfg):
        seen["adapter"] = cfg
        return json.loads(json.dumps(inventory))

    module = SimpleNamespace(
        collect_inventory=collect_inventory,
        advisory_checks=lambda inv: {"errors": ["api.osv.dev: HTTP 503"]},
        collect_dependabot=lambda: ([], "gap"),
    )

    value = orchestrate.collect(module, config(tmp_path, remote_hosts_file="/tmp/hosts.json"))

    assert value.checks["errors"] == [
        "api.osv.dev: HTTP 503",
        "edge: SSH inventory failed (timeout).",
    ]
    assert value.dependabot_gap == "gap"
    assert seen["adapter"] == {
        "host_alias": "main",
        "exposure": {},
        "host_packages": [],
        "host_package_prefixes": ["linux-image"],
        "python_containers": [],
        "remote_hosts_file": "/tmp/hosts.json",
    }


def test_runner_command_environment_and_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured = {}
    turn = (
        json.dumps(
            {
                "ok": True,
                "searches": 3,
                "report": str(tmp_path / "report.json"),
                "session": "ses_test",
                "elapsed_ms": 5,
            }
        )
        + "\n"
    )

    class FakePopen:
        def __init__(self, command, **kwargs):
            captured.update(kwargs)
            captured["command"] = command
            self.stdin = io.StringIO()
            self.stdout = io.StringIO(turn + turn)
            self.returncode = 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setenv("EXA_API_KEY", "secret")
    monkeypatch.setenv("OPENCODE_ENABLE_EXA", "1")
    monkeypatch.setattr(orchestrate.subprocess, "Popen", FakePopen)

    session = orchestrate.run_runner(
        config(tmp_path),
        tmp_path / "inventory.json",
        tmp_path / "staging",
        events_log=tmp_path / "state" / "events.jsonl",
        standing_path=tmp_path / "standing.json",
        facts_path=tmp_path / "facts.json",
    )

    assert session.summary["searches"] == 3
    assert captured["cwd"] == orchestrate.RUNNER_DIR
    # The turn protocol speaks text; binary pipes crash the repair round.
    assert captured["text"] is True
    environment = captured["env"]
    assert "EXA_API_KEY" not in environment
    assert "OPENCODE_ENABLE_EXA" not in environment
    xdg = orchestrate.RUNNER_DIR / ".state" / "xdg"
    assert environment["XDG_CONFIG_HOME"] == str(xdg / "config")
    assert environment["XDG_DATA_HOME"] == str(xdg / "data")
    assert environment["XDG_STATE_HOME"] == str(xdg / "state")
    assert environment["XDG_CACHE_HOME"] == str(xdg / "cache")
    command = captured["command"]
    assert command[1:3] == ["run", "run.ts"] and command[0].endswith("bun")
    assert command[command.index("--run-dir") + 1] == str(tmp_path / "staging")
    assert command[command.index("--events-log") + 1] == str(
        tmp_path / "state" / "events.jsonl"
    )
    assert command[command.index("--deadline") + 1] == "5"
    assert command[command.index("--standing") + 1] == str(tmp_path / "standing.json")
    assert command[command.index("--facts") + 1] == str(tmp_path / "facts.json")
    assert "--validate-python" not in command
    assert (tmp_path / "staging" / "runner.log").exists()

    assert session.repair("fix it")["searches"] == 3
    assert json.loads(session._process.stdin.getvalue())["text"] == "fix it"
    session.close()


def test_runner_failure_is_operational(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class FakePopen:
        def __init__(self, command, **kwargs):
            self.stdin = io.StringIO()
            self.stdout = io.StringIO("")
            self.returncode = 3

        def wait(self, timeout=None):
            return 3

    monkeypatch.setattr(orchestrate.subprocess, "Popen", FakePopen)
    with pytest.raises(orchestrate.OrchestrateError, match="exited before a turn"):
        orchestrate.run_runner(
            config(tmp_path),
            tmp_path / "inventory.json",
            tmp_path / "staging",
            events_log=tmp_path / "state" / "events.jsonl",
        )


def test_runner_rejects_invalid_turn_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class FakePopen:
        def __init__(self, command, **kwargs):
            self.stdin = io.StringIO()
            self.stdout = io.StringIO("not json\n")
            self.returncode = 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(orchestrate.subprocess, "Popen", FakePopen)
    with pytest.raises(orchestrate.OrchestrateError, match="not valid JSON"):
        orchestrate.run_runner(
            config(tmp_path),
            tmp_path / "inventory.json",
            tmp_path / "staging",
            events_log=tmp_path / "state" / "events.jsonl",
        )


def test_old_run_dirs_are_pruned_with_reports(tmp_path: Path) -> None:
    run_once(tmp_path)
    runs = Path(config(tmp_path)["state_dir"]) / "runs"
    stale = runs / "20260101T000000000000Z"
    stale.mkdir()
    (stale / "events.jsonl").write_text("{}\n")
    os.utime(stale, (0, 0))
    current = runs / "20991231T000000000000Z"
    current.mkdir()
    (current / "events.jsonl").write_text("{}\n")

    run_once(tmp_path)

    assert not stale.exists()
    assert current.exists()


def test_runner_staging_is_cleared_after_artifacts_are_copied(tmp_path: Path) -> None:
    run_once(tmp_path)
    runs = Path(config(tmp_path)["state_dir"]) / "runs"
    stamp = next(runs.iterdir()).name

    assert (runs / stamp / "report.json").exists()
    assert not (orchestrate.RUNNER_DIR / ".state" / "runs" / stamp).exists()


def test_repair_round_fixes_a_rejected_report(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    collector, _ = fake_collector()
    runner = fake_runner()
    validator = fake_validator(
        failures=[
            "Report validation failed: report cites URLs not present in its "
            "cited tool evidence: https://advisories.example.test/not-in-ledger"
        ],
    )

    code = orchestrate.run(cfg, False, collector=collector, runner=runner, validator=validator)

    assert code == 0
    assert len(runner.messages) == 1
    message = runner.messages[0]
    assert message.startswith("Your research submission was rejected:")
    assert "not-in-ledger" in message
    assert "Correct only the affected records in research.jsonl" in message
    assert (Path(cfg["state_dir"]) / "latest.json").exists()


def test_research_repairs_target_bad_records_and_publish_only_assembled_report(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    collector, _ = fake_collector()
    messages = []

    def runner(_cfg, inventory_path, run_dir, *, events_log, **_kwargs):
        mapped = Inventory.model_validate_json(inventory_path.read_text())
        component = next(item for item in mapped.components if item.version == "2.4.1")
        events_log.write_text("".join(json.dumps(event) + "\n" for event in _events()))
        path = run_dir / orchestrate.RESEARCH_FILE

        payload = report_payload()
        finding = payload["findings"][0]
        finding.pop("evidence_ids")
        finding.update(type="finding", component_id=component.id, sources=[URL1, URL1])
        overview = {
            "type": "overview",
            "assessment": payload["assessment"],
            "summary": payload["summary"],
            "limitations": [
                f"No receipt for {item.id}." for item in mapped.components if item.id != component.id
            ],
            "research_notes": payload["research_notes"],
        }
        coverage = {"type": "coverage", "checked_component_ids": [component.id, component.id]}
        valid_line = json.dumps(finding)
        unsupported_line = valid_line.replace(URL1, URL2)

        def submit(line):
            path.write_text(f"{json.dumps(overview)}\n{line}\n{json.dumps(coverage)}\n")

        submit(unsupported_line)

        class RepairSession(FakeRunnerSession):
            def repair(self, message: str) -> dict:
                assert not (events_log.parent / "report.json").exists()
                summary = super().repair(message)
                if len(messages) == 1:
                    submit(valid_line.replace("Synthetic impact.", "Synthetic\timpact."))
                else:
                    submit(valid_line)
                return summary

        return RepairSession({"ok": True, "searches": 1}, messages)

    assert orchestrate.run(cfg, False, collector=collector, runner=runner) == 0
    assert len(messages) == 2
    assert "research line 2 cites URLs not present" in messages[0]
    assert "research line 2: invalid JSON" in messages[1]
    assert all("\nLine 2:" in message and "\nLine 1:" not in message for message in messages)
    archive = next((Path(cfg["state_dir"]) / "runs").iterdir())
    report_data = json.loads((archive / "report.json").read_text())
    assert (archive / orchestrate.RESEARCH_FILE).exists()
    assert report_data["sources"] == [URL1]
    assert report_data["evidence_ids"] == ["E1"]
    assert report_data["findings"][0]["installed_version"] == "2.4.1"
    assert report_data["findings"][0]["evidence_ids"] == ["E1"]
    assert report_data["checked_component_ids"] == [report_data["findings"][0]["component_id"]]


def test_repair_rounds_are_bounded_at_five(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    collector, _ = fake_collector()
    runner = fake_runner()
    validator = fake_validator(failures=["Report validation failed: broken"] * 8)

    with pytest.raises(orchestrate.OrchestrateError, match="broken"):
        orchestrate.run(cfg, False, collector=collector, runner=runner, validator=validator)

    assert len(runner.messages) == 5
    assert not (Path(cfg["state_dir"]) / "latest.json").exists()


def _events() -> list[dict]:
    return [
        {"type": "session.tool.input.started", "data": {"id": "call-1", "name": "websearch"}},
        {"type": "session.tool.called", "data": {"id": "call-1", "input": {"query": "web app advisory"}}},
        {
            "type": "session.tool.success",
            "data": {
                "id": "call-1",
                "content": [{"type": "text", "text": f"## [Advisory]({URL1})"}],
            },
        },
    ]


def test_validate_run_reuses_programmatic_validation(tmp_path: Path) -> None:
    inventory = Inventory.model_validate(
        {
            "schema_version": 1,
            "environment": "test",
            "components": [
                {
                    "id": "web-app",
                    "name": "Acme Web App",
                    "version": "2.4.1",
                    "ecosystem": "container",
                    "notes": "internal only",
                }
            ],
        }
    )
    report_path = tmp_path / "report.json"
    report_path.write_text(
        json.dumps(report_payload(sources=[URL1], evidence_ids=["E1"]))
    )
    inventory_path = tmp_path / "inventory.json"
    inventory_path.write_text(json.dumps(inventory.model_dump(mode="json")))
    events_path = tmp_path / "events.jsonl"
    events_path.write_text("\n".join(json.dumps(event) for event in _events()) + "\n")

    value = orchestrate.validate_run(report_path, inventory_path, events_path)

    assert value.report.findings[0].component_id == "web-app"
    assert value.searches_attempted == 1
    assert value.searches_successful == 1
    assert value.evidence_entries == 1
    assert value.degraded == []


def test_validate_run_rejects_invalid_report(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report_payload(assessment="no_actionable_findings")))
    inventory = json.loads(json.dumps(CLEAN_INVENTORY["components"][0]))
    inventory_path = tmp_path / "inventory.json"
    inventory_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "environment": "test",
                "components": [
                    {
                        "id": "web-app",
                        "name": "Acme Web App",
                        "version": "2.4.1",
                        "ecosystem": "container",
                    }
                ],
            }
        )
    )
    events_path = tmp_path / "events.jsonl"
    events_path.write_text("")

    with pytest.raises(orchestrate.OrchestrateError, match="validation failed"):
        orchestrate.validate_run(report_path, inventory_path, events_path)


def test_clean_run_writes_daily_artifacts(tmp_path: Path) -> None:
    code, cfg, state = run_once(tmp_path)
    assert code == 0
    assert state["notify"] == []

    reports = Path(cfg["state_dir"]) / "reports"
    json_paths = list(reports.glob("*.json"))
    md_paths = list(reports.glob("*.md"))
    assert len(json_paths) == 1
    assert len(md_paths) == 1
    archive = json.loads(json_paths[0].read_text())
    assert archive["assessment"] == "actionable_findings"
    assert archive["findings"][0]["component"] == "web-app"
    assert archive["coverage"]["full_component_count"] == 3
    # The fake collector ships no receipts: every receipt-capable component
    # falls back to agent research (receipt_status error), never a silent clear.
    assert archive["coverage"]["receipt_components"] == 0
    assert set(archive["coverage"]["attention"]) == {
        "web-app-cryptography",
        "main-openssl",
    }
    assert "attention" in archive["coverage"]
    assert len(archive["inventory"]["components"]) == 1
    assert archive["notification"] == {
        "new_fixes": 0,
        "newly_urgent": 0,
        "requested": False,
        "alerts": 1,
        "resolved": 0,
        "new_branches": 0,
        "new_coverage_issues": 0,
        "urgent": False,
    }
    markdown = (Path(cfg["state_dir"]) / "latest.md").read_text()
    assert "Assessment: actionable_findings" in markdown
    assert "## Findings (1)" in markdown
    assert "## Deterministic advisory checks" in markdown
    assert "Not requested (manual run)" in markdown
    assert not (Path(cfg["state_dir"]) / "notified.json").exists()
    assert not (Path(cfg["state_dir"]) / "dependabot.json").exists()


def test_partial_run_exits_2_and_sanitizes_source_errors(tmp_path: Path) -> None:
    inventory = json.loads(json.dumps(CLEAN_INVENTORY))
    inventory["collection_errors"] = ["stale-host: SSH inventory failed (timeout)."]
    code, cfg, _ = run_once(tmp_path, inventory=inventory)
    assert code == 2
    archive = json.loads((Path(cfg["state_dir"]) / "latest.json").read_text())
    serialized = json.dumps(archive)
    assert "SSH inventory failed" in serialized
    assert "stale-host" not in json.dumps(archive["limitations"])
    assert "Synthetic test evidence." in archive["limitations"]
    assert any("SSH inventory failed" in item for item in archive["limitations"])


def test_operational_failure_exits_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_path = tmp_path / "orchestrate.json"
    cfg_path.write_text(json.dumps(config(tmp_path)))
    collector, _ = fake_collector()

    def bad_runner(cfg, inventory_path, run_dir, **kwargs):
        raise orchestrate.OrchestrateError("runner exploded")

    monkeypatch.setattr(orchestrate, "load_collector", lambda: collector)
    monkeypatch.setattr(orchestrate, "run_runner", bad_runner)

    assert orchestrate.main(["--config", str(cfg_path)]) == 3
    assert "runner exploded" in capsys.readouterr().err
    assert not (Path(config(tmp_path)["state_dir"]) / "latest.md").exists()


def test_recurrence_alerts_only_on_new_or_changed(tmp_path: Path) -> None:
    first = finding_report(severity="medium")
    code, cfg, state = run_once(tmp_path, notify=True, value=first)
    assert code == 0
    assert len(state["notify"]) == 1
    state_dir = Path(cfg["state_dir"])
    notified = json.loads((state_dir / "notified.json").read_text())
    key = "web-app:Possible issue in Acme Web App"
    assert key in notified

    code, cfg, state = run_once(tmp_path, notify=True, value=finding_report(severity="medium"))
    assert code == 0
    assert state["notify"] == []

    value, state = None, None
    code, cfg, state = run_once(tmp_path, notify=True, value=finding_report(severity="medium", status="confirmed"))
    assert code == 0
    assert len(state["notify"]) == 1
    assert state["notify"][0]["urgent"] is False

    code, cfg, state = run_once(tmp_path, notify=True, value=finding_report(severity="critical", status="confirmed"))
    assert code == 0
    assert len(state["notify"]) == 1
    assert state["notify"][0]["urgent"] is True
    assert json.loads((Path(cfg["state_dir"]) / "notified.json").read_text())[key] == orchestrate._fingerprint(
        finding_report(severity="critical", status="confirmed").findings[0]
    )


def test_manual_run_consumes_no_alert_state(tmp_path: Path) -> None:
    code, cfg, state = run_once(tmp_path, notify=True)
    assert code == 0
    state_dir = Path(cfg["state_dir"])
    before = (state_dir / "notified.json").read_text()

    code, cfg, state = run_once(tmp_path, notify=False, value=finding_report(severity="critical"))
    assert code == 0
    assert state["notify"] == []
    assert (state_dir / "notified.json").read_text() == before


def test_manual_run_does_not_prune_stale_state(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    state_dir = Path(cfg["state_dir"])
    state_dir.mkdir(parents=True)
    (state_dir / "notified.json").write_text(json.dumps({"stale:key": "value"}))
    collector, state = fake_collector()

    code = orchestrate.run(
        cfg,
        False,
        collector=collector,
        runner=fake_runner(),
        validator=fake_validator(),
        notifier=collector.notify,
    )

    assert code == 0
    assert state["notify"] == []
    assert json.loads((state_dir / "notified.json").read_text()) == {"stale:key": "value"}


def test_dependabot_branch_delivery_on_success(tmp_path: Path) -> None:
    branches = [
        {
            "branch": "dependabot/docker/web-app/web-app-2.5.0",
            "opened": "2026-11-29",
            "tip": "abc1234",
        }
    ]
    value = SecurityReport.model_validate(
        report_payload(assessment="no_actionable_findings", findings=[])
    )
    code, cfg, state = run_once(
        tmp_path, notify=True, dependabot=branches, value=value
    )
    assert code == 0
    assert len(state["notify"]) == 1
    assert "Dependabot update PRs: 1 new of 1 open" in state["notify"][0]["body"]
    assert json.loads((Path(cfg["state_dir"]) / "dependabot.json").read_text()) == [
        branches[0]["branch"]
    ]

    code, cfg, state = run_once(tmp_path, notify=True, dependabot=branches, value=value)
    assert code == 0
    assert state["notify"] == []


def test_dependabot_gap_is_partial_and_notified(tmp_path: Path) -> None:
    value = SecurityReport.model_validate(
        report_payload(assessment="no_actionable_findings", findings=[])
    )
    code, cfg, state = run_once(
        tmp_path,
        notify=True,
        gap="Dependabot branches could not be fetched; pending update PRs are unknown this run.",
        value=value,
    )
    assert code == 2
    assert len(state["notify"]) == 1
    assert "Dependabot branches could not be fetched" in state["notify"][0]["body"]
    assert (Path(cfg["state_dir"]) / "coverage_notified.json").exists()


def test_coverage_issue_notified_once(tmp_path: Path) -> None:
    checks = {"errors": ["api.osv.dev: HTTP 503"]}
    code, cfg, state = run_once(tmp_path, notify=True, checks=checks)
    assert code == 2
    assert len(state["notify"]) == 1
    assert "New coverage issues" in state["notify"][0]["body"]
    coverage_path = Path(cfg["state_dir"]) / "coverage_notified.json"
    first = coverage_path.read_text()

    code, cfg, state = run_once(tmp_path, notify=True, checks=checks)
    assert code == 2
    assert state["notify"] == []
    assert coverage_path.read_text() == first

    code, cfg, state = run_once(
        tmp_path, notify=True, checks={"errors": ["api.osv.dev: HTTP 500"]}
    )
    assert code == 2
    assert len(state["notify"]) == 1


def test_notify_failure_does_not_consume_state(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    collector, _ = fake_collector()

    def failing_notifier(cfg, body, urgent=False):
        raise RuntimeError("ntfy down")

    with pytest.raises(orchestrate.OrchestrateError, match="Notification failed"):
        orchestrate.run(
            cfg,
            True,
            collector=collector,
            runner=fake_runner(),
            validator=fake_validator(),
            notifier=failing_notifier,
        )

    state_dir = Path(cfg["state_dir"])
    assert (state_dir / "latest.md").exists()
    assert not (state_dir / "notified.json").exists()
    assert not (state_dir / "dependabot.json").exists()
    assert not (state_dir / "coverage_notified.json").exists()


def test_notification_body_is_bounded() -> None:
    findings = [
        finding_report(
            title=f"Finding {index} " + ("long title " * 30)[:180],
            severity="low",
        ).findings[0]
        for index in range(20)
    ]
    body = orchestrate._notification_body(
        findings,
        [],
        [],
        [f"coverage issue {index}" for index in range(4)],
        0,
        Path("/tmp/latest.md"),
    )
    assert len(body.encode()) <= 3500
    assert "additional findings in the local report" in body


def test_fingerprint_ignores_sources() -> None:
    first = finding_report(sources=[URL1, URL2]).findings[0]
    resourced = SecurityReport.model_validate(
        report_payload(
            findings=[
                {
                    **report_payload()["findings"][0],
                    "sources": [URL2],
                }
            ]
        )
    ).findings[0]
    # The model re-picks source URLs between runs; only severity and
    # status changes may re-alert.
    assert orchestrate._fingerprint(first) == orchestrate._fingerprint(resourced)
    assert orchestrate._fingerprint(first) != orchestrate._fingerprint(
        finding_report(sources=[URL1, URL2], severity="critical").findings[0]
    )
    assert orchestrate._fingerprint(first) != orchestrate._fingerprint(
        finding_report(sources=[URL1, URL2], status="confirmed").findings[0]
    )


def _standing_item(component_id: str = "os-openssl") -> dict:
    return {
        "component_id": component_id,
        "title": "Known issue",
        "severity": "high",
        "status": "confirmed",
        "advisory": "CVE-2026-1",
        "sources": [URL1],
        "installed_version": "3.0.13",
        "affected_versions": "<3.0.14",
        "fixed_version": "3.0.14",
        "exploited": "unknown",
        "confidence": "high",
        "impact": "Synthetic impact.",
        "recommendation": "Upgrade.",
        "first_seen": "2026-11-01T00:00:00+00:00",
        "last_checked": "2026-11-02T00:00:00+00:00",
        "fingerprint": "stale",
    }


def _migrated_item(component_id: str, advisory: str, title: str = "Known issue") -> dict:
    item = _standing_item(component_id)
    item["title"] = title
    item["advisory"] = advisory
    return item


def test_standing_migration_rekeys_old_title_keys() -> None:
    item = _migrated_item("os-openssl", "CVE-2026-107496")
    items, key_map, survivors = orchestrate._canonicalize_standing(
        {"os-openssl:Known issue": item}
    )
    assert key_map == {"os-openssl:Known issue": "os-openssl:CVE-2026-107496"}
    assert survivors == {"os-openssl:CVE-2026-107496": "os-openssl:Known issue"}
    assert list(items) == ["os-openssl:CVE-2026-107496"]
    assert items["os-openssl:CVE-2026-107496"]["first_seen"] == item["first_seen"]


def test_standing_migration_prefers_ghsa_over_backfilled_cve() -> None:
    item = _migrated_item("litellm", "CVE-2026-40217")
    item["title"] = "Guardrail sandbox escape (CVE-2026-40217, GHSA-wxxx-gvqv-xp7p)"
    items, _, _ = orchestrate._canonicalize_standing({"litellm:old wording": item})
    assert list(items) == ["litellm:GHSA-WXXX-GVQV-XP7P"]


def test_standing_migration_collision_keeps_earliest_and_latest() -> None:
    older = _migrated_item("os-openssl", "CVE-2026-107496", title="Old wording")
    older["first_seen"] = "2026-11-01T00:00:00+00:00"
    older["last_checked"] = "2026-11-02T00:00:00+00:00"
    older["severity"] = "low"
    newer = _migrated_item("os-openssl", "CVE-2026-107496", title="New wording")
    newer["first_seen"] = "2026-11-03T00:00:00+00:00"
    newer["last_checked"] = "2026-11-04T00:00:00+00:00"
    newer["severity"] = "high"
    items, key_map, survivors = orchestrate._canonicalize_standing(
        {"os-openssl:Old wording": older, "os-openssl:New wording": newer}
    )
    merged = items["os-openssl:CVE-2026-107496"]
    assert merged["first_seen"] == "2026-11-01T00:00:00+00:00"
    assert merged["last_checked"] == "2026-11-04T00:00:00+00:00"
    assert merged["severity"] == "high"
    assert set(key_map.values()) == {"os-openssl:CVE-2026-107496"}
    assert survivors == {"os-openssl:CVE-2026-107496": "os-openssl:New wording"}


@pytest.mark.parametrize("canonical_first", [True, False])
def test_colliding_notified_fingerprints_follow_survivor(
    tmp_path: Path, canonical_first: bool
) -> None:
    cfg = config(tmp_path)
    state_dir = Path(cfg["state_dir"])
    state_dir.mkdir(parents=True)
    finding = finding_report(advisory="GHSA-aaaa-bbbb-cccc")
    matching = orchestrate._fingerprint(finding.findings[0])
    canonical_key = "web-app:GHSA-AAAA-BBBB-CCCC"
    old_key = "web-app:Old wording"
    survivor = _migrated_item(
        "web-app", "GHSA-aaaa-bbbb-cccc", title="Canonical wording"
    )
    survivor["first_seen"] = "2026-11-01T00:00:00+00:00"
    survivor["last_checked"] = "2026-11-04T00:00:00+00:00"
    loser = _migrated_item("web-app", "GHSA-aaaa-bbbb-cccc", title="Old wording")
    loser["first_seen"] = "2026-10-01T00:00:00+00:00"
    loser["last_checked"] = "2026-11-02T00:00:00+00:00"
    if canonical_first:
        standing = {canonical_key: survivor, old_key: loser}
        notified = {canonical_key: matching, old_key: "stale-fingerprint"}
    else:
        standing = {old_key: loser, canonical_key: survivor}
        notified = {old_key: "stale-fingerprint", canonical_key: matching}
    (state_dir / "standing.json").write_text(json.dumps(standing))
    (state_dir / "notified.json").write_text(json.dumps(notified))

    code, cfg, state = run_once(tmp_path, notify=True, value=finding)
    assert code == 0
    assert state["notify"] == []
    items = json.loads((state_dir / "standing.json").read_text())
    assert list(items) == [canonical_key]
    assert items[canonical_key]["first_seen"] == "2026-10-01T00:00:00+00:00"


def test_rewording_keeps_standing_identity_and_silence(tmp_path: Path) -> None:
    first = finding_report(
        title="Possible issue in Acme Web App",
        advisory="GHSA-aaaa-bbbb-cccc",
    )
    code, cfg, state = run_once(tmp_path, notify=True, value=first)
    assert code == 0
    assert len(state["notify"]) == 1
    state_dir = Path(cfg["state_dir"])
    key = "web-app:GHSA-AAAA-BBBB-CCCC"
    standing = json.loads((state_dir / "standing.json").read_text())
    assert list(standing) == [key]
    first_seen = standing[key]["first_seen"]

    reworded = finding_report(
        title="Acme Web App flagged for the same advisory",
        advisory="CVE-2026-123456 / GHSA-aaaa-bbbb-cccc",
    )
    code, cfg, state = run_once(tmp_path, notify=True, value=reworded)
    assert code == 0
    assert state["notify"] == []
    standing = json.loads((state_dir / "standing.json").read_text())
    assert list(standing) == [key]
    assert standing[key]["first_seen"] == first_seen


def test_advisory_id_drift_rekeys_standing_without_alert(tmp_path: Path) -> None:
    first = finding_report(advisory="GHSA-WWWW-XXXX-YYYY and CVE-2026-41448")
    code, cfg, state = run_once(tmp_path, notify=True, value=first)
    assert code == 0
    assert len(state["notify"]) == 1
    state_dir = Path(cfg["state_dir"])
    old_key = "web-app:GHSA-WWWW-XXXX-YYYY"
    standing = json.loads((state_dir / "standing.json").read_text())
    assert list(standing) == [old_key]
    first_seen = standing[old_key]["first_seen"]

    # The next report drops the GHSA and cites only the CVE alias: a
    # different identity key for the same open item.
    drift = finding_report(advisory="CVE-2026-41448")
    code, cfg, state = run_once(tmp_path, notify=True, value=drift)
    assert code == 0
    assert state["notify"] == []
    new_key = "web-app:CVE-2026-41448"
    standing = json.loads((state_dir / "standing.json").read_text())
    assert list(standing) == [new_key]
    assert standing[new_key]["first_seen"] == first_seen
    archive = json.loads((state_dir / "latest.json").read_text())
    assert archive["notification"]["alerts"] == 0
    assert archive["notification"]["resolved"] == 0
    assert "resolved_findings" not in archive
    notified = json.loads((state_dir / "notified.json").read_text())
    assert list(notified) == [new_key]


def test_absorbed_advisory_duplicates_keep_oldest_history(tmp_path: Path) -> None:
    base = report_payload()["findings"][0]
    day_one = SecurityReport.model_validate(
        report_payload(
            findings=[
                {**base, "title": "First issue", "advisory": "GHSA-AAAA-BBBB-CCCC"},
                {**base, "title": "Second issue", "advisory": "GHSA-DDDD-EEEE-FFFF / CVE-2026-1"},
            ]
        )
    )
    code, cfg, state = run_once(tmp_path, notify=True, value=day_one)
    assert code == 0
    state_dir = Path(cfg["state_dir"])
    standing = json.loads((state_dir / "standing.json").read_text())
    assert list(standing) == [
        "web-app:GHSA-AAAA-BBBB-CCCC",
        "web-app:GHSA-DDDD-EEEE-FFFF",
    ]
    earliest = standing["web-app:GHSA-AAAA-BBBB-CCCC"]["first_seen"]

    # One finding citing both items' identifiers merges the two standing
    # items: the duplicate is absorbed, not resolved, and history survives.
    merged = finding_report(
        advisory="GHSA-AAAA-BBBB-CCCC, GHSA-DDDD-EEEE-FFFF, CVE-2026-1"
    )
    code, cfg, state = run_once(tmp_path, notify=True, value=merged)
    assert code == 0
    assert state["notify"] == []
    merged_key = "web-app:GHSA-AAAA-BBBB-CCCC+GHSA-DDDD-EEEE-FFFF"
    standing = json.loads((state_dir / "standing.json").read_text())
    assert list(standing) == [merged_key]
    assert standing[merged_key]["first_seen"] == earliest
    archive = json.loads((state_dir / "latest.json").read_text())
    assert archive["notification"]["alerts"] == 0
    assert archive["notification"]["resolved"] == 0
    assert "resolved_findings" not in archive
    notified = json.loads((state_dir / "notified.json").read_text())
    assert list(notified) == [merged_key]


def test_retired_fingerprint_format_migrates_without_storm(tmp_path: Path) -> None:
    finding = finding_report(advisory="GHSA-aaaa-bbbb-cccc")
    code, cfg, state = run_once(tmp_path, notify=True, value=finding)
    assert code == 0
    assert len(state["notify"]) == 1
    state_dir = Path(cfg["state_dir"])
    key = "web-app:GHSA-AAAA-BBBB-CCCC"
    # State as the retired source-list format wrote it: the standing
    # snapshot and its delivered fingerprint hashed sources too.
    retired = "0" * 64
    standing = json.loads((state_dir / "standing.json").read_text())
    standing[key]["fingerprint"] = retired
    (state_dir / "standing.json").write_text(json.dumps(standing))
    (state_dir / "notified.json").write_text(json.dumps({key: retired}))

    code, cfg, state = run_once(tmp_path, notify=True, value=finding)
    assert code == 0
    assert state["notify"] == []
    notified = json.loads((state_dir / "notified.json").read_text())
    assert notified[key] == orchestrate._fingerprint(finding.findings[0])

    # A snapshot moved by a manual run no longer mirrors its delivered
    # entry: a real severity/status change still alerts, once.
    changed = finding_report(advisory="GHSA-aaaa-bbbb-cccc", status="confirmed")
    standing = json.loads((state_dir / "standing.json").read_text())
    standing[key]["fingerprint"] = "moved-by-a-manual-run"
    (state_dir / "standing.json").write_text(json.dumps(standing))
    code, cfg, state = run_once(tmp_path, notify=True, value=changed)
    assert code == 0
    assert len(state["notify"]) == 1
    code, cfg, state = run_once(tmp_path, notify=True, value=changed)
    assert code == 0
    assert state["notify"] == []


def test_old_standing_and_notified_migrate_without_alerts(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    state_dir = Path(cfg["state_dir"])
    state_dir.mkdir(parents=True)
    item = _migrated_item("web-app", "GHSA-aaaa-bbbb-cccc")
    item["title"] = "Possible issue in Acme Web App"
    item["severity"] = "high"
    item["status"] = "possible"
    item["sources"] = [URL1]
    item["fingerprint"] = orchestrate._fingerprint(
        finding_report(advisory="GHSA-aaaa-bbbb-cccc").findings[0]
    )
    old_key = "web-app:Possible issue in Acme Web App"
    (state_dir / "standing.json").write_text(json.dumps({old_key: item}))
    (state_dir / "notified.json").write_text(json.dumps({old_key: item["fingerprint"]}))

    code, cfg, state = run_once(
        tmp_path, notify=True, value=finding_report(advisory="GHSA-aaaa-bbbb-cccc")
    )
    assert code == 0
    assert state["notify"] == []
    standing = json.loads((state_dir / "standing.json").read_text())
    assert list(standing) == ["web-app:GHSA-AAAA-BBBB-CCCC"]
    assert standing["web-app:GHSA-AAAA-BBBB-CCCC"]["first_seen"] == item["first_seen"]


def test_build_facts_research_from_receipts_flags_and_standing(
    tmp_path: Path,
) -> None:
    source = json.loads(json.dumps(CLEAN_INVENTORY))
    source["components"][0]["upstream"] = "https://github.com/acme/web-app"
    checks = {
        "errors": [],
        "receipts": {
            "queries": [
                {
                    "name": "cryptography",
                    "version": "48.0.1",
                    "ecosystem": "PyPI",
                    "origin": "web-app",
                    "status": "ok",
                    "advisories": ["GHSA-aaaa-bbbb-cccc"],
                },
                {
                    "name": "openssl",
                    "version": "3.0.13",
                    "ecosystem": "Ubuntu:24.04",
                    "origin": "host:main",
                    "status": "ok",
                    "advisories": [],
                },
            ],
            "advisory_details": {
                "GHSA-aaaa-bbbb-cccc": {
                    "url": URL1,
                    "summary": "A bad thing",
                    "affected_versions": ">= 48.0.0, < 48.0.2",
                    "fixed_version": "48.0.2",
                }
            },
        },
        "kev_candidates": [
            {
                "cveID": "CVE-2026-4242",
                "vendorProject": "Acme",
                "product": "Web App",
                "dateAdded": "2026-12-01",
                "knownRansomwareCampaignUse": "Unknown",
            }
        ],
    }
    collected_facts = collected(source, checks=checks)
    mapped = orchestrate.map_inventory(collected_facts, config(tmp_path))
    snapshot = Inventory.model_validate(
        {
            "schema_version": 1,
            "environment": "homelab",
            "components": [
                {
                    "id": "web-app",
                    "name": "web-app",
                    "version": "2.4.0",
                    "ecosystem": "container",
                    "notes": "internal only",
                },
                {
                    "id": "web-app-cryptography",
                    "name": "cryptography",
                    "version": "48.0.1",
                    "ecosystem": "PyPI",
                    "notes": "runtime package inside the web-app container",
                },
            ],
        }
    )
    facts, notes = orchestrate._build_facts(
        collected_facts,
        mapped,
        snapshot,
        {"main-openssl"},
        {},
        True,
        config(tmp_path),
    )

    components = facts["components"]
    # web-app: version changed vs snapshot -> flagged changed, and the KEV
    # candidate product-matches it, so it lands on the attention list.
    assert components["web-app"]["changed"] is True
    assert components["web-app"]["new"] is False
    assert components["web-app"]["receipt_status"] == "unchecked"
    assert components["web-app"]["upstream"] == "https://github.com/acme/web-app"
    assert components["web-app"]["kev"][0]["cve"] == "CVE-2026-4242"
    # cryptography: receipt advisory -> affected, details carried through.
    assert components["web-app-cryptography"]["receipt_status"] == "affected"
    assert (
        components["web-app-cryptography"]["advisories"][0]["id"]
        == "GHSA-aaaa-bbbb-cccc"
    )
    assert (
        components["web-app-cryptography"]["advisories"][0]["fixed_version"]
        == "48.0.2"
    )
    # openssl: receipt ran clean.
    assert components["main-openssl"]["receipt_status"] == "clean"
    assert set(facts["attention"]) == {
        "web-app",
        "web-app-cryptography",
        "main-openssl",
    }
    assert notes["receipt_components"] == 2
    assert notes["unchecked_count"] == 1


def test_per_host_finding_attaches_every_advisory(tmp_path: Path) -> None:
    # Scenario 1, live from today: the remote host's curl carries 52 Debian
    # advisories. Under instance ids the row joins pi5-curl directly - a
    # per-host finding, never a footnote.
    source = json.loads(json.dumps(CLEAN_INVENTORY))
    source["host"]["packages"] = [
        {"name": "curl", "version": "8.5.0-2ubuntu10.16", "source": "curl"}
    ]
    source["remote_hosts"] = [
        {
            "alias": "pi5",
            "host": {
                "alias": "pi5",
                "distribution": "debian",
                "release": "13",
                "packages": [
                    {
                        "name": "curl",
                        "version": "8.14.1-2+deb13u7",
                        "source": "curl",
                    }
                ],
            },
        }
    ]
    checks = {
        "errors": [],
        "receipts": {
            "queries": [
                {
                    "name": "curl",
                    "version": "8.5.0-2ubuntu10.16",
                    "ecosystem": "Ubuntu:24.04",
                    "origin": "host:main",
                    "status": "ok",
                    "advisories": [],
                },
                {
                    "name": "curl",
                    "version": "8.14.1-2+deb13u7",
                    "ecosystem": "Debian:13",
                    "origin": "host:pi5",
                    "status": "ok",
                    "advisories": ["CVE-2026-31337", "CVE-2026-31338"],
                },
            ],
            "advisory_details": {},
        },
    }
    collected_facts = collected(source, checks=checks)
    mapped = orchestrate.map_inventory(collected_facts, config(tmp_path))
    facts, notes = orchestrate._build_facts(
        collected_facts,
        mapped,
        None,
        set(),
        {},
        True,
        config(tmp_path),
    )
    components = facts["components"]
    # Two hosts, two instances, two independent database answers.
    assert components["main-curl"]["receipt_status"] == "clean"
    assert components["pi5-curl"]["receipt_status"] == "affected"
    assert components["pi5-curl"]["advisories"][0]["id"] == "CVE-2026-31337"
    assert "pi5-curl" in facts["attention"]
    assert notes["unjoined_receipts"] == 0


def test_two_containers_same_package_are_distinct_instances(
    tmp_path: Path,
) -> None:
    # Scenario 2: two containers run different versions of the same
    # package - each joins its own receipt row on its own instance id.
    source = json.loads(json.dumps(CLEAN_INVENTORY))
    source["components"].append(
        {
            "id": "worker",
            "image": "ghcr.io/acme/worker:1.2.0",
            "state": "running",
            "version": "1.2.0",
            "version_source": "image tag (may not be application version)",
            "exposure": "internal only",
        }
    )
    source["packages"] = [
        {
            "component": "web-app",
            "ecosystem": "PyPI",
            "name": "cryptography",
            "version": "48.0.1",
        },
        {
            "component": "worker",
            "ecosystem": "PyPI",
            "name": "cryptography",
            "version": "43.0.3",
        },
    ]
    checks = {
        "errors": [],
        "receipts": {
            "queries": [
                {
                    "name": "cryptography",
                    "version": "48.0.1",
                    "ecosystem": "PyPI",
                    "origin": "web-app",
                    "status": "ok",
                    "advisories": ["GHSA-new-1111-2222"],
                },
                {
                    "name": "cryptography",
                    "version": "43.0.3",
                    "ecosystem": "PyPI",
                    "origin": "worker",
                    "status": "ok",
                    "advisories": ["GHSA-old-3333-4444"],
                },
            ],
            "advisory_details": {
                "GHSA-new-1111-2222": {
                    "url": URL1,
                    "summary": "Affects new",
                    "affected_versions": ">= 48.0.0, < 48.0.1",
                    "fixed_version": "48.0.1",
                },
                "GHSA-old-3333-4444": {
                    "url": URL2,
                    "summary": "Affects old",
                    "affected_versions": ">= 43.0.0, < 43.0.4",
                    "fixed_version": "43.0.4",
                },
            },
        },
    }
    collected_facts = collected(source, checks=checks)
    mapped = orchestrate.map_inventory(collected_facts, config(tmp_path))
    facts, notes = orchestrate._build_facts(
        collected_facts,
        mapped,
        None,
        set(),
        {},
        True,
        config(tmp_path),
    )
    components = facts["components"]
    assert components["web-app-cryptography"]["receipt_status"] == "affected"
    assert (
        components["web-app-cryptography"]["advisories"][0]["id"]
        == "GHSA-new-1111-2222"
    )
    assert components["worker-cryptography"]["receipt_status"] == "affected"
    assert (
        components["worker-cryptography"]["advisories"][0]["id"]
        == "GHSA-old-3333-4444"
    )
    assert components["worker-cryptography"]["advisories"][0]["url"] == URL2
    assert notes["unjoined_receipts"] == 0


def test_receipt_row_without_instance_is_disclosed(tmp_path: Path) -> None:
    # By construction every receipt row joins an instance; a row that does
    # not (cap dropped the instance, or collector/mapper disagreement) is
    # counted and disclosed - never a silent drop.
    checks = {
        "errors": [],
        "receipts": {
            "queries": [
                {
                    "name": "ghost",
                    "version": "9.9.9",
                    "ecosystem": "Debian:13",
                    "origin": "host:nowhere",
                    "status": "ok",
                    "advisories": ["CVE-2026-0001"],
                }
            ],
            "advisory_details": {},
        },
    }
    collected_facts = collected(checks=checks)
    mapped = orchestrate.map_inventory(collected_facts, config(tmp_path))
    facts, notes = orchestrate._build_facts(
        collected_facts,
        mapped,
        None,
        set(),
        {},
        True,
        config(tmp_path),
    )
    assert notes["unjoined_receipts"] == 1
    assert "ghost" not in facts["components"]


def test_upstream_receipts_join_the_recency_ledger_not_daily_research(
    tmp_path: Path,
) -> None:
    # A third-party build (nodesource nodejs) has no trustworthy distro
    # receipt: its component is "unchecked" and covered by the recency
    # ledger, not by daily agent research. A genuinely failed receipt
    # (unknown distro) stays an error and research-required.
    source = json.loads(json.dumps(CLEAN_INVENTORY))
    source["host"]["packages"] = [
        {"name": "nodejs", "version": "26.14.0-1nodesource1", "source": "nodejs"},
        {"name": "exotic-pkg", "version": "1.0.0", "source": "exotic-pkg"},
    ]
    checks = {
        "errors": [
            "host:main: distro ecosystem unknown for host main; host packages fall back to agent research"
        ],
        "receipts": {
            "queries": [
                {
                    "name": "nodejs",
                    "version": "26.14.0-1nodesource1",
                    "ecosystem": "Ubuntu:24.04",
                    "origin": "host:main",
                    "status": "upstream",
                    "advisories": [],
                    "note": "upstream/third-party build is not a Ubuntu archive package",
                },
                {
                    "name": "exotic-pkg",
                    "version": "1.0.0",
                    "ecosystem": "unknown",
                    "origin": "host:main",
                    "status": "error",
                    "advisories": [],
                    "error": "distro ecosystem unknown for host main",
                },
            ],
            "advisory_details": {},
        },
    }
    collected_facts = collected(source, checks=checks)
    mapped = orchestrate.map_inventory(collected_facts, config(tmp_path))
    snapshot = Inventory.model_validate(
        {
            "schema_version": 1,
            "environment": "homelab",
            "components": [
                {
                    "id": "os-nodejs",
                    "name": "nodejs",
                    "version": "26.14.0-1nodesource1",
                    "ecosystem": "OS",
                    "notes": "host OS package",
                },
                {
                    "id": "os-exotic-pkg",
                    "name": "exotic-pkg",
                    "version": "1.0.0",
                    "ecosystem": "OS",
                    "notes": "host OS package",
                },
            ],
        }
    )
    facts, notes = orchestrate._build_facts(
        collected_facts,
        mapped,
        snapshot,
        set(),
        {},
        True,
        config(tmp_path),
    )
    components = facts["components"]
    assert components["main-nodejs"]["receipt_status"] == "unchecked"
    assert components["main-exotic-pkg"]["receipt_status"] == "error"
    # The upstream build joins the recency ledger (stale versions come due
    # eventually); the failed receipt drives daily research instead.
    assert "main-nodejs" in notes["ledger_ids"]
    assert "main-exotic-pkg" not in notes["ledger_ids"]
    assert "main-exotic-pkg" in facts["attention"]
    assert "main-nodejs" not in facts["attention"]


def test_build_facts_missing_receipts_fall_back_to_research(
    tmp_path: Path,
) -> None:
    mapped = orchestrate.map_inventory(collected(), config(tmp_path))
    facts, notes = orchestrate._build_facts(
        collected(),
        mapped,
        None,
        set(),
        {},
        True,
        config(tmp_path),
    )
    components = facts["components"]
    # A receipt-capable instance without a receipt is an error, never a
    # silent clear: the agent must research it.
    assert components["web-app-cryptography"]["receipt_status"] == "error"
    assert components["main-openssl"]["receipt_status"] == "error"
    assert "web-app-cryptography" in facts["attention"]
    assert "main-openssl" in facts["attention"]
    assert notes["receipt_components"] == 0


def test_build_facts_recency_due_and_cap(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone

    mapped = orchestrate.map_inventory(collected(), config(tmp_path))
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    fresh = datetime.now(timezone.utc).isoformat(timespec="seconds")
    verification = {
        "web-app": {"version": "2.4.1", "last_verified": old},
        "web-app-cryptography": {"version": "48.0.1", "last_verified": fresh},
    }
    facts, notes = orchestrate._build_facts(
        collected(),
        mapped,
        None,
        set(),
        verification,
        False,
        config(tmp_path),
    )
    # web-app is a stale unchecked container -> due; receipt-capable
    # instances never enter the recency ledger.
    assert facts["components"]["web-app"]["due"] is True
    assert "web-app" in facts["attention"]
    assert facts["components"]["web-app-cryptography"]["due"] is False


def test_epoch_reset_day_has_no_research_spike(tmp_path: Path) -> None:
    # Scenario 5: a design change bumps the epoch and the first run treats
    # today as the baseline - no history can mark anything due, so a
    # redesign can never spike a run. No caps are needed for the reset.
    source = json.loads(json.dumps(CLEAN_INVENTORY))
    source["packages"] = []
    source["host"]["packages"] = [
        {"name": f"upstream-{index}", "version": f"{index}.0.0-1vendor1", "source": f"upstream-{index}"}
        for index in range(12)
    ]
    queries = [
        {
            "name": f"upstream-{index}",
            "version": f"{index}.0.0-1vendor1",
            "ecosystem": "Ubuntu:24.04",
            "origin": "host:main",
            "status": "upstream",
            "advisories": [],
        }
        for index in range(12)
    ]
    checks = {"errors": [], "receipts": {"queries": queries, "advisory_details": {}}}
    collected_facts = collected(source, checks=checks)
    mapped = orchestrate.map_inventory(collected_facts, config(tmp_path))
    facts, notes = orchestrate._build_facts(
        collected_facts,
        mapped,
        None,  # no snapshot: new epoch, no history
        set(),
        {},  # empty ledger: epoch reset
        True,
        config(tmp_path),
    )
    # Nothing is due, nothing is deferred, no ledger member hits the
    # attention list - receipts and news alone drive the run.
    assert notes["due"] == []
    assert notes["deferred"] == 0
    assert facts["attention"] == []
    assert notes["epoch_reset"] is True
    assert notes["ledger_ids"]  # the ledger still tracks the instances


def test_new_instance_within_epoch_is_due_immediately(tmp_path: Path) -> None:
    # Within an epoch a new (never-verified) ledger instance is due at
    # once, uncapped - a new container does not wait a week.
    source = json.loads(json.dumps(CLEAN_INVENTORY))
    source["components"].append(
        {
            "id": "fresh-container",
            "image": "ghcr.io/acme/fresh:2.0.0",
            "state": "running",
            "version": "2.0.0",
            "version_source": "image tag (may not be application version)",
            "exposure": "internal only",
        }
    )
    collected_facts = collected(source)
    mapped = orchestrate.map_inventory(collected_facts, config(tmp_path))
    now_text = "2026-12-11T11:00:00+00:00"
    verification = {
        "web-app": {"version": "2.4.1", "last_verified": now_text},
        "linux-kernel": {
            "version": "7.2.15-76070215-generic",
            "last_verified": now_text,
        },
    }
    facts, notes = orchestrate._build_facts(
        collected_facts,
        mapped,
        None,
        set(),
        verification,
        False,
        config(tmp_path),
    )
    assert facts["components"]["fresh-container"]["due"] is True
    assert "fresh-container" in facts["attention"]
    assert notes["epoch_reset"] is False


def test_verification_ledger_bootstrap_and_update(tmp_path: Path) -> None:
    ledger_path = tmp_path / "verification.json"
    entries, bootstrap = orchestrate._load_verification(ledger_path)
    assert bootstrap is True and entries == {}

    mapped = orchestrate.map_inventory(collected(), config(tmp_path))
    orchestrate._write_verification(ledger_path, mapped, {})
    assert not ledger_path.exists()  # nothing to write yet

    orchestrate._write_verification(
        ledger_path,
        mapped,
        {
            "web-app": {
                "version": "2.4.1",
                "last_verified": "2026-12-11T07:00:00+00:00",
            }
        },
    )
    stored, bootstrap = orchestrate._load_verification(ledger_path)
    assert bootstrap is False
    assert stored == {
        "web-app": {
            "version": "2.4.1",
            "last_verified": "2026-12-11T07:00:00+00:00",
        }
    }


def test_runner_inputs_live_in_the_staging_tree(tmp_path: Path) -> None:
    # The agent reads its inputs itself, and its read permission only
    # reaches runner/.state/**: every input the prompt points at must be
    # a staging path, never a state-dir path.
    calls: list = []
    cfg = config(tmp_path)
    collector, _ = fake_collector()
    code = orchestrate.run(
        cfg,
        False,
        collector=collector,
        runner=fake_runner(calls),
        validator=fake_validator(),
        notifier=collector.notify,
    )
    assert code == 0
    assert len(calls) == 1
    inventory_path, run_dir, kwargs = calls[0]
    assert inventory_path == run_dir / "inventory.json"
    assert kwargs["facts_path"] == run_dir / "model-facts.json"
    assert kwargs["standing_path"] == run_dir / "standing.json"


def test_verification_advances_only_searched_components(tmp_path: Path) -> None:
    # Evidence over self-report: a component the agent lists as checked
    # but that no successful search was attributed to must not advance the
    # recency ledger.
    old = "2026-11-01T07:00:00+00:00"
    cfg = config(tmp_path)
    state_dir = Path(cfg["state_dir"])
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "verification.json").write_text(
        json.dumps(
            {
                "epoch": orchestrate.CURRENT_EPOCH,
                "instances": {
                    "web-app": {"version": "2.4.1", "last_verified": old},
                    "web-app-cryptography": {
                        "version": "48.0.1",
                        "last_verified": old,
                    },
                },
            }
        )
    )
    collector, _ = fake_collector()
    value = SecurityReport.model_validate(
        report_payload(
            checked_component_ids=["web-app", "web-app-cryptography"]
        )
    )
    code = orchestrate.run(
        cfg,
        True,
        collector=collector,
        runner=fake_runner(),
        validator=fake_validator(value),
        notifier=collector.notify,
    )
    assert code == 0
    stored = json.loads((state_dir / "verification.json").read_text())
    assert stored["epoch"] == orchestrate.CURRENT_EPOCH
    # web-app has an attributed search; web-app-cryptography is only the
    # agent's claim, so its entry stays untouched.
    assert stored["instances"]["web-app"]["last_verified"] != old
    assert (
        stored["instances"]["web-app-cryptography"]["last_verified"] == old
    )


def test_standing_lifecycle_alert_and_resolution(tmp_path: Path) -> None:
    first = finding_report()
    code, cfg, state = run_once(tmp_path, notify=True, value=first)
    assert code == 0
    assert len(state["notify"]) == 1
    state_dir = Path(cfg["state_dir"])
    key = "web-app:Possible issue in Acme Web App"
    standing = json.loads((state_dir / "standing.json").read_text())
    assert standing[key]["first_seen"]
    assert standing[key]["last_checked"]
    assert standing[key]["fingerprint"] == orchestrate._fingerprint(first.findings[0])
    snapshot = json.loads((state_dir / "inventory.json").read_text())
    assert snapshot["epoch"] == orchestrate.CURRENT_EPOCH
    assert snapshot["inventory"]["schema_version"] == 1

    code, cfg, state = run_once(tmp_path, notify=True, value=finding_report())
    assert code == 0
    assert state["notify"] == []
    assert json.loads((state_dir / "standing.json").read_text())[key]["first_seen"] == (
        standing[key]["first_seen"]
    )

    clear = SecurityReport.model_validate(
        report_payload(
            assessment="no_actionable_findings",
            findings=[],
            checked_component_ids=["web-app"],
        )
    )
    code, cfg, state = run_once(tmp_path, notify=True, value=clear)
    assert code == 0
    assert key in json.loads((state_dir / "standing.json").read_text())
    assert state["notify"] == []
    code, cfg, state = run_once(tmp_path, notify=True, value=clear,
                                resolutions={key: "Verified fixed release"})
    assert code == 0
    assert len(state["notify"]) == 1
    assert "1 resolved" in state["notify"][0]["body"]
    assert "Resolved" in state["notify"][0]["body"]
    archive = json.loads((state_dir / "latest.json").read_text())
    assert archive["resolved_findings"][0]["component"] == "web-app"
    assert archive["resolved_findings"][0]["resolution"]
    assert archive["resolved_findings"][0]["resolved_at"].endswith("+00:00")
    assert json.loads((state_dir / "standing.json").read_text()) == {}
    assert json.loads((state_dir / "notified.json").read_text()) == {}

    code, cfg, state = run_once(tmp_path, notify=True, value=finding_report())
    assert code == 0
    assert len(state["notify"]) == 1


def test_manual_run_does_not_mutate_standing_or_snapshot(tmp_path: Path) -> None:
    code, cfg, _ = run_once(tmp_path, notify=True, value=finding_report())
    assert code == 0
    state_dir = Path(cfg["state_dir"])
    standing_before = (state_dir / "standing.json").read_text()
    snapshot_before = (state_dir / "inventory.json").read_text()
    notified_before = (state_dir / "notified.json").read_text()

    clear = SecurityReport.model_validate(
        report_payload(
            assessment="no_actionable_findings",
            findings=[],
            checked_component_ids=["web-app"],
        )
    )
    code, cfg, state = run_once(tmp_path, notify=False, value=clear)
    assert code == 0
    assert state["notify"] == []
    assert (state_dir / "standing.json").read_text() == standing_before
    assert (state_dir / "inventory.json").read_text() == snapshot_before
    assert (state_dir / "notified.json").read_text() == notified_before
    assert "resolved_findings" not in json.loads((state_dir / "latest.json").read_text())


def test_manual_run_creates_no_state_files(tmp_path: Path) -> None:
    code, cfg, _ = run_once(tmp_path)
    assert code == 0
    state_dir = Path(cfg["state_dir"])
    for name in (
        "standing.json",
        "notified.json",
        "dependabot.json",
        "coverage_notified.json",
        "inventory.json",
        "verification.json",
    ):
        assert not (state_dir / name).exists(), name


def test_archive_finding_maps_optional_fields(tmp_path: Path) -> None:
    value = finding_report(
        title="Widget flaw",
        status="confirmed",
        severity="high",
        advisory="CVE-2026-9999",
        installed_version="2.4.1",
        affected_versions="<2.5",
        fixed_version="2.5",
        exploited="yes",
        confidence="high",
    )
    code, cfg, _ = run_once(tmp_path, value=value)
    assert code == 0
    finding = json.loads((Path(cfg["state_dir"]) / "latest.json").read_text())[
        "findings"
    ][0]
    assert finding["component"] == "web-app"
    assert finding["priority"] == "act_now"
    assert finding["status"] == "confirmed"
    assert finding["advisory"] == "CVE-2026-9999"
    assert finding["installed_version"] == "2.4.1"
    assert finding["affected_versions"] == "<2.5"
    assert finding["fixed_version"] == "2.5"
    assert finding["exploited"] == "yes"
    assert finding["confidence"] == "high"


def test_archive_finding_uses_fallbacks(tmp_path: Path) -> None:
    value = finding_report(
        title="Widget flaw",
        status="confirmed",
        severity="medium",
    )
    code, cfg, _ = run_once(tmp_path, value=value)
    assert code == 0
    finding = json.loads((Path(cfg["state_dir"]) / "latest.json").read_text())[
        "findings"
    ][0]
    assert finding["advisory"] == "not stated"
    assert finding["installed_version"] == "2.4.1"
    assert finding["affected_versions"] == "not stated"
    assert finding["fixed_version"] == "not stated"
    assert finding["exploited"] == "unknown"
    assert finding["confidence"] == "high"
    assert finding["priority"] == "update_soon"


def test_archive_critical_possible_never_monitors(tmp_path: Path) -> None:
    value = finding_report(title="Critical maybe", status="possible", severity="critical")
    code, cfg, _ = run_once(tmp_path, value=value)
    assert code == 0
    finding = json.loads((Path(cfg["state_dir"]) / "latest.json").read_text())[
        "findings"
    ][0]
    assert finding["priority"] == "update_soon"


def test_latest_json_satisfies_dashboard_contract(tmp_path: Path) -> None:
    code, cfg, _ = run_once(tmp_path)
    assert code == 0
    latest = json.loads((Path(cfg["state_dir"]) / "latest.json").read_text())

    dashboard = dashboard_module()
    dashboard._validate_report(latest)
    dashboard._validate_transport_safe(latest)

    tampered = json.loads(json.dumps(latest))
    tampered["findings"][0]["status"] = "bogus"
    with pytest.raises(dashboard._InvalidReport):
        dashboard._validate_report(tampered)


def test_invalid_optional_enum_is_rejected() -> None:
    payload = json.loads(json.dumps(report_payload()))
    payload["findings"][0]["exploited"] = "maybe"
    with pytest.raises(ValidationError, match="exploited"):
        SecurityReport.model_validate(payload)


def test_research_repair_message_includes_receipt_urls(tmp_path: Path) -> None:
    research = tmp_path / "research.jsonl"
    research.write_text(
        json.dumps(
            {
                "type": "finding",
                "component_id": "odroid-systemd",
                "sources": ["https://security-tracker.debian.org/tracker/CVE-2026-15059"],
            }
        )
        + "\n"
    )
    facts = {
        "components": {
            "odroid-systemd": {
                "advisories": [
                    {"url": "https://osv.dev/vulnerability/DEBIAN-CVE-2026-15059"},
                    {"url": "https://osv.dev/vulnerability/DEBIAN-CVE-2026-16742"},
                ]
            }
        }
    }
    error = orchestrate.OrchestrateError(
        "Report validation failed: research line 1 cites URLs not present in its "
        "cited evidence"
    )
    message = orchestrate._research_repair_message(error, research, facts)
    assert "Line 1:" in message
    assert "Receipt URLs for odroid-systemd" in message
    assert "https://osv.dev/vulnerability/DEBIAN-CVE-2026-15059" in message
    assert "copy verbatim" in message


def test_published_summary_only_reports_verified_resolutions(tmp_path):
    first = finding_report()
    _, cfg, _ = run_once(tmp_path, notify=True, value=first)
    state_dir = Path(cfg["state_dir"])
    key = orchestrate._finding_key(first.findings[0])
    clear = SecurityReport.model_validate(
        report_payload(
            assessment="no_actionable_findings",
            findings=[],
            summary="Closed: all seven old issues",
        )
    )
    changed = json.loads(json.dumps(CLEAN_INVENTORY))
    changed["components"][0]["version"] = "2.4.2"
    for verified in (False, True):
        _, _, calls = run_once(
            tmp_path,
            notify=True,
            value=clear,
            inventory=changed,
            resolutions={key: "Verified update"} if verified else {},
        )
        latest = json.loads((state_dir / "latest.json").read_text())
        rendered = (state_dir / "latest.md").read_text()
        assert "all seven" not in latest["summary"] and "all seven" not in rendered
        assert (
            latest["notification"]["resolved"]
            == len(latest.get("resolved_findings", []))
            == int(verified)
        )
        assert f"{int(verified)} resolved" in latest["summary"]
        assert latest["summary"] in rendered
        assert len(calls["notify"]) == int(verified)
        assert latest["assessment"] == (
            "no_actionable_findings" if verified else "inconclusive"
        )
        if not verified:
            assert "awaiting verification: 1" in latest["summary"]
        dashboard_module()._validate_report(latest)
        dashboard_module()._validate_transport_safe(latest)


def test_a_new_fix_is_notified_once(tmp_path: Path) -> None:
    checks = {
        "errors": [],
        "receipts": {
            "queries": [
                {
                    "name": "cryptography",
                    "queried": "cryptography",
                    "version": "48.0.1",
                    "ecosystem": "PyPI",
                    "origin": "web-app",
                    "status": "ok",
                    "advisories": ["GHSA-aaaa-bbbb-cccc"],
                }
            ],
            "advisory_details": {
                "GHSA-aaaa-bbbb-cccc": {
                    "releases": {"PyPI|cryptography": {"fixed": "49.0", "priority": "low"}}
                }
            },
        },
    }
    code, cfg, state = run_once(tmp_path, notify=True, checks=checks)
    assert code == 0
    latest = json.loads((Path(cfg["state_dir"]) / "latest.json").read_text())
    assert latest["package_updates"][0]["fixed_versions"] == ["49.0"]
    assert "New fix: cryptography (PyPI)" in state["notify"][-1]["body"]
    sent = len(state["notify"])
    run_once(tmp_path, notify=True, checks=checks, notifier=lambda *_: state["notify"].append(_))
    assert not any("New fix" in str(item) for item in state["notify"][sent:])


def test_an_exploited_flaw_is_never_set_aside(tmp_path: Path) -> None:
    """The product filter misses names; the full list still counts."""
    checks = {
        "errors": [],
        "kev_ids": ["CVE-2026-10000"],
        "receipts": {
            "queries": [
                {
                    "name": "cryptography", "queried": "cryptography",
                    "version": "48.0.1", "ecosystem": "PyPI", "origin": "web-app",
                    "status": "ok", "advisories": ["CVE-2026-10000"],
                }
            ],
            "advisory_details": {
                "CVE-2026-10000": {
                    "releases": {"PyPI|cryptography": {"fixed": "", "priority": "low"}}
                }
            },
        },
    }
    _, cfg, _ = run_once(tmp_path, checks=checks)
    run_dir = next((Path(cfg["state_dir"]) / "runs").iterdir())
    facts = json.loads((run_dir / "facts.json").read_text())
    rows = [r for e in facts["components"].values() for r in e["advisories"]]
    assert [(r.get("exploited"), r.get("quiet")) for r in rows] == [(True, None)]


def test_only_distribution_flaws_are_quiet(tmp_path: Path) -> None:
    """A malicious release has neither a fix nor a rating."""
    unrated = {"releases": {
        "PyPI|cryptography": {"fixed": "", "priority": ""},
        "Debian:13|openssl": {"fixed": "", "priority": "not yet assigned"},
    }}
    row = {"status": "ok", "advisories": ["MAL-2026-1"]}
    checks = {
        "errors": [],
        "kev_ids": [],
        "receipts": {
            "queries": [
                dict(row, name="cryptography", queried="cryptography", version="48.0.1",
                     ecosystem="PyPI", origin="web-app"),
                dict(row, name="openssl", queried="openssl", version="3.0.13",
                     ecosystem="Debian:13", origin="host:main"),
            ],
            "advisory_details": {"MAL-2026-1": unrated},
        },
    }
    _, cfg, _ = run_once(tmp_path, checks=checks)
    run_dir = next((Path(cfg["state_dir"]) / "runs").iterdir())
    facts = json.loads((run_dir / "facts.json").read_text())
    quiet = {
        component_id: [r.get("quiet") for r in entry["advisories"]]
        for component_id, entry in facts["components"].items()
        if entry["advisories"]
    }
    assert quiet == {"web-app-cryptography": [None], "main-openssl": [True]}


def test_an_incomplete_report_is_announced_and_keeps_the_baseline(tmp_path: Path) -> None:
    run_once(tmp_path, notify=True)
    cfg = config(tmp_path)
    store = Path(cfg["state_dir"])
    for name in ("inventory.json", "notified.json", "standing.json"):
        (store / name).unlink()
    # Back-dated, so that advancing an entry would show.
    ledger = json.loads((store / "verification.json").read_text())
    for entry in ledger["instances"].values():
        entry["last_verified"] = "2026-01-01T00:00:00+00:00"
    (store / "verification.json").write_text(json.dumps(ledger))
    collector, state = fake_collector(None, None, None, None)
    validator = fake_validator()
    code = orchestrate.run(
        cfg,
        True,
        collector=collector,
        runner=fake_runner(),
        validator=lambda *args, **kwargs: replace(validator(*args, **kwargs), incomplete=True),
        notifier=collector.notify,
    )
    latest = json.loads((store / "latest.json").read_text())
    assert code == 2
    assert any("ran out of time" in text for text in latest["limitations"])
    assert "ran out of time" in state["notify"][0]["body"]
    standing = json.loads((store / "standing.json").read_text())
    # The instance may be only partly reviewed, so it stays due.
    assert standing and all(item["review_signature"] is None for item in standing.values())
    assert not (store / "inventory.json").exists()
    assert json.loads((store / "verification.json").read_text()) == ledger
