"""Lower priority runs earlier; equal priorities run in the order they were added."""
from . import auth

CHAIN = []


def add(name, priority, function):
    CHAIN.append((priority, len(CHAIN), name, function))


def ordered():
    return [(name, function) for _, _, name, function in sorted(CHAIN, key=lambda item: item[:2])]


def request_id(request, settings):
    request.setdefault("id", "r-1")


def admin_guard(request, settings):
    if request["path"].startswith("/admin/") and not request.get("user"):
        raise auth.Unauthorized()


def debug_toolbar(request, settings):
    request["debug"] = True


def ratelimit(request, settings):
    request["limited"] = False


def metrics(request, settings):
    request["measured"] = True


def install(settings):
    add("request_id", 10, request_id)
    switches = settings["middleware"]
    if switches["debug_toolbar"]:
        add("debug_toolbar", 20, debug_toolbar)
    if switches["metrics"]:
        add("metrics", 50, metrics)
    if switches["ratelimit"]:
        add("ratelimit", 30, ratelimit)
    add("admin_guard", 40, admin_guard)
