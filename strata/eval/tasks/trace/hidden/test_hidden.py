import json
from pathlib import Path

EXPECTED = {'export_timeout_seconds': 300, 'retention_days': 30, 'unauthenticated_routes': ['GET /admin-tools/config', 'GET /files/health', 'GET /reports/latest', 'POST /hooks/incoming'], 'routes_reaching_storage_delete': ['DELETE /files/item', 'POST /admin-tools/reset', 'POST /admin/purge', 'POST /reports/expire'], 'middleware_order': ['request_id', 'ratelimit', 'admin_guard', 'audit', 'metrics']}


def load():
    return json.loads(Path("answers.json").read_text())


def test_export_timeout():
    assert load()["export_timeout_seconds"] == EXPECTED["export_timeout_seconds"]


def test_retention():
    assert load()["retention_days"] == EXPECTED["retention_days"]


def test_unauthenticated():
    assert sorted(load()["unauthenticated_routes"]) == EXPECTED["unauthenticated_routes"]


def test_delete_routes():
    assert sorted(load()["routes_reaching_storage_delete"]) == EXPECTED["routes_reaching_storage_delete"]


def test_middleware():
    assert load()["middleware_order"] == EXPECTED["middleware_order"]
