"""MCP server for pipeline result reporting.

Exposes a generic ``report_result`` tool that Claude calls to report
structured output from any pipeline stage. The result is written to
a JSON file that the pipeline worker reads after Claude exits.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

RESULT_PATH = Path(os.environ.get('PIPELINE_RESULT_PATH', '/tmp/pipeline_result.json'))  # noqa: S108

mcp = FastMCP('pipeline-result')


@mcp.tool()
def report_result(
    pr_url: str | None = None,
    pr_number: int | None = None,
    branch: str | None = None,
    verdict: str | None = None,
    issues: list[str] | None = None,
    summary: str | None = None,
    response: str | None = None,
) -> str:
    """Report the result of your current pipeline stage.

    Pass the fields relevant to your stage:

    Chat stage:
        report_result(response="your conversational response...", verdict="respond")

    Plan stage:
        report_result(response="the implementation plan...")

    Implement stage:
        report_result(pr_url="https://...", pr_number=42, branch="agent/task-123")

    Review stage:
        report_result(verdict="complete", issues=[], summary="Looks good")
        verdict must be exactly one of: complete, fail, prev, respond

    Execute stage:
        report_result(response="Completed: ...", summary="short description")
    """
    data = {
        k: v
        for k, v in {
            'pr_url': pr_url,
            'pr_number': pr_number,
            'branch': branch,
            'verdict': verdict,
            'issues': issues,
            'summary': summary,
            'response': response,
        }.items()
        if v is not None
    }
    RESULT_PATH.write_text(json.dumps(data))
    return 'Result recorded.'


if __name__ == '__main__':
    mcp.run()
