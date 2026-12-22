"""Settings, lowest precedence first: DEFAULTS, the TOML file, the environment."""
import copy
import tomllib

DEFAULTS = {
    "plugins": {"enabled": ["files"]},
    "export": {"timeout": 30},
    "limits": {"request_timeout": 60, "export_factor": 3},
    "storage": {"retention_days": 90, "root": "/srv/files"},
    "webhooks": {"inbound": False},
    "middleware": {"debug_toolbar": False, "ratelimit": False, "metrics": True},
}

PREFIX = "APP__"


def _merge(base, extra):
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value


def _convert(text, current):
    if isinstance(current, bool):
        return text.lower() in ("1", "true", "yes")
    if isinstance(current, int):
        return int(text)
    if isinstance(current, list):
        return [part.strip() for part in text.split(",")]
    return text


def load(environ):
    settings = copy.deepcopy(DEFAULTS)
    path = environ.get("APP_CONFIG")
    if path:
        with open(path, "rb") as handle:
            _merge(settings, tomllib.load(handle))
    for name, text in environ.items():
        if not name.startswith(PREFIX) or text == "":
            continue
        *parents, leaf = name[len(PREFIX):].lower().split("__")
        node = settings
        for part in parents:
            node = node.setdefault(part, {})
        node[leaf] = _convert(text, node.get(leaf))
    return settings
