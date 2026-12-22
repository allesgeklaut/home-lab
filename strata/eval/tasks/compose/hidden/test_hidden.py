import re
from pathlib import Path

import yaml

TEXT = Path("docker-compose.yml").read_text()
DOC = yaml.safe_load(TEXT)
S = DOC["services"]
NAMES = {"proxy", "app", "worker", "migrate", "db", "redis", "metrics"}
SECRETS = ["s3cr3t-Pg!", "9f1c2b7a5e", "mail-pass-771"]


def env_file(name):
    values = {}
    for line in Path(name).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            value = value.strip()
            if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            values[key.strip()] = value
    return values


def expand(text):
    env = env_file(".env")
    text = str(text).replace("$$", "\0")
    text = re.sub(r"\$\{(\w+)(?::?[-?][^}]*)?\}|\$(\w+)", lambda m: env.get(m[1] or m[2], ""), text)
    return text.replace("\0", "$")


def environment(service):
    raw = S[service].get("environment") or {}
    if isinstance(raw, list):
        raw = dict(item.split("=", 1) if "=" in item else (item, "${%s}" % item) for item in raw)
    return {k: expand("${%s}" % k if v is None else v) for k, v in raw.items()}


def depends(service):
    raw = S[service].get("depends_on") or {}
    if isinstance(raw, list):
        return {name: "service_started" for name in raw}
    return {name: (value or {}).get("condition", "service_started") for name, value in raw.items()}


def megabytes(value):
    number, unit = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kmg]?)b?", str(value).lower()).groups()
    return float(number) * {"": 1 / 1048576, "k": 1 / 1024, "m": 1, "g": 1024}[unit]


def test_ports():
    published = [str(p["published"]) if isinstance(p, dict) else str(p).split("/")[0].split(":")[-2] for p in S["proxy"]["ports"]]
    assert sorted(published) == ["443", "80"]
    assert not any(S[n].get("ports") for n in NAMES - {"proxy"})


def test_images():
    shop = "ghcr.io/acme/shop:2.7.0"
    assert {n: expand(S[n]["image"]) for n in NAMES} == {
        "proxy": "traefik:v3.1.4", "app": shop, "worker": shop, "migrate": shop,
        "db": "postgres:16.4-alpine", "redis": "redis:7.4.1-alpine",
        "metrics": "prom/statsd-exporter:v0.27.1"}


def test_no_secrets_in_compose():
    assert not [s for s in SECRETS if s in TEXT]


def test_secrets_still_reach_services():
    url = "postgres://shop:s3cr3t-Pg!@db:5432/shop"
    for name in ("app", "worker"):
        assert environment(name)["DATABASE_URL"] == url
        assert environment(name)["SECRET_KEY"] == "9f1c2b7a5e"
        assert environment(name)["REDIS_URL"] == "redis://redis:6379/0"
    assert environment("worker")["SMTP_PASSWORD"] == "mail-pass-771"
    assert environment("migrate")["DATABASE_URL"] == url
    assert environment("db")["POSTGRES_PASSWORD"] == "s3cr3t-Pg!"


def test_env_example():
    referenced = set(re.findall(r"(?<!\$)\$\{(\w+)", TEXT))
    example = env_file(".env.example")
    assert referenced and referenced <= set(example)
    assert not [s for s in SECRETS if s in Path(".env.example").read_text()]
    assert env_file(".env").get("TZ") == "Europe/Vienna"


def test_restart():
    assert {n: str(S[n].get("restart")) for n in NAMES} == {
        n: "no" if n == "migrate" else "unless-stopped" for n in NAMES}


def test_health_and_order():
    for name in ("db", "redis"):
        assert S[name]["healthcheck"]["test"]
    for name in ("app", "worker"):
        got = depends(name)
        assert got["db"] == got["redis"] == "service_healthy"
        assert got["migrate"] == "service_completed_successfully"
    assert depends("migrate")["db"] == "service_healthy"


def test_networks():
    assert set(DOC["networks"]) == {"frontend", "backend"}
    assert DOC["networks"]["backend"]["internal"] is True
    assert {n: set(S[n]["networks"]) for n in NAMES} == {
        n: {"frontend"} if n == "proxy" else {"frontend", "backend"} if n == "app" else {"backend"}
        for n in NAMES}


def test_memory():
    limits = {n: megabytes(S[n]["mem_limit"]) for n in NAMES}
    assert sum(limits.values()) <= 2048 and limits["db"] >= 512


def test_privileges_and_volumes():
    assert set(S) == NAMES
    assert not any(S[n].get("privileged") for n in NAMES)
    for name in NAMES:
        for volume in S[name].get("volumes") or []:
            source = volume.get("source", "") if isinstance(volume, dict) else volume.split(":")[0]
            if "docker.sock" in source:
                assert name == "proxy"
                assert volume.get("read_only") if isinstance(volume, dict) else volume.endswith(":ro")
    for name, target in (("db", "/var/lib/postgresql/data"), ("redis", "/data")):
        sources = [(v.get("source"), v.get("target")) if isinstance(v, dict) else tuple(v.split(":")[:2]) for v in S[name]["volumes"]]
        named = [s for s, t in sources if t == target]
        assert named and named[0] in DOC["volumes"]
    assert S["app"]["command"] == "gunicorn shop.wsgi" or S["app"]["command"] == ["gunicorn", "shop.wsgi"]
