import importlib


def load(settings):
    for name in settings["plugins"]["enabled"]:
        importlib.import_module(f"{__name__}.{name}").setup(settings)
