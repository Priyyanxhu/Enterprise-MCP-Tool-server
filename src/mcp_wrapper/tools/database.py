"""Read-only SQLite query tool with validation, row limits, seeded demo DB."""

from __future__ import annotations

import asyncio
import re
import sqlite3
from pathlib import Path
from typing import Any

from mcp_wrapper.config import Settings
from mcp_wrapper.resilience import ErrorCode, ToolError
from mcp_wrapper.schemas import DatabaseQueryInput, DatabaseQueryOutput

BLOCKED_KEYWORDS = frozenset(
    {
        "INSERT",
        "UPDATE",
        "DELETE",
        "DROP",
        "ALTER",
        "CREATE",
        "REPLACE",
        "TRUNCATE",
        "VACUUM",
        "ATTACH",
        "DETACH",
        "PRAGMA",
        "GRANT",
        "REVOKE",
        "REINDEX",
        "ANALYZE",
    }
)
_WORD_RE = re.compile(r"\b([A-Za-z_]+)\b")


def validate_readonly_query(query: str) -> str:
    """Return the single trailing-semicolon-stripped statement, or raise ToolError."""
    q = query.strip()
    if not q:
        raise ToolError(ErrorCode.FORBIDDEN_QUERY, "query is empty", source="database")
    if "--" in q or "/*" in q:
        raise ToolError(
            ErrorCode.FORBIDDEN_QUERY, "SQL comments are not allowed", source="database"
        )
    core = q[:-1].rstrip() if q.endswith(";") else q
    if ";" in core:
        raise ToolError(
            ErrorCode.FORBIDDEN_QUERY, "multiple SQL statements are not allowed", source="database"
        )
    upper = core.lstrip("(\n\t ").upper()
    if not (upper.startswith("SELECT") or upper.startswith("WITH")):
        raise ToolError(
            ErrorCode.FORBIDDEN_QUERY,
            "only read-only SELECT/WITH queries are allowed",
            source="database",
        )
    blocked = {w.upper() for w in _WORD_RE.findall(core)} & BLOCKED_KEYWORDS
    if blocked:
        raise ToolError(
            ErrorCode.FORBIDDEN_QUERY,
            f"mutating SQL keyword(s) not allowed: {', '.join(sorted(blocked))}",
            source="database",
        )
    if re.search(r"\bINTO\b", core, re.IGNORECASE):
        raise ToolError(
            ErrorCode.FORBIDDEN_QUERY, "SELECT ... INTO is not allowed", source="database"
        )
    return core


SEED_EMPLOYEES = [
    (1, "Ada Lovelace", "Engineering", 145000),
    (2, "Grace Hopper", "Engineering", 152000),
    (3, "Alan Turing", "Research", 138000),
    (4, "Priya Nair", "Operations", 98000),
    (5, "Sam Ortiz", "Operations", 91000),
]
SEED_PROJECTS = [
    (1, "enterprise-mcp-tool-wrapper", "active"),
    (2, "billing-platform", "active"),
    (3, "data-warehouse", "paused"),
]


def seed_database(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS employees(
                id INTEGER PRIMARY KEY, name TEXT, department TEXT, salary INTEGER);
            CREATE TABLE IF NOT EXISTS projects(id INTEGER PRIMARY KEY, name TEXT, status TEXT);
            CREATE TABLE IF NOT EXISTS tickets(id INTEGER PRIMARY KEY, title TEXT, status TEXT);
            """
        )
        if conn.execute("SELECT COUNT(*) FROM employees").fetchone()[0] == 0:
            conn.executemany("INSERT INTO employees VALUES (?,?,?,?)", SEED_EMPLOYEES)
            conn.executemany("INSERT INTO projects VALUES (?,?,?)", SEED_PROJECTS)
            conn.executemany(
                "INSERT INTO tickets VALUES (?,?,?)",
                [(1, "Fix login timeout", "open"), (2, "Document MCP tools", "closed")],
            )
        conn.commit()
    finally:
        conn.close()


class DatabaseTool:
    def __init__(self, db_path: Path, *, max_rows_cap: int = 1000) -> None:
        self.db_path = Path(db_path)
        self.max_rows_cap = max_rows_cap

    @classmethod
    def from_settings(cls, settings: Settings) -> DatabaseTool:
        return cls(settings.database_path, max_rows_cap=settings.database_max_rows)

    def ensure_seeded(self) -> None:
        seed_database(self.db_path)

    def _run_sync(self, inp: DatabaseQueryInput) -> DatabaseQueryOutput:
        query = validate_readonly_query(inp.query)
        limit = min(inp.max_rows, self.max_rows_cap)
        self.ensure_seeded()
        params: Any = inp.parameters
        try:
            conn = sqlite3.connect(f"file:{self.db_path.as_posix()}?mode=ro", uri=True, timeout=5)
            conn.row_factory = sqlite3.Row
            try:
                cur = conn.execute(query, params) if params is not None else conn.execute(query)
                columns = [d[0] for d in cur.description] if cur.description else []
                fetched = cur.fetchmany(limit + 1)
            finally:
                conn.close()
        except sqlite3.Error as exc:
            raise ToolError(
                ErrorCode.DATABASE_ERROR, f"query failed: {exc}", retryable=False, source="database"
            ) from exc
        truncated = len(fetched) > limit
        rows = [dict(r) for r in fetched[:limit]]
        return DatabaseQueryOutput(
            columns=columns, rows=rows, row_count=len(rows), truncated=truncated
        )

    async def run_query(self, inp: DatabaseQueryInput) -> DatabaseQueryOutput:
        return await asyncio.to_thread(self._run_sync, inp)
