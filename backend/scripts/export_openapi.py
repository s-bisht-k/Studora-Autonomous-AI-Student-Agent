"""Write the live OpenAPI document to docs/openapi.json (DOC-02). Run: python -m scripts.export_openapi."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("APP_SECRET_KEY", "x" * 40)
os.environ.setdefault(
    "DATABASE_URL", "postgresql+asyncpg://u:p@localhost:1/none"
)  # never connected
os.environ.setdefault("LLM_PROVIDER", "fake")

from app.main import create_app

OUT = Path(__file__).resolve().parents[2] / "docs" / "openapi.json"


def main() -> None:
    spec = create_app().openapi()
    OUT.write_text(json.dumps(spec, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    ops = sum(len(v) for v in spec["paths"].values())
    sys.stdout.write(f"wrote {OUT} ({len(spec['paths'])} paths, {ops} operations)" + "\n")


if __name__ == "__main__":
    main()
