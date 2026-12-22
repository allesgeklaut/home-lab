import os

from . import config, plugins
from .core import middleware
from .core.router import ROUTES


def build(environ):
    settings = config.load(environ)
    middleware.install(settings)
    plugins.load(settings)
    return settings


def handle(settings, method, path, user=None, params=None):
    request = {"method": method, "path": path, "user": user, "params": params or {}}
    for _, function in middleware.ordered():
        function(request, settings)
    return ROUTES[(method, path)](request)


if __name__ == "__main__":
    build(dict(os.environ))
    print(f"{len(ROUTES)} routes")
