from ..core import events
from ..core.router import route


def setup(settings):
    if settings["webhooks"]["inbound"]:
        @route("POST", "/hooks/incoming")
        def incoming(request):
            events.publish("file.revoked", key=request["params"].get("key"))
