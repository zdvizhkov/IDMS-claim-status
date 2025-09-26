from __future__ import annotations

import os
from typing import Optional


def load_dotenv(path: str = ".env", *, override: bool = False) -> None:
    """Minimal .env loader.

    - Supports lines like KEY=VALUE, optional quotes, and leading 'export '.
    - Ignores comments (# ...) and blank lines.
    - If override=False, existing os.environ keys are not overwritten.
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if line.lower().startswith("export "):
                    line = line[7:].strip()
                if "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip()

                # Strip surrounding quotes if present
                if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                    val = val[1:-1]

                if not override and key in os.environ:
                    continue
                os.environ[key] = val
    except FileNotFoundError:
        return

