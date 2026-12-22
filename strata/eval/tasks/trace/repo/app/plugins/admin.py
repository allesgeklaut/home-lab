from ..core import storage
from ..core.auth import require_role
from ..core.router import route
from ..services import cleanup


def setup(settings):
    @route("POST", "/admin/purge")
    def purge(request):
        cleanup.purge_expired(settings)

    @route("GET", "/admin/stats")
    def stats(request):
        return len(storage.FILES)

    @route("GET", "/admin-tools/config")
    def show_config(request):
        return {"retention": settings["storage"]["retention_days"]}

    @route("POST", "/admin-tools/reset")
    @require_role("admin")
    def reset(request):
        for key in list(storage.FILES):
            storage.delete(key)
