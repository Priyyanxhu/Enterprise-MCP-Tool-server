"""Create/refresh the tiny seeded sample SQLite database (demo + tests)."""

from __future__ import annotations

from mcp_wrapper.config import get_settings
from mcp_wrapper.tools.database import seed_database


def main() -> None:
    settings = get_settings()
    seed_database(settings.database_path)
    print(f"Seeded sample database at {settings.database_path}")


if __name__ == "__main__":
    main()
