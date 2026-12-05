"""Write commit and timestamp metadata for a packaged build."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=root, text=True).strip()
    built_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    path = root / "src" / "virtuoso_workbench" / "_build.json"
    path.write_text(json.dumps({"commit": commit, "built_at": built_at}, indent=2) + "\n", encoding="utf-8")
    print(path)


if __name__ == "__main__":
    main()
