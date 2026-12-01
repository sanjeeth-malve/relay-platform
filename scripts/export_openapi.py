"""Export the FastAPI OpenAPI schema deterministically to docs/contracts/openapi.json."""

from __future__ import annotations

import json
from pathlib import Path

from backend.core.config import Settings
from backend.main import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent
OPENAPI_PATH = REPO_ROOT / "docs" / "contracts" / "openapi.json"


def generate_openapi_text() -> str:
    """Build deterministic, sorted OpenAPI JSON string from the FastAPI app."""
    settings = Settings(AUTH_MODE="dev", LLM_MODE="fake")
    app = create_app(settings=settings)
    schema = app.openapi()
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


def main() -> None:
    OPENAPI_PATH.parent.mkdir(parents=True, exist_ok=True)
    OPENAPI_PATH.write_text(generate_openapi_text(), encoding="utf-8")
    print(f"Exported OpenAPI schema to {OPENAPI_PATH.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()
