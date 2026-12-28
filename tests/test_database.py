from __future__ import annotations

import pytest

from mcp_wrapper.resilience import ToolError
from mcp_wrapper.schemas import DatabaseQueryInput
from mcp_wrapper.tools.database import DatabaseTool, validate_readonly_query


@pytest.fixture
def db_tool(tmp_path):
    return DatabaseTool(tmp_path / "sample.db")


async def test_select_from_seeded_db(db_tool):
    out = await db_tool.run_query(
        DatabaseQueryInput(query="SELECT name, department FROM employees ORDER BY id")
    )
    assert out.ok and out.row_count == 5 and out.columns == ["name", "department"]
    assert out.rows[0]["name"] == "Ada Lovelace" and out.truncated is False


async def test_row_limit_and_truncation(db_tool):
    out = await db_tool.run_query(
        DatabaseQueryInput(query="SELECT id FROM employees ORDER BY id", max_rows=2)
    )
    assert out.row_count == 2 and out.truncated is True


async def test_with_cte_and_parameters(db_tool):
    out = await db_tool.run_query(
        DatabaseQueryInput(
            query="SELECT name FROM employees WHERE department = ?", parameters=["Engineering"]
        )
    )
    assert out.row_count == 2


@pytest.mark.parametrize(
    "query",
    [
        "DROP TABLE employees",
        "DELETE FROM employees WHERE id = 1",
        "UPDATE employees SET salary = 0",
        "INSERT INTO employees VALUES (9, 'x', 'y', 1)",
        "SELECT * FROM employees; DELETE FROM employees",
        "SELECT * INTO copy FROM employees",
        "SELECT * FROM employees -- comment",
        "PRAGMA table_info(employees)",
        "WITH x AS (DELETE FROM employees RETURNING *) SELECT * FROM x",
        "CREATE TABLE t (id INTEGER)",
        "ALTER TABLE employees ADD COLUMN x TEXT",
    ],
)
def test_blocks_mutating_and_multi_statement_queries(query):
    with pytest.raises(ToolError) as ei:
        validate_readonly_query(query)
    assert ei.value.error_code == "FORBIDDEN_QUERY" and ei.value.retryable is False


async def test_blocked_query_via_tool(db_tool):
    with pytest.raises(ToolError):
        await db_tool.run_query(DatabaseQueryInput(query="DELETE FROM employees"))
    # data untouched
    out = await db_tool.run_query(DatabaseQueryInput(query="SELECT COUNT(*) AS n FROM employees"))
    assert out.rows[0]["n"] == 5


async def test_bad_sql_returns_database_error(db_tool):
    with pytest.raises(ToolError) as ei:
        await db_tool.run_query(DatabaseQueryInput(query="SELECT * FROM no_such_table"))
    assert ei.value.error_code == "DATABASE_ERROR"
