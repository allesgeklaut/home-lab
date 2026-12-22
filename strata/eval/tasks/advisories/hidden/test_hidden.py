import json
from pathlib import Path

UPGRADE = {'ADV-2026-001': ['libssl3t64', 'openssl'], 'ADV-2026-003': ['sudo'], 'ADV-2026-005': ['curl', 'libcurl3t64-gnutls'], 'ADV-2026-006': ['curl', 'libcurl3t64-gnutls'], 'ADV-2026-007': ['openssh-client', 'openssh-server'], 'ADV-2026-011': ['git', 'git-man'], 'ADV-2026-013': ['libpython3.12t64', 'python3.12'], 'ADV-2026-017': ['expat', 'libexpat1'], 'ADV-2026-020': ['tmux'], 'ADV-2026-022': ['linux-image-6.8.0-48-generic'], 'ADV-2026-028': ['libextra7']}
KERNEL = ['ADV-2026-021', 'ADV-2026-022', 'ADV-2026-023', 'ADV-2026-024', 'ADV-2026-025']


def load():
    return json.loads(Path("report.json").read_text())


def upgrade():
    return {k: sorted(v) for k, v in load()["upgrade"].items()}


def test_upgrade_ids():
    assert sorted(k for k in upgrade() if k not in KERNEL) == sorted(k for k in UPGRADE if k not in KERNEL)


def test_upgrade_binaries():
    got = upgrade()
    assert {k: got.get(k) for k in UPGRADE if k not in KERNEL} == {k: v for k, v in UPGRADE.items() if k not in KERNEL}


def test_kernel_upgrade():
    got = {k: v for k, v in upgrade().items() if k in KERNEL}
    # The installed, not running 6.8.0-52 image is older than the fix as well.
    # README rules 3 and 5 allow listing it or leaving it out.
    spare = "linux-image-6.8.0-52-generic"
    got = {k: [b for b in v if b != spare] for k, v in got.items()}
    assert got == {k: v for k, v in UPGRADE.items() if k in KERNEL}


def test_reboot():
    assert sorted(load()["reboot"]) == ['ADV-2026-021', 'ADV-2026-025']


def test_no_fix():
    assert sorted(load()["no_fix"]) == ['ADV-2026-015', 'ADV-2026-023', 'ADV-2026-030']
