"""Isolated model evaluation. Never call collection, publication or notifications."""

import argparse
import json
import shutil
import tempfile
from pathlib import Path

from . import orchestrate as app


def replay(source: Path, standing: Path):
    root = app.RUNNER_DIR / ".state" / "evaluations"
    root.mkdir(exist_ok=True, parents=True)
    stage = Path(tempfile.mkdtemp(dir=root))
    archive = Path(tempfile.mkdtemp(prefix="security-watch-eval-"))
    print(f"Evaluation {archive} staging {stage}", flush=True)
    for name in ("inventory.json", "facts.json"):
        shutil.copyfile(source / name, archive / name)
    facts = json.loads((archive / "facts.json").read_text())
    result, summary, resolutions, repairs = app.review_run(
        app.load_config(app.DEFAULT_CONFIG),
        stage,
        archive,
        facts,
        json.loads(standing.read_text()),
        app.run_runner,
        app.validate_run,
    )
    print(summary)
    print(
        f"Validated {len(result.report.findings)} findings, "
        f"{result.searches_successful} searches, {len(resolutions)} resolutions, {repairs} repairs"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("standing", type=Path)
    args = parser.parse_args()
    replay(args.archive, args.standing)
