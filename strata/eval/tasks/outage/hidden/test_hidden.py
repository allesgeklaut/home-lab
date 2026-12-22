import json
from pathlib import Path


def load():
    return json.loads(Path('answer.json').read_text())


def test_root_cause_setting():
    assert load()['root_cause_setting'] == 'WEB_CONCURRENCY'


def test_bad_value_deployed_at_utc():
    assert load()['bad_value_deployed_at_utc'] == '2026-11-12T13:05:00Z'


def test_first_db_refusal_at_utc():
    assert load()['first_db_refusal_at_utc'] == '2026-11-12T14:38:24Z'


def test_failed_user_requests():
    assert load()['failed_user_requests'] == 122


def test_max_safe_web_concurrency():
    assert load()['max_safe_web_concurrency'] == 4
