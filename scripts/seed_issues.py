"""
Replay devin/selected_issues.json into the fork as seeded issues.

Idempotent: titles already recorded in seeded_issues.json are skipped, and
labels are created (idempotently) before use so `gh issue create` never fails
on a missing label. Run from the repo root: uv run python scripts/seed_issues.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
SEEDED_PATH = ROOT / "seeded_issues.json"


def _env(name: str) -> str:
    if value := os.getenv(name):
        return value
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1].strip()
    sys.exit(f"{name} not set")


def _gh(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], capture_output=True, text=True)


def main() -> None:
    repo = _env("GH_REPO")
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "devin" / "selected_issues.json"
    data = json.loads(source.read_text())
    issues = data["issues"]
    seeded: dict = json.loads(SEEDED_PATH.read_text()) if SEEDED_PATH.exists() else {}

    labels = {label for issue in issues for label in issue.get("labels", [])}
    for label in sorted(labels):
        _gh("label", "create", label, "--repo", repo, "--color", "ededed", "--force")

    for issue in issues:
        key = str(issue["number"])
        if key in seeded:
            print(f"skip (already seeded): upstream #{issue['number']} -> fork #{seeded[key]['fork_number']}")
            continue
        body = (
            f"{issue['summary']}\n\n"
            f"Type: {issue['type']}\n"
            f"Upstream issue: {issue['url']}"
        )
        result = _gh("issue", "create", "--repo", repo,
                     "--title", issue["title"], "--body", body,
                     "--label", ",".join(issue.get("labels", [])))
        if result.returncode != 0:
            print(f"FAILED upstream #{issue['number']}: {result.stderr.strip()}")
            continue
        url = result.stdout.strip()
        fork_number = int(url.rstrip("/").split("/")[-1])
        seeded[key] = {"fork_number": fork_number, "url": url, "title": issue["title"]}
        print(f"created fork #{fork_number}: {issue['title'][:60]}")

    SEEDED_PATH.write_text(json.dumps(seeded, indent=2))
    print(f"{len(seeded)}/{len(issues)} issues seeded -> {SEEDED_PATH.name}")


if __name__ == "__main__":
    main()
