from ..core import events
from ..core.auth import require_auth
from ..core.router import route
from ..services import cleanup


def setup(settings):
    @require_auth
    @route("GET", "/reports/latest")
    def latest(request):
        return "latest report"

    @route("GET", "/reports/archive")
    @require_auth
    def archived(request):
        cleanup.archive(request["params"].get("key", "report"))

    @route("POST", "/reports/expire")
    @require_auth
    def expire(request):
        cleanup.expire_report(request["params"]["key"])
