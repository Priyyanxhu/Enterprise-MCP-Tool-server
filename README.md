
# enterprise-mcp-tool-wrapper

[![M8ven Score](https://m8ven.ai/badge/mcp/priyyanxhu-enterprise-mcp-tool-server-sh2s42?v=eecef5b36518bbad876e04657f0f63dd)](https://m8ven.ai/mcp/priyyanxhu-enterprise-mcp-tool-server-sh2s42?s=readme)
[![M8ven Score](https://m8ven.ai/badge/mcp/priyyanxhu/enterprise-mcp-tool-server)](https://m8ven.ai/mcp/priyyanxhu/enterprise-mcp-tool-server?s=readme) 
A production-grade, typed **Model Context Protocol (MCP)** server (official
`mcp` Python SDK — `FastMCP` on 1.x, `MCPServer` on 2.x, both supported) that exposes three enterprise data sources —
issue tracking, a read-only internal database, and notifications — as
standardized, schema-validated MCP tools with resilient auth, retry/backoff,
and a structured error contract. It runs **out of the box with no external
API keys** (`MOCK_MODE=true`).

## Overview

- **Typed everywhere**: Pydantic v2 strict schemas for every tool input/output;
  full type annotations across all modules.
- **Resilient**: `httpx` (async) + Tenacity exponential backoff with jitter on
  transient failures (429, 5xx, timeouts) — 1 initial attempt + up to 3 retries.
- **Auth**: OAuth2 token manager with expiry detection/refresh (Jira) and an
  API-key header provider (GitHub). OAuth2 refreshes **once** on a 401 and
  retries the request; a missing/invalid API key is a non-retryable error.
- **Safe errors**: tools never leak stack traces or secrets. Failures return
  a structured envelope (below).
- **Mock mode**: Jira/GitHub/Slack/Email sit behind async client interfaces
  (`clients.py` protocols) with in-memory mocks, and SQLite is seeded locally.

## Architecture

```
  MCP client (Claude / IDE / agent)
        |  stdio (FastMCP)
        v
  server.py  ToolHandlers  --validate (Pydantic)-->  tools/*
        |                         |                    |   |   |
        | success model JSON      | ErrorEnvelope      |   |   |
        v                         v                    v   v   v
  { "ok": true, ... }     { "ok": false, ... }   issues db notifications
                                                      |      |        |
                                            clients.py (Protocol)   sqlite3 (ro)
                                                |          |
                                        Mock*Client   Http*Client (httpx)
                                        (mock_mode)   OAuth2 / API-key auth
                                                      + Tenacity retries
  config.py (pydantic-settings, .env)   auth.py   resilience.py
```

## Tool schema summary

| MCP tool | Key inputs | Output on success |
|---|---|---|
| `search_issues` | `provider` (`jira`\|`github`), `query=""`, `max_results` 1–100, `project_repository?` | `{ok, provider, issues[], count}` |
| `get_issue` | `provider`, `issue_id`, `project_repository?` | `{ok, issue}` |
| `create_issue` | `provider`, `title` (1–200), `description=""`, `labels[]`, `assignee?`, `project_repository?` | `{ok, issue, created: true}` |
| `run_sql_query` | `query` (single read-only `SELECT`/`WITH`), `max_rows` 1–1000 | `{ok, columns, rows[], row_count, truncated}` |
| `send_notification` | `channel` (`slack`\|`email`), `recipient`, `message`, `subject?`, `idempotency_key?`, `dry_run=false` | `{ok, channel, recipient, message_id, dry_run, idempotent_replay}` |

Error envelope (returned, never raised to the MCP client):

```json
{ "ok": false, "error_code": "RATE_LIMITED", "message": "rate limited (HTTP 429)",
  "retryable": true, "source": "github-client" }
```

Error codes: `VALIDATION_ERROR`, `AUTH_FAILED`, `FORBIDDEN_QUERY`, `NOT_FOUND`,
`RATE_LIMITED`, `TIMEOUT`, `UPSTREAM_ERROR`, `DATABASE_ERROR`,
`IDEMPOTENCY_CONFLICT`, `INTERNAL_ERROR`. SQL validation blocks mutating
keywords (`DROP`, `DELETE`, `UPDATE`, `INSERT`, …), multiple statements,
comments, and `SELECT … INTO`; queries run on a `mode=ro` SQLite connection
with a hard row cap. Notifications support `dry_run` and idempotency keys
(same key + same payload replays; same key + different payload conflicts).

## Quickstart

Requires Python 3.11+.

```bash
git clone <this-repo> enterprise-mcp-tool-wrapper
cd enterprise-mcp-tool-wrapper
python -m venv .venv
# Windows: .venv\Scripts\activate   |   macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env          # optional — defaults already run in mock mode
```

Seed (and re-seed) the demo database at any time:

```bash
python -m mcp_wrapper.seed    # creates data/sample.db (employees/projects/tickets)
```

### Run the tests

```bash
pytest -q
ruff check src tests
mypy src/mcp_wrapper
```

Tests mock all upstream HTTP (`httpx.MockTransport`), covering: 500/429/timeout
retry-and-exhaust, OAuth2 expiry→refresh→retry-once, API-key failure envelope,
blocked mutating SQL, idempotency replay/conflict, and envelope shape/secret-redaction.

### Start the MCP server locally

```bash
enterprise-mcp-tool-wrapper            # installed console script
# or: python -m mcp_wrapper.server
```

It speaks MCP over stdio. Example MCP client config:

```json
{
  "mcpServers": {
    "enterprise-mcp-tool-wrapper": {
      "command": "enterprise-mcp-tool-wrapper",
      "env": { "MOCK_MODE": "true" }
    }
  }
}
```

### Switching from mock mode to real credentials

Set `MOCK_MODE=false` in `.env` (see `.env.example`) and provide:

| Integration | Variables |
|---|---|
| Jira (OAuth2) | `OAUTH2_TOKEN_URL`, `OAUTH2_CLIENT_ID`, `OAUTH2_CLIENT_SECRET`, `OAUTH2_REFRESH_TOKEN` (or client-credentials), `JIRA_BASE_URL`, `JIRA_PROJECT_KEY` |
| GitHub (API key) | `GITHUB_API_TOKEN`, `GITHUB_API_BASE_URL`, `GITHUB_DEFAULT_REPOSITORY` |
| Slack | `SLACK_WEBHOOK_URL` |
| Email | `EMAIL_API_URL` (HTTP email provider endpoint), `SMTP_*` reserved for direct SMTP |
| Database | `DATABASE_PATH` pointing at your SQLite file; only read-only `SELECT`/`WITH` is allowed |

No code changes are needed: `clients.get_issue_client` / `get_notification_client`
select the HTTP implementations when `mock_mode` is false, and
`OAuth2TokenManager` / `ApiKeyProvider` supply credentials from settings
(secrets are `SecretStr` — never logged or returned in error envelopes).

## Project structure

```
src/mcp_wrapper/
  server.py        FastMCP entry point + transport-independent ToolHandlers
  config.py        Pydantic Settings (env/.env)
  auth.py          OAuth2TokenManager (expiry/refresh) + ApiKeyProvider
  resilience.py    Tenacity retries + ErrorEnvelope/ToolError + secret redaction
  schemas.py       Strict Pydantic input/output models for every tool
  clients.py       Issue/Notification client protocols, mock + HTTP impls
  seed.py          Seeded sample SQLite DB (`python -m mcp_wrapper.seed`)
  tools/
    issues.py      search/get/create (Jira/GitHub)
    database.py    read-only SQL validation + row limits
    notifications.py Slack/Email, dry-run, idempotency store
tests/             pytest suite (mocked HTTP, auth, retry, SQL, idempotency)
.github/workflows/ci.yml   ruff + mypy + pytest on Python 3.11–3.13
```

## CI

GitHub Actions runs `ruff check`, `mypy`, and `pytest` on every push/PR
(Python 3.11, 3.12, 3.13).
