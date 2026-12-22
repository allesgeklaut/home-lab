from ..core import events, middleware, storage
from ..core.auth import require_auth
from ..core.router import route


def audit(request, settings):
    request["audited"] = True


def setup(settings):
    middleware.add("audit", 40, audit)

    @route("GET", "/files")
    @require_auth
    def listing(request):
        return sorted(storage.FILES)

    @route("GET", "/files/health")
    def health(request):
        return "ok"

    @route("DELETE", "/files/item")
    @require_auth
    def delete_file(request):
        storage.delete(request["params"]["key"])

    @events.subscribe("report.removed")
    def drop_attachment(report_id):
        storage.delete(f"attachments/{report_id}")
