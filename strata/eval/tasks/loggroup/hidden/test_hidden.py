from loggroup import summarise

LOG = """junk before
2027-03-01T01:30:00+02:00 ERROR job 17 failed at 0xDEADbeef\r
  Traceback:\r

  line 3\r
2027-03-01T00:10:00.250Z WARN slow 5
2027-02-28T22:00:00-01:00 ERROR job 9 failed at 0x1
  older trace
2027-03-01T05:00:00Z FATAL lost 550E8400-e29b-41d4-a716-446655440000 after 3s
2027-03-01T04:00:00Z ERROR boom
2027-13 ERROR not a record
2027-03-01T06:00:00Z NOTICE not a level
"""


def result():
    return summarise(iter(LOG.splitlines(keepends=True)))


def test_levels():
    assert result()["levels"] == {"ERROR": 3, "WARN": 1, "FATAL": 1}


def test_hours_utc_sorted():
    assert list(result()["hours"].items()) == [
        ("2027-02-28T23", 2), ("2027-03-01T04", 1), ("2027-03-01T05", 1)]


def test_groups():
    errors = result()["errors"]
    assert [e["message"] for e in errors] == [
        "job <n> failed at <hex>", "boom", "lost <id> after <n>s"]
    assert errors[0] == {"message": "job <n> failed at <hex>", "count": 2,
                         "first": "2027-02-28T23:00:00Z", "last": "2027-02-28T23:30:00Z",
                         "trace": ["  older trace"]}


def test_trace_keeps_following_lines():
    errors = result()["errors"]
    assert errors[1]["trace"] == ["2027-13 ERROR not a record", "2027-03-01T06:00:00Z NOTICE not a level"]


def test_empty():
    assert summarise([]) == {"levels": {}, "hours": {}, "errors": []}
