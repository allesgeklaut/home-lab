from ..core import events, storage


def purge_expired(settings):
    for key in storage.older_than(settings["storage"]["retention_days"]):
        storage.delete(key)


def expire_report(report_id):
    events.publish("report.removed", report_id=report_id)


def archive(key):
    data = storage.get(key)
    if data is not None:
        storage.put("archive/" + key, data)
