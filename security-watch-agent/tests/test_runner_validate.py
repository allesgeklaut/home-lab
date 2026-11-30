from __future__ import annotations

import json
from pathlib import Path

import pytest

from security_watch.runner_validate import _rebind, _reconstruct, main
from security_watch.validation import ReportValidationError, validate_report

from .helpers import (
    INVENTORY,
    URL1,
    URL2,
    inventory,
    report,
    report_payload,
)


def _started(call_id: str, name: str = "websearch") -> dict:
    return {
        "id": f"evt-{call_id}",
        "type": "session.tool.input.started",
        "data": {"id": call_id, "name": name, "unknown": True},
        "unknown": {"ignored": True},
    }


def _called(call_id: str, query: str) -> dict:
    return {
        "type": "session.tool.called",
        "data": {"id": call_id, "input": {"query": query}},
    }


def _success(call_id: str, results: list[tuple[str, str]]) -> dict:
    text = "\n".join(f"## [{title}]({url})" for title, url in results)
    return {
        "type": "session.tool.success",
        "data": {
            "id": call_id,
            "content": [{"type": "text", "text": text}],
            "metadata": {"provider": "synthetic", "truncated": False},
        },
    }


def _search(call_id: str, query: str, results: list[tuple[str, str]]) -> list[dict]:
    return [_started(call_id), _called(call_id, query), _success(call_id, results)]


def _run(
    tmp_path: Path,
    capsys,
    report: dict | None = None,
    *,
    report_text: str | None = None,
    events: list[dict] | None = None,
    event_tail: str | None = None,
    inventory: dict | None = None,
    inventory_text: str | None = None,
    mandates: list[str] | None = None,
) -> tuple[int, dict | None, str]:
    report_path = tmp_path / "report.json"
    report_path.write_text(
        report_text if report_text is not None else json.dumps(report)
    )
    inventory_path = tmp_path / "inventory.json"
    inventory_path.write_text(
        inventory_text
        if inventory_text is not None
        else json.dumps(inventory if inventory is not None else INVENTORY)
    )

    argv = [
        "--report",
        str(report_path),
        "--inventory",
        str(inventory_path),
    ]
    if events is not None:
        events_path = tmp_path / "events.jsonl"
        text = "\n".join(json.dumps(event) for event in events)
        if text:
            text += "\n"
        if event_tail is not None:
            text += event_tail
        events_path.write_text(text)
        argv += ["--events", str(events_path)]
    for mandate in mandates or []:
        argv += ["--mandate", mandate]

    code = main(argv)
    captured = capsys.readouterr()
    payload = json.loads(captured.out) if captured.out.strip() else None
    return code, payload, captured.err


def test_valid_report_with_events_passes(tmp_path, capsys) -> None:
    events = _search(
        "call-1",
        "Acme Web App advisory",
        [("Web App advisory", URL1), ("API cross-reference", URL2)],
    )
    events.append(
        {"type": "session.tool.progress", "data": {"id": "call-1", "unknown": True}}
    )

    code, payload, stderr = _run(tmp_path, capsys, report_payload(), events=events)

    assert code == 0
    assert stderr == ""
    assert payload == {
        "valid": True,
        "errors": [],
        "searches_attempted": 1,
        "searches_successful": 1,
        "evidence_entries": 2,
        "rebound_evidence_ids": 3,
        "unattributed_searches": 0,
        "degraded": [],
    }


def test_valid_all_clear_with_full_attribution(tmp_path, capsys) -> None:
    events = [
        *_search(
            "call-1",
            "Acme Web App advisory",
            [("Web App advisory", URL1), ("API cross-reference", URL2)],
        ),
        *_search(
            "call-2",
            "Acme API advisory",
            [("Web App advisory", URL1), ("API advisory", URL2)],
        ),
        *_search(
            "call-3",
            "Acme Edge Proxy advisory",
            [("Web App advisory", URL1), ("API advisory", URL2)],
        ),
    ]
    report = report_payload(
        assessment="no_actionable_findings",
        findings=[],
        checked_component_ids=["web-app", "api-service", "edge-proxy"],
        evidence_ids=["E1", "E2"],
        sources=[URL1, URL2],
    )

    code, payload, _ = _run(tmp_path, capsys, report, events=events)

    assert code == 0
    assert payload is not None
    assert payload["valid"] is True
    assert payload["searches_attempted"] == 3
    assert payload["searches_successful"] == 3
    assert payload["evidence_entries"] == 2
    assert payload["unattributed_searches"] == 0
    assert payload["degraded"] == []


def test_ledger_evidence_ids_follow_success_order() -> None:
    events = [
        _started("call-a"),
        _called("call-a", "Acme Web App advisory"),
        _started("call-b"),
        _called("call-b", "Acme API advisory"),
        _success("call-b", [("API advisory", URL2)]),
        _success("call-a", [("Web App advisory", URL1)]),
    ]

    reconstruction = _reconstruct(events, inventory())

    assert [item.evidence_id for item in reconstruction.ledger.evidence] == ["E1", "E2"]
    assert [item.url for item in reconstruction.ledger.evidence] == [URL2, URL1]


def test_rebind_by_url_repairs_model_numbering(tmp_path, capsys) -> None:
    events = _search(
        "call-1",
        "Acme Web App advisory",
        [("Web App advisory", URL1), ("API cross-reference", URL2)],
    )
    payload = report_payload()
    payload["findings"][0]["sources"] = [URL2]
    payload["findings"][0]["evidence_ids"] = ["E1"]
    payload["evidence_ids"] = ["E2", "E1"]

    code, output, _ = _run(tmp_path, capsys, payload, events=events)

    assert code == 0
    assert output is not None
    assert output["valid"] is True
    assert output["rebound_evidence_ids"] == 3


def test_rebind_keeps_unknown_url_citation(tmp_path, capsys) -> None:
    events = _search("call-1", "Acme Web App advisory", [("Web App advisory", URL1)])
    payload = report_payload()
    payload["findings"][0]["sources"] = [URL2]
    payload["findings"][0]["evidence_ids"] = ["E1"]
    payload["evidence_ids"] = ["E1"]
    payload["sources"] = [URL1, URL2]

    code, output, _ = _run(tmp_path, capsys, payload, events=events)

    assert code == 1
    assert output is not None
    assert output["valid"] is False
    assert output["rebound_evidence_ids"] == 0
    assert any("not present in its cited" in error for error in output["errors"])

    reconstruction = _reconstruct(events, inventory())
    model = report(**payload)
    assert _rebind(model, reconstruction.ledger) == 0
    assert model.findings[0].evidence_ids == ["E1"]


def test_rebind_caps_distinct_urls() -> None:
    urls = [f"https://advisories.example.test/bulk-{index:02d}" for index in range(1, 41)]
    events = _search(
        "call-1",
        "Acme Web App advisory",
        [(f"Result {index}", url) for index, url in enumerate(urls, start=1)],
    )
    payload = report_payload()
    payload["findings"][0]["sources"] = urls[:8]
    payload["findings"][0]["evidence_ids"] = [f"E{index}" for index in range(8, 0, -1)]
    payload["evidence_ids"] = [f"E{index}" for index in range(40, 0, -1)]
    payload["sources"] = urls

    reconstruction = _reconstruct(events, inventory())
    model = report(**payload)
    assert _rebind(model, reconstruction.ledger) == 48
    assert len(model.evidence_ids) == 40
    assert len(model.findings[0].evidence_ids) == 8
    assert model.evidence_ids == [f"E{index}" for index in range(1, 41)]
    assert model.findings[0].evidence_ids == [f"E{index}" for index in range(1, 9)]


def test_rebind_skips_partial_repair() -> None:
    events = _search(
        "call-1",
        "Acme Web App advisory",
        [("Web App advisory", URL1), ("API cross-reference", URL2)],
    )
    unknown = "https://advisories.example.test/not-in-ledger"
    payload = report_payload()
    payload["findings"][0]["sources"] = [URL2, unknown]
    payload["findings"][0]["evidence_ids"] = ["E1", "E2"]
    payload["evidence_ids"] = ["E1", "E2"]
    payload["sources"] = [URL1, URL2]

    reconstruction = _reconstruct(events, inventory())
    model = report(**payload)
    assert _rebind(model, reconstruction.ledger) == 2
    assert model.findings[0].evidence_ids == ["E1", "E2"]
    with pytest.raises(ReportValidationError, match="finding 1 cites URLs not present"):
        validate_report(model, inventory(), reconstruction.ledger)


def test_truncated_last_event_line_is_tolerated(tmp_path, capsys) -> None:
    events = [
        *_search("call-1", "Acme Web App advisory", [("Web App advisory", URL1)]),
        _started("call-2"),
        _called("call-2", "Acme API advisory"),
    ]

    code, payload, _ = _run(
        tmp_path,
        capsys,
        report_payload(evidence_ids=["E1"], sources=[URL1]),
        events=events,
        event_tail=(
            '{"type": "session.tool.success", "data": '
            '{"id": "call-2", "content": ['
        ),
    )

    assert code == 0
    assert payload is not None
    assert payload["valid"] is True
    assert payload["searches_attempted"] == 2
    assert payload["searches_successful"] == 1
    assert payload["evidence_entries"] == 1
    assert payload["degraded"] == []


def test_unknown_tool_events_are_ignored(tmp_path, capsys) -> None:
    events = [
        _started("call-read", "read"),
        _called("call-read", "Acme API advisory"),
        _success("call-read", [("API advisory", URL2)]),
        *_search("call-web", "Acme Web App advisory", [("Web App advisory", URL1)]),
    ]

    code, payload, _ = _run(
        tmp_path,
        capsys,
        report_payload(evidence_ids=["E1"], sources=[URL1]),
        events=events,
    )

    assert code == 0
    assert payload is not None
    assert payload["valid"] is True
    assert payload["searches_attempted"] == 1
    assert payload["searches_successful"] == 1
    assert payload["evidence_entries"] == 1


def test_started_without_success_is_attempted_not_successful(tmp_path, capsys) -> None:
    events = [
        *_search("call-1", "Acme Web App advisory", [("Web App advisory", URL1)]),
        _started("call-2"),
        _called("call-2", "Acme API advisory"),
    ]

    code, payload, _ = _run(
        tmp_path,
        capsys,
        report_payload(evidence_ids=["E1"], sources=[URL1]),
        events=events,
    )

    assert code == 0
    assert payload is not None
    assert payload["valid"] is True
    assert payload["searches_attempted"] == 2
    assert payload["searches_successful"] == 1
    assert payload["evidence_entries"] == 1


def test_report_citing_missing_evidence_is_rejected(tmp_path, capsys) -> None:
    events = _search("call-1", "Acme Web App advisory", [("Web App advisory", URL1)])
    report = report_payload(evidence_ids=["E1", "E2"], sources=[URL1, URL2])

    code, payload, _ = _run(tmp_path, capsys, report, events=events)

    assert code == 1
    assert payload is not None
    assert payload["valid"] is False
    assert any("not recorded by the search tool" in error for error in payload["errors"])


def test_all_clear_requires_search_for_every_component(tmp_path, capsys) -> None:
    events = [
        *_search(
            "call-1",
            "Acme Web App advisory",
            [("Web App advisory", URL1), ("API cross-reference", URL2)],
        ),
        *_search(
            "call-2",
            "Acme API advisory",
            [("Web App advisory", URL1), ("API advisory", URL2)],
        ),
    ]
    report = report_payload(
        assessment="no_actionable_findings",
        findings=[],
        checked_component_ids=["web-app", "api-service", "edge-proxy"],
        evidence_ids=["E1", "E2"],
        sources=[URL1, URL2],
    )

    code, payload, _ = _run(tmp_path, capsys, report, events=events)

    assert code == 1
    assert payload is not None
    assert payload["valid"] is False
    assert payload["degraded"] == []
    joined = " ".join(payload["errors"])
    assert "every inventory component" in joined
    assert "edge-proxy" in joined


def test_no_events_is_degraded_but_still_validates(tmp_path, capsys) -> None:
    code, payload, _ = _run(tmp_path, capsys, report_payload())

    assert code == 1
    assert payload is not None
    assert payload["valid"] is False
    assert payload["searches_attempted"] == 0
    assert payload["searches_successful"] == 0
    assert payload["evidence_entries"] == 0
    assert payload["rebound_evidence_ids"] == 0
    assert payload["degraded"]
    assert "no events log supplied" in payload["degraded"][0]
    assert "URL-presence checks not performed" in payload["degraded"][0]
    assert any("not recorded by the search tool" in error for error in payload["errors"])


def test_events_without_result_urls_report_degradation(tmp_path, capsys) -> None:
    events = [
        _started("call-1"),
        _called("call-1", "Acme Web App advisory"),
        {
            "type": "session.tool.success",
            "data": {
                "id": "call-1",
                "content": [{"type": "text", "text": "No results found."}],
            },
        },
    ]
    report = report_payload(
        assessment="inconclusive",
        findings=[],
        checked_component_ids=[],
        evidence_ids=[],
        sources=[],
    )

    code, payload, _ = _run(tmp_path, capsys, report, events=events)

    assert code == 0
    assert payload is not None
    assert payload["valid"] is True
    assert payload["searches_successful"] == 1
    assert payload["evidence_entries"] == 0
    assert payload["degraded"]
    assert "no extractable URLs" in payload["degraded"][0]


def test_unattributed_search_is_recorded_and_reported(tmp_path, capsys) -> None:
    events = _search(
        "call-1",
        "mystery package security advisory",
        [("Mystery advisory", URL1)],
    )
    report = report_payload(
        assessment="inconclusive",
        findings=[],
        checked_component_ids=[],
        evidence_ids=[],
        sources=[],
    )

    code, payload, _ = _run(tmp_path, capsys, report, events=events)

    assert code == 0
    assert payload is not None
    assert payload["valid"] is True
    assert payload["unattributed_searches"] == 1
    assert payload["evidence_entries"] == 1
    assert payload["degraded"] == []


def test_invalid_report_json_exits_2(tmp_path, capsys) -> None:
    code, payload, stderr = _run(
        tmp_path,
        capsys,
        report_text='{"assessment": ',
    )

    assert code == 2
    assert payload is None
    assert "not valid JSON" in stderr


def test_wrong_report_schema_exits_2(tmp_path, capsys) -> None:
    code, payload, stderr = _run(
        tmp_path,
        capsys,
        report_payload(assessment="not-an-assessment"),
    )

    assert code == 2
    assert payload is None
    assert "SecurityReport" in stderr


@pytest.mark.parametrize(
    "bad_inventory",
    [
        "{not json",
        json.dumps({"schema_version": 1, "environment": "test", "components": []}),
    ],
)
def test_bad_inventory_exits_2(tmp_path, capsys, bad_inventory: str) -> None:
    code, payload, stderr = _run(
        tmp_path,
        capsys,
        report_payload(),
        inventory_text=bad_inventory,
    )

    assert code == 2
    assert payload is None
    assert "inventory" in stderr


def test_mandated_queries_pass_case_insensitive(tmp_path, capsys) -> None:
    events = _search(
        "call-1",
        "Acme Web App advisory",
        [("Web App advisory", URL1), ("API cross-reference", URL2)],
    )
    code, payload, _ = _run(
        tmp_path,
        capsys,
        report_payload(),
        events=events,
        mandates=["web app ADV", "ACME WEB"],
    )

    assert code == 0
    assert payload["valid"] is True
    assert payload["mandated_queries"] == ["web app ADV", "ACME WEB"]
    assert payload["missing_mandates"] == []


def test_missing_mandated_query_is_a_contract_error(tmp_path, capsys) -> None:
    events = _search(
        "call-1",
        "Acme Web App advisory",
        [("Web App advisory", URL1), ("API cross-reference", URL2)],
    )
    code, payload, _ = _run(
        tmp_path,
        capsys,
        report_payload(assessment="no_actionable_findings", findings=[]),
        events=events,
        mandates=["recent CVE advisories"],
    )

    assert code == 1
    assert payload["valid"] is False
    assert payload["missing_mandates"] == ["recent CVE advisories"]
    assert any("mandated news search missing" in error for error in payload["errors"])


def test_mandate_requires_a_successful_search(tmp_path, capsys) -> None:
    events = [
        _started("call-1"),
        _called("call-1", "Acme Web App advisory"),
    ]
    code, payload, _ = _run(
        tmp_path,
        capsys,
        report_payload(),
        events=events,
        mandates=["web app advisory"],
    )

    assert code == 1
    assert payload["missing_mandates"] == ["web app advisory"]
