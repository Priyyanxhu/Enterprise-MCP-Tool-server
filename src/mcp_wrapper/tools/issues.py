"""Issues tool: search / get / create across Jira and GitHub."""

from __future__ import annotations

from mcp_wrapper.clients import IssueClient, get_issue_client
from mcp_wrapper.config import Settings
from mcp_wrapper.schemas import (
    CreateIssueInput,
    CreateIssueOutput,
    GetIssueInput,
    IssueOutput,
    SearchIssuesInput,
    SearchIssuesOutput,
)


class IssueTool:
    def __init__(self, client: IssueClient) -> None:
        self.client = client

    @classmethod
    def from_settings(cls, settings: Settings) -> IssueTool:
        return cls(get_issue_client(settings))

    async def search(self, inp: SearchIssuesInput) -> SearchIssuesOutput:
        issues = await self.client.search(
            inp.provider, inp.query, inp.max_results, inp.project_repository
        )
        return SearchIssuesOutput(provider=inp.provider, issues=issues, count=len(issues))

    async def get(self, inp: GetIssueInput) -> IssueOutput:
        issue = await self.client.get(inp.provider, inp.issue_id, inp.project_repository)
        return IssueOutput(issue=issue)

    async def create(self, inp: CreateIssueInput) -> CreateIssueOutput:
        return CreateIssueOutput(issue=await self.client.create(inp))
