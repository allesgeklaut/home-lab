"""Audit archived JSONL records even when some fail schema validation."""

import argparse
import json
from pathlib import Path

from .inventory import load_inventory
from .review import verify_references
from .runner_validate import (
    ReportInputError,
    _load_events,
    _load_research,
    _reconstruct,
    _text_content,
    derive_evidence_ids,
    normalize_url,
    record_facts_receipts,
)
from .validation import ReportValidationError, validate_report


def metrics(events):
    """Measure accepted work using recorded SDK results, never model narration."""
    names = {}
    first_saved = None
    first_turn = None
    started = None
    elapsed = 0
    compactions = 0
    errors = 0
    usage = {}
    saved = set()
    for event in events:
        kind = event.get("type")
        data = event.get("data") or {}
        if not isinstance(data, dict):
            continue
        stamp = event.get("created")
        if kind == "session.execution.started" and started is None:
            started = stamp
        if started and stamp:
            elapsed = round((stamp - started) / 1000, 1)
        if kind == "session.execution.succeeded" and first_turn is None:
            first_turn = elapsed
        if kind == "session.usage.updated":
            usage = data.get("tokens", {})
        if kind == "session.compaction.ended":
            compactions += 1
        if kind == "session.tool.input.started":
            names[data["id"]] = data["name"]
        if names.get(data.get("id")) not in {
            "submit_findings", "record_review", "finish_review"
        }:
            continue
        if kind == "session.tool.failed":
            errors += 1
            continue
        if kind != "session.tool.success":
            continue
        try:
            reply = json.loads(_text_content(data.get("content")))
        except ValueError:
            continue
        errors += int("error" in reply)
        for item in reply.get("items", []):
            if "accepted" in item:
                saved.add(item["accepted"])
                if first_saved is None:
                    first_saved = elapsed
            errors += int("error" in item)
    return {
        "elapsed_seconds": elapsed,
        "first_turn_seconds": first_turn,
        "first_saved_seconds": first_saved,
        "accepted_findings": len(saved),
        "submission_errors": errors,
        "compactions": compactions,
        "tokens": usage,
    }


def diagnose(root: Path):
    inventory = load_inventory(root / "inventory.json")
    events = _load_events(root / "events.jsonl")
    reconstruction = _reconstruct(events, inventory)
    ledger = reconstruction.ledger
    facts = json.loads((root / "facts.json").read_text())
    errors = []
    journal = root / "review.json"
    if journal.exists():
        try:
            verify_references(json.loads(journal.read_text()), ledger, facts)
        except ReportInputError as error:
            errors.append(str(error))
    record_facts_receipts(ledger, facts)
    eligible = ledger.urls_for(ledger.evidence_ids)
    path = root / "research.jsonl"
    if not path.exists():
        return {
            "metrics": metrics(events),
            "searches": reconstruction.successful,
            "errors": [*errors, "Missing research.jsonl"],
        }
    try:
        report, lines = _load_research(path, inventory)
        derive_evidence_ids(report, ledger)
        validate_report(report, inventory, ledger, finding_lines=lines)
    except (ReportInputError, ReportValidationError) as error:
        errors.append(str(error))
    citations = []
    for line, raw in enumerate(path.read_text().splitlines(), 1):
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(item, dict) or not isinstance(item.get("sources"), list):
            continue
        for source in item["sources"]:
            url = normalize_url(str(source))
            if url not in eligible:
                reason = (
                    "embedded link only"
                    if url in reconstruction.embedded
                    else "unrecorded"
                )
                citations.append({"line": line, "source": source, "reason": reason})
    return {
        "errors": errors,
        "unsupported": citations,
        "searches": reconstruction.successful,
        "metrics": metrics(events),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(diagnose(parser.parse_args().archive), indent=2))
