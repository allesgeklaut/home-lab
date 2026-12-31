"""Run-local review tools. Only the parent process writes accepted records."""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .evidence import normalize_url
from .groups import notable
from .identity import advisory_ids, clean_title, finding_key
from .inventory import load_inventory
from .models import Finding, ReportOverview
from .prune import runtime_package
from .runner_validate import (
    ReportInputError,
    _results,
    _text_content,
    _validation_summary,
)
from .storage import atomic_json, atomic_text


def reference(prefix, *parts):
    return prefix + hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:10]


def verify_references(state, search_ledger, facts):
    """Rebuild both reference namespaces before merging identical source URLs."""
    searches = {reference("S", item.url): item.url for item in search_ledger.evidence}
    rows = [
        (cid, row["id"], row["url"])
        for cid, entry in (facts or {}).get("components", {}).items()
        if entry.get("receipt_status") != "error"
        for row in entry.get("advisories") or []
        if normalize_url(row["url"])
    ]
    # A reference holds for every instance that lists the same advisory.
    listing: dict[tuple, set] = {}
    for cid, advisory, url in rows:
        listing.setdefault((advisory, url), set()).add(cid)
    receipts = {
        reference("R", cid, advisory, url): listing[(advisory, url)]
        for cid, advisory, url in rows
    }
    errors = []
    for key, finding in state["findings"].items():
        for ref in finding["evidence_refs"]:
            if ref in searches and searches[ref] == state["searches"].get(ref):
                continue
            if finding["component_id"] in receipts.get(ref, ()):
                continue
            errors.append(f"{key} has unverified reference {ref}")
    if errors:
        raise ReportInputError("; ".join(errors))


def annotate(facts, standing):
    for component, entry in facts["components"].items():
        for item in entry.get("advisories") or []:
            item["ref"] = reference("R", component, item["id"], item["url"])
    for i, item in enumerate(standing, 1):
        item["standing_id"] = f"W{i}"


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    checked_component_ids: list[str] = Field(default_factory=list)
    disclosures: dict[str, str] = Field(
        default_factory=dict, description="Exact component ID to limitation"
    )
    standing_id: str | None = None
    disposition: Literal[
        "still_affected", "fixed", "not_affected", "uncertain", "not_reviewed"
    ] | None = None
    verified_version: str | None = Field(
        default=None, description="Exact current inventory version for fixed or not_affected"
    )
    reason: str = Field(default="", max_length=1000)
    evidence_refs: list[str] = Field(default_factory=list)

    def closure_error(self, prior, inventory):
        if self.disposition not in {"fixed", "not_affected"}:
            return "No closure decision"
        component = inventory.get_component(prior["component_id"])
        if not component or component.version != self.verified_version:
            return "Closing an item requires the exact installed version"
        if self.disposition == "fixed" and prior.get("installed_version") in (
            None, "not stated", component.version
        ):
            return "No verified version change since the prior finding"
        if not self.reason.strip() or not self.evidence_refs:
            return "Closing an item requires a reason and search or fetch references"
        return None


def schemas():
    finding = Finding.model_json_schema()
    for key in ("installed_version", "evidence_ids", "sources"):
        del finding["properties"][key]
    finding["required"].remove("sources")
    finding["required"].append("evidence_refs")
    finding["properties"].update(
        evidence_refs={
            "type": "array",
            "minItems": 1,
            "maxItems": 8,
            "items": {"type": "string"},
        },
        replace_id={"type": "string", "description": "Existing F ID to correct"},
    )
    overview = ReportOverview.model_json_schema()
    del overview["properties"]["sources"]
    batch = {
        "type": "object",
        "required": ["findings"],
        "additionalProperties": False,
        "properties": {"findings": {"type": "array", "minItems": 1, "items": finding}},
    }
    return [
        {
            "name": "submit_findings",
            "input": batch,
            "description": "Save findings as you go. Use receipt refs for the same instance or search result refs. Each item is accepted separately.",
        },
        {
            "name": "record_review",
            "input": Review.model_json_schema(),
            "description": "Record checked_component_ids for instances actually checked, including standing reviews. Disclosures and findings alone do not advance verification. For still_affected also submit a finding. Only fixed (installed update) or not_affected (advisory does not apply) can close an item. Both require verified_version, reason and search or fetch refs. Unreviewed items stay open.",
        },
        {
            "name": "review_status",
            "input": {
                "type": "object",
                "properties": {
                    "source_filter": {
                        "type": "string",
                        "minLength": 2,
                        "description": "Optional substring of a URL, advisory or component ID to recall references",
                    }
                },
            },
            "description": "Recall progress or look up past source references after compaction.",
        },
        {
            "name": "finish_review",
            "input": overview,
            "description": "Submit final assessment after findings and coverage. Correct errors before finishing.",
        },
    ]


DOCKER_PACKAGES = {"docker-ce", "containerd.io"}
LOOKUP_LIMIT = 40  # references returned by one review_status lookup


def _meets_target(component, target):
    """Compare upstream releases when the target names this product's own.

    Docker's own packages only differ from the release by their suffix, so a
    newer patch on the recorded branch is enough.

    Kernels need a listed fix on the installed stable branch; other products
    need an explicit leading ">= release". Anything else stays undecided.
    """
    target = target or ""
    if component.name in DOCKER_PACKAGES:
        return _fixed_build(component, target)
    if component.name == "Linux kernel" or component.name.startswith("linux-image-"):
        installed = re.match(r"(?:\d+:)?(\d+)\.(\d+)\.(\d+)", component.version)
        if not installed:
            return False
        major, minor, patch = map(int, installed.groups())
        fixes = [
            int(fix) for fix in re.findall(rf"(?<![\d.]){major}\.{minor}\.(\d+)(?!\d|\.\d)", target)
        ]
        return bool(fixes) and patch >= max(fixes)
    minimum = re.match(
        rf"(?:{re.escape(component.name)}\s*)?>=\s*v?(\d+(?:\.\d+)+)(?![\w+~:-]|\.\w)",
        target,
        re.IGNORECASE,
    )
    installed = re.fullmatch(r"v?(\d+(?:\.\d+)+)", component.version)
    if not minimum or not installed:
        return False
    parts = [[int(n) for n in m[1].split(".")] for m in (installed, minimum)]
    width = max(map(len, parts))
    current, needed = (p + [0] * (width - len(p)) for p in parts)
    return current >= needed


def _same_page(url, urls):
    return url.split("://")[-1] in {other.split("://")[-1] for other in urls}


def _fixed_build(component, target):
    """Compare only stable patch releases on the same packaging branch."""
    installed = component.version
    if not target or target in {"unknown", "not stated"}:
        return False
    if installed == target:
        return True
    # Docker's repository adds a revision, a distribution and, for docker-ce,
    # an epoch.
    if component.name in DOCKER_PACKAGES:
        pattern = r"((?:\d+:)?\d+\.\d+\.)(\d+)"
        current = re.fullmatch(
            pattern + r"(?:-\d+~(?:debian|ubuntu)\.\d+(?:\.\d+)?~[a-z]+)?", installed
        )
    elif component.name == "nodejs":
        # NodeSource appends its own packaging revision to the upstream release.
        pattern = r"(\d+\.\d+\.)(\d+)"
        current = re.fullmatch(pattern + r"(?:-\d+nodesource\d+)?", installed)
    else:
        # Keep upstream, distro and revision prefix identical for Ubuntu updates.
        pattern = r"([\d.:+~-]+ubuntu\d+\.)(\d+)"
        current = re.fullmatch(pattern, installed)
    fixed = re.fullmatch(pattern, target)
    return bool(
        current
        and fixed
        and current[1] == fixed[1]
        and int(current[2]) >= int(fixed[2])
    )


def _package_fix(prior, inventory, ids, results, receipts, standing):
    """Match the cited fix threshold to the recorded target and installed package."""
    component = inventory.get_component(prior["component_id"])
    version = prior.get("fixed_version")
    if not version or version == "not stated":
        return False
    build = re.escape(version)
    if ids:
        for item in results:
            text = item.snippet.replace(r"\.", ".")
            if ids <= advisory_ids(item.title, item.url):
                if re.search(
                    rf"(?:^|[.!?]\s+)(?i:fixed in)\s+{build}(?=\.?(?:$|\s))", text
                ):
                    return True
            # The vendor announcement this item already cites may name the
            # fixed release in its headline without repeating the CVE.
            if (
                component.name == "nodejs"
                and _same_page(item.url, prior.get("sources", []))
                and re.match(rf"Node\.js {build} fixes\b", item.title)
            ):
                return True
            # Ubuntu notices list several releases. Bind the package and
            # version to the same table row in this cited notice.
            if item.url.startswith(
                "https://ubuntu.com/security/notices/USN-"
            ) and ids <= advisory_ids(text):
                name = re.escape(component.name)
                if re.search(
                    rf"^\|[^|\n]+\|\[{name}\]\([^)\n]+\)\s+[–-]\s+\[{build}\]",
                    text,
                    re.MULTILINE,
                ):
                    return True
        return False

    # Ubuntu notices group fixes by source package. Other CVEs for that
    # package can remain open after the notice itself leaves the receipts.
    notice = prior.get("advisory") or ""
    if not re.fullmatch(r"USN-\d+-\d+", notice):
        return False
    urls = prior.get("sources", [])
    if not any(url.endswith("/" + notice) for url in urls):
        return False
    if any(not advisory_ids(row) for row in receipts):
        return False
    if advisory_ids(*urls) & advisory_ids(*receipts):
        return False
    # A binary library and its source package may share the same notice.
    # Require the same installed build and fix target, never a prose mention.
    packages = {
        other.name
        for entry in standing
        if entry.get("advisory") == notice and entry.get("fixed_version") == version
        if (other := inventory.get_component(entry["component_id"])) is not None
        and other.ecosystem == "OS"
        and _fixed_build(other, version)
    }
    for item in results:
        upload = re.search(
            rf"([a-z0-9.+-]+) \({build}\) [a-z]+-security;", item.snippet
        )
        if upload and upload.group(1) in packages:
            return True
    return False


class Journal:
    def __init__(self, staging: Path, archive: Path, end: float):
        self.path = archive / "review.json"
        self.output = staging / "research.jsonl"
        self.end = end
        self.inventory = load_inventory(staging / "inventory.json")
        self.ids = set(self.inventory.component_ids())
        facts = json.loads((staging / "facts.json").read_text())
        standing = json.loads((staging / "standing.json").read_text())
        annotate(facts, standing)
        self.standing = {s["standing_id"]: s for s in standing}
        self.required = set()
        self.receipts = {}
        self.open_receipts = False  # any advisory that is not quiet
        self.receipt_errors = set()
        self.receipt_status = {}
        for cid, entry in facts["components"].items():
            self.receipt_status[cid] = entry.get("receipt_status")
            if entry.get("receipt_status") == "error":
                self.receipt_errors.add(cid)
            if entry.get("receipt_status") == "error" or (
                entry.get("receipt_status") == "affected" and notable(entry)
            ):
                self.required.add(cid)
            for item in entry.get("advisories") or []:
                self.receipts[item["ref"]] = (
                    cid,
                    item["id"],
                    normalize_url(item["url"]),
                )
                if not item.get("quiet"):
                    self.open_receipts = True
        self.state = (
            json.loads(self.path.read_text())
            if self.path.exists()
            else {
                "findings": {},
                "checked": [],
                "disclosures": {},
                "decisions": {},
                "searches": {},
                "overview": None,
            }
        )
        atomic_json(archive / "standing-input.json", standing)

    def save(self):
        s = self.state
        atomic_json(self.path, s)
        records = [
            dict(type="finding", **self.materialize(item))
            for item in s["findings"].values()
        ]
        records.append({"type": "coverage", "checked_component_ids": s["checked"]})
        if s["overview"]:
            records.append(dict(type="overview", **s["overview"]))
        atomic_text(self.output, "".join(json.dumps(r) + "\n" for r in records))

    def materialize(self, item):
        data = dict(item)
        refs = data.pop("evidence_refs", None)
        if not isinstance(refs, list) or not refs or len(refs) > 8:
            raise ValueError("Supply 1–8 evidence_refs")
        if data.keys() & {"installed_version", "evidence_ids", "sources"}:
            raise ValueError("Use evidence_refs only")
        urls = []
        for ref in refs:
            if not isinstance(ref, str):
                raise TypeError("Invalid reference")
            if ref in self.receipts:
                cid, advisory, url = self.receipts[ref]
                if cid != data.get("component_id") and (
                    (data.get("component_id"), advisory, url)
                    not in set(self.receipts.values())
                ):
                    raise ValueError(f"{ref} belongs to another instance")
                # Grouped distribution updates often name the lead CVE in
                # the title and enumerate the other fixes in the impact.
                text = " ".join(
                    data.get(field) or "" for field in
                    ("advisory", "title", "impact", "recommendation", "uncertainty")
                )
                ids = advisory_ids(text)
                # Lists headed "GHSA" sometimes omit the repeated prefix.
                # Only compare complete identifiers from this instance's receipt.
                if "GHSA" in text.upper():
                    for token in advisory_ids(advisory):
                        if token.startswith("GHSA-") and re.search(
                            rf"\b{re.escape(token[5:])}\b", text, re.IGNORECASE
                        ):
                            ids.add(token)
                if (
                    ids
                    and advisory_ids(advisory)
                    and not ids.intersection(advisory_ids(advisory))
                ):
                    raise ValueError(f"{ref} does not match the cited advisory")
            else:
                url = self.state["searches"].get(ref)
            if not url:
                raise ValueError(f"Unknown evidence reference {ref}")
            urls.append(url)
        return dict(data, sources=list(dict.fromkeys(urls)))

    def submit(self, raw):
        if not isinstance(raw, dict):
            raise TypeError("Expected finding object")
        item = dict(raw)
        replace = item.pop("replace_id", None)
        if isinstance(item.get("title"), str):
            item["title"] = clean_title(item["title"])
        findings = self.state["findings"]
        if replace is not None and (
            not isinstance(replace, str) or replace not in findings
        ):
            raise ValueError("Unknown replacement ID")
        finding = Finding.model_validate(self.materialize(item))
        if finding.component_id not in self.ids:
            raise ValueError("Unknown component")
        self.require_identifier(finding)
        identity = finding_key(finding.component_id, finding.title, finding.advisory)
        for key, old in findings.items():
            if old == item and (replace is None or replace == key):
                return key
            if key != replace and (
                identity
                == finding_key(old["component_id"], old["title"], old.get("advisory"))
                or (
                    old["component_id"] == finding.component_id
                    and old["title"].strip().lower() == finding.title.strip().lower()
                )
            ):
                raise ValueError(f"Duplicate of {key}, use replace_id")
        key = replace or f"F{len(findings) + 1}"
        findings[key] = item
        self.state["overview"] = None
        self.save()
        return key

    def require_identifier(self, finding):
        """An item without identifiers can never be matched or closed later."""
        if advisory_ids(finding.advisory, finding.title):
            return
        package = runtime_package(
            self.inventory, self.inventory.get_component(finding.component_id)
        )
        checked = package.id if package else finding.component_id
        status = self.receipt_status.get(checked)
        listed = sorted(
            advisory_ids(*(a for cid, a, _ in self.receipts.values() if cid == checked))
        )
        if status == "affected" and listed:
            raise ValueError(
                "Name the CVE or GHSA in advisory. The lookup for this instance "
                f"lists {', '.join(listed[:12])}"
            )
        if status == "clean":
            raise ValueError(
                "The lookup for this instance lists no advisories. Name the CVE "
                "or GHSA that affects it, or record a disclosure instead"
            )

    def record(self, data):
        review = Review.model_validate(data)
        if (set(review.checked_component_ids) | set(review.disclosures)) - self.ids:
            raise ValueError("Unknown component")
        if any(
            not v.strip() or len(k) + len(v) > 498
            for k, v in review.disclosures.items()
        ):
            raise ValueError(
                "Disclosure must be nonempty and fit 500 characters with ID"
            )
        if review.standing_id is not None or review.disposition is not None:
            if review.standing_id not in self.standing or not review.disposition:
                raise ValueError("Specify a known standing_id and disposition")
            if review.disposition in {"fixed", "not_affected"}:
                error = review.closure_error(self.standing[review.standing_id], self.inventory)
                if error:
                    raise ValueError(error)
                unknown = set(review.evidence_refs) - self.state["searches"].keys()
                if unknown:
                    raise ValueError(f"Unknown search or fetch references {sorted(unknown)}. Look up sources with review_status.")
            self.state["decisions"][review.standing_id] = review.model_dump()
        self.state["checked"] = sorted(
            set(self.state["checked"]) | set(review.checked_component_ids)
        )
        self.state["disclosures"].update(review.disclosures)
        self.state["overview"] = None
        self.save()

    def missing_standing(self):
        missing = []
        for sid, decision in self.state["decisions"].items():
            if decision["disposition"] != "still_affected":
                continue
            prior = self.standing[sid]
            ids = advisory_ids(prior.get("advisory"), prior["title"])
            if not any(
                item["component_id"] == prior["component_id"]
                and (
                    ids.intersection(advisory_ids(item.get("advisory"), item["title"]))
                    # Identifiers are required now, so an older item without
                    # any is restated by naming one for the same instance.
                    or not ids
                )
                for item in self.state["findings"].values()
            ):
                missing.append(sid)
        return missing

    def close_partial(self) -> None:
        """Finish a review that ran out of time from what it saved.

        Nothing is decided on the model's behalf: what it did not reach stays
        open and is named as not reviewed.
        """
        s = self.state
        # Without its finding, "still affected" is not yet a decision.
        for sid in self.missing_standing():
            del s["decisions"][sid]
        covered = {f["component_id"] for f in s["findings"].values()}
        # Validation wants each finding's instance listed as checked. A cut-off
        # run advances no weekly check, so this claims nothing for later.
        s["checked"] = sorted(set(s["checked"]) | (covered - self.required))
        for cid in sorted(self.required - covered - s["disclosures"].keys()):
            s["disclosures"][cid] = "Not reviewed: the run ran out of time."
        s["overview"] = ReportOverview(
            assessment="actionable_findings" if covered else "inconclusive",
            summary="The review ran out of time. This report holds what it saved.",
            limitations=[
                "The review ran out of time before it finished.",
                *(f"{cid}: {text}"[:500] for cid, text in s["disclosures"].items()),
            ],
            research_notes="Stopped at the time limit.",
        ).model_dump(mode="json")
        self.save()

    def call(self, method, data):
        if method == "schemas":
            self.save()
            return schemas()
        s = self.state
        if method == "save_news":
            # Runner-only handoff. URLs come from the search index, never model text.
            news = {"digest": data["digest"], "sources": s["searches"]}
            atomic_json(self.path.with_name("news.json"), news)
            return news
        if method == "fetch_index":
            url = normalize_url(data.get("url"))
            if not url:
                return {}
            ref = reference("S", url)
            s["searches"][ref] = url
            self.save()
            return {ref: url}
        if method == "search_index":
            results = _results(_text_content(data["content"]))
            refs = {reference("S", r.url): r.url for r in results}
            s["searches"].update(refs)
            self.save()
            return {reference("S", r.url): r.title[:96] for r in results}
        try:
            if not isinstance(data, dict):
                raise TypeError("Expected object")
            reply = {}
            if method == "submit_findings":
                if not isinstance(data.get("findings"), list) or not data["findings"]:
                    raise ValueError("Expected findings array")
                reply["items"] = []
                for item in data["findings"]:
                    try:
                        result = {"accepted": self.submit(item)}
                    except ValidationError as error:
                        result = {"error": _validation_summary(error)}
                    except (ValueError, TypeError) as error:
                        result = {"error": str(error)}
                    reply["items"].append(result)
            elif method == "record_review":
                self.record(data)
            elif method == "review_status":
                term = data.get("source_filter")
                if term is None:
                    reply.update(
                        findings=s["findings"],
                        checked=s["checked"],
                        disclosures=s["disclosures"],
                        decisions=s["decisions"],
                    )
                elif isinstance(term, str) and len(term.strip()) >= 2:
                    choices = {
                        **s["searches"],
                        **{
                            ref: f"{cid} {advisory}"
                            for ref, (cid, advisory, _) in self.receipts.items()
                        },
                    }
                    found = [
                        (ref, value)
                        for ref, value in choices.items()
                        if term.casefold() in value.casefold()
                    ]
                    reply["sources"] = dict(found[:LOOKUP_LIMIT])
                    if len(found) > LOOKUP_LIMIT:
                        reply["more_sources"] = (
                            f"{len(found) - LOOKUP_LIMIT} more; use a narrower filter"
                        )
                else:
                    raise ValueError(
                        "Use at least two characters to look up references"
                    )
            elif method != "finish_review":
                raise ValueError("Unknown tool")
            covered = {f["component_id"] for f in s["findings"].values()}
            missing = self.required - covered - s["disclosures"].keys()
            unchecked = covered - self.required - set(s["checked"])
            outstanding = self.missing_standing()
            if method == "finish_review":
                if missing or unchecked or outstanding:
                    raise ValueError(
                        f"Disclose or cover {sorted(missing)}, record checks for {sorted(unchecked)}, "
                        f"submit matching findings for still-affected items {outstanding}"
                    )
                if "sources" in data:
                    raise ValueError("Overview sources are derived")
                overview = ReportOverview.model_validate(data)
                if not s["searches"] and overview.assessment != "inconclusive":
                    raise ValueError("A successful web search is required")
                if self.open_receipts and overview.assessment == "no_actionable_findings":
                    raise ValueError("Affected receipts preclude an all-clear")
                if (overview.assessment == "actionable_findings") != bool(covered):
                    raise ValueError("Assessment inconsistent with findings")
                limitations = [f"{k}: {v}" for k, v in s["disclosures"].items()]
                if not s["checked"]:
                    limitations.append(
                        "No explicit instance checks were recorded. "
                        "This review cannot advance the verification rotation."
                    )
                overview.limitations.extend(limitations)
                s["overview"] = ReportOverview.model_validate(
                    overview.model_dump()
                ).model_dump(mode="json")
                self.save()
                reply["finished"] = True
            return dict(
                reply,
                saved=len(s["findings"]),
                missing=sorted(missing),
                unchecked=sorted(unchecked),
                missing_standing=outstanding,
                explicit_checks=len(s["checked"]),
                seconds_left=max(0, int(self.end - time.time())),
            )
        except ValidationError as error:
            return {"error": _validation_summary(error)}
        except (ValueError, TypeError) as error:
            return {"error": str(error)}

    def resolutions(self, events_path, inventory):
        from .runner_validate import _load_events, _reconstruct

        reconstruction = _reconstruct(_load_events(events_path), inventory)
        ledger = reconstruction.ledger
        sources = {reference("S", item.url): item for item in ledger.evidence}
        resolved = {}
        for sid, decision in self.state["decisions"].items():
            if decision["disposition"] not in {"fixed", "not_affected"}:
                continue
            prior = self.standing[sid]
            cid = prior["component_id"]
            if Review.model_validate(decision).closure_error(prior, inventory):
                continue
            ids = advisory_ids(prior.get("advisory"), prior["title"])
            refs = decision["evidence_refs"]
            if not refs or not all(r in sources for r in refs):
                continue
            receipts = {a for owner, a, _ in self.receipts.values() if owner == cid}
            if cid in self.receipt_errors or ids & advisory_ids(*receipts):
                continue
            urls = {sources[ref].url for ref in refs}
            searches = [
                (owner, result)
                for url in urls
                for owner, result in reconstruction.search_results.get(url, [])
                if owner is None or owner == cid
            ]
            component = inventory.get_component(cid)
            target = prior.get("fixed_version")
            if (
                decision["disposition"] == "fixed"
                and ids
                and _meets_target(component, target)
            ):
                # The recorded target is a release of this same product, so
                # the comparison needs no matching wording on a web page.
                pass
            elif (
                decision["disposition"] == "fixed"
                and component.ecosystem == "OS"
                and target
                and target != "not stated"
            ):
                # A matching search query cannot substitute for evidence of the fix.
                if not _fixed_build(component, target) or not _package_fix(
                    prior,
                    inventory,
                    ids,
                    [item for _, item in searches],
                    receipts,
                    self.standing.values(),
                ):
                    continue
            else:
                if receipts and not ids:
                    continue
                searched = any(
                    owner == cid
                    and (not ids or ids <= advisory_ids(item.url, item.title))
                    for owner, item in searches
                )
                fetched = any(
                    (cid, url) in reconstruction.fetched_advisories
                    and ids <= reconstruction.fetched_advisories[cid, url]
                    for url in urls
                )
                if not searched and not fetched:
                    continue
            key = finding_key(cid, prior["title"], prior.get("advisory"))
            resolved[key] = decision["reason"]
        return resolved
