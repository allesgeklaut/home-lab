from ..core import events, storage
from ..core.router import route


def setup(settings):
    @route("GET", "/legacy/download")
    def download(request):
        return storage.get(request["params"]["key"])

    @events.subscribe("file.revoked")
    def revoke(key):
        storage.delete(key)
