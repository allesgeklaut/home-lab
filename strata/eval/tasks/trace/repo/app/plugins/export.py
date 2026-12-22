from ..core import storage
from ..core.auth import require_auth
from ..core.router import route


def effective_timeout(settings):
    limits = settings["limits"]
    return min(settings["export"]["timeout"], limits["request_timeout"] * limits["export_factor"])


def setup(settings):
    @route("POST", "/export")
    @require_auth
    def export(request):
        scratch = [storage.get(key) for key in storage.FILES]
        try:
            return {"files": len(scratch), "timeout": effective_timeout(settings)}
        finally:
            storage.discard_scratch(scratch)
