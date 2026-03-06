"""MCP server for mem2skills.

Thin fastmcp wrapper around mcp_tools. Keeps all logic in mcp_tools.py
so it can be tested without the fastmcp dependency.

Run: python -m mem2skills.mcp_server
"""

from fastmcp import FastMCP

from mem2skills.mcp_tools import (
    m2s_run_pipeline as _run_pipeline,
    m2s_search_sessions as _search_sessions,
    m2s_status as _status,
)

mcp = FastMCP("mem2skills", instructions="Query session history and manage the learning pipeline")


@mcp.tool()
def m2s_status() -> str:
    """Get mem2skills pipeline health: session/pattern/skill counts and last run info."""
    return _status()


@mcp.tool()
def m2s_search_sessions(query: str, project: str = "", limit: int = 20) -> str:
    """Full-text search over tool uses across all sessions.

    Args:
        query: FTS5 search query (e.g. "Read AND python", "Edit OR Write")
        project: Optional project name to filter by
        limit: Maximum results (default 20)
    """
    return _search_sessions(query, project=project, limit=limit)


@mcp.tool()
def m2s_run_pipeline(phases: str = "extract") -> str:
    """Run mem2skills pipeline phases via subprocess.

    Args:
        phases: Comma-separated phases to run. Options: extract, analyze, synthesize, run (all).
            Default: extract
    """
    return _run_pipeline(phases=phases)


@mcp.resource("mem2skills://status")
def status_resource() -> str:
    """Pipeline health snapshot."""
    return _status()


if __name__ == "__main__":
    mcp.run()
