from __future__ import annotations

from security_watch.identity import advisory_ids, finding_key


def test_reworded_title_keeps_identity() -> None:
    first = finding_key(
        "litellm",
        "CISA KEV: exploited guardrail sandbox escape (CVE-2026-40217); deadline today",
        "CVE-2026-40217 / GHSA-wxxx-gvqv-xp7p",
    )
    second = finding_key(
        "litellm",
        "Exploited LiteLLM KEV flaw does not apply to 1.106.4",
        "GHSA-wxxx-gvqv-xp7p",
    )
    assert first == second == "litellm:GHSA-WXXX-GVQV-XP7P"


def test_ghsa_wins_over_cve() -> None:
    both = finding_key(
        "cryptography", "PKCS#7 oracle", "CVE-2026-69247 / GHSA-g6cj-pr64-35w5"
    )
    ghsa_only = finding_key("cryptography", "oracle reworded", "GHSA-g6cj-pr64-35w5")
    assert both == ghsa_only == "cryptography:GHSA-G6CJ-PR64-35W5"


def test_cve_fallback() -> None:
    assert (
        finding_key("os-openssl", "CMS_encrypt infinite loop", "CVE-2026-107496")
        == "os-openssl:CVE-2026-107496"
    )


def test_components_are_namespaced() -> None:
    assert finding_key("brotli", "KEV copy", "CVE-2026-111497") != finding_key(
        "brotlicffi", "KEV copy", "CVE-2026-111497"
    )


def test_title_fallback_without_identifiers() -> None:
    assert (
        finding_key("searxng", "Bundled lxml remains unverified", None)
        == "searxng:Bundled lxml remains unverified"
    )


def test_identifier_sets_are_order_independent() -> None:
    first = finding_key("web-app", "two advisories", "GHSA-aaaa-bbbb-cccc / GHSA-dddd-eeee-ffff")
    second = finding_key("web-app", "two advisories", "GHSA-dddd-eeee-ffff / GHSA-aaaa-bbbb-cccc")
    assert first == second
    assert first == "web-app:GHSA-AAAA-BBBB-CCCC+GHSA-DDDD-EEEE-FFFF"


def test_advisory_ids_read_both_fields() -> None:
    assert advisory_ids("see CVE-2026-111497", "ghsa-aaaa-bbbb-cccc") == {
        "CVE-2026-111497",
        "GHSA-AAAA-BBBB-CCCC",
    }
