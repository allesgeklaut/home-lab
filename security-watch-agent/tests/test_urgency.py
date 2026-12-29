import pytest

from security_watch.orchestrate import Collected, _dashboard_priority, _urgency


@pytest.mark.parametrize(
    ("severity", "status", "exploited", "installable", "expected"),
    [
        ("high", "confirmed", "unknown", False, "update_soon"),
        ("high", "confirmed", "no", True, "act_now"),
        ("high", "confirmed", "yes", False, "act_now"),
        ("medium", "confirmed", "yes", False, "act_now"),
        ("medium", "confirmed", "unknown", True, "update_soon"),
        ("critical", "confirmed", None, False, "act_now"),
        ("critical", "possible", "yes", True, "update_soon"),
        ("high", "possible", "unknown", True, "update_soon"),
        ("low", "confirmed", "unknown", True, "monitor"),
    ],
)
def test_priority(severity, status, exploited, installable, expected) -> None:
    assert _dashboard_priority(severity, status, exploited, installable) == expected


def test_urgency_reads_waiting_updates_and_the_exploited_list() -> None:
    def host(alias: str, *names: str) -> dict:
        return {
            "alias": alias,
            "pending_updates_from_local_cache": [{"name": name} for name in names],
        }

    urgency = _urgency(
        Collected(
            {
                "host": host("main", "linux-image-generic"),
                "remote_hosts": [{"alias": "pi", "host": host("pi", "linux-image-rpi-v8")}],
            },
            {"kev_candidates": [{"cveID": "CVE-2026-1111"}]},
            [],
            None,
        )
    )
    assert urgency.installable == {
        "main-linux-image-generic",
        "linux-kernel",
        "pi-linux-image-rpi-v8",
    }
    assert urgency.exploited("cve-2026-1111 / CVE-2026-2222", "unknown") == "yes"
    assert urgency.exploited("CVE-2026-11111", None) == "unknown"
    assert urgency.exploited(None, "no") == "no"
