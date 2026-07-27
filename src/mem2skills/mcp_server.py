"""MCP server for mem2skills.

Thin fastmcp wrapper around mcp_tools. Keeps all logic in mcp_tools.py
so it can be tested without the fastmcp dependency.

Run: python -m mem2skills.mcp_server
"""

from collections.abc import Callable

try:
    from fastmcp import FastMCP  # type: ignore[import-not-found]
except ImportError:

    class FastMCP:  # type: ignore[no-redef]
        """Tiny decorator-compatible fallback when fastmcp is not installed."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            self.tools: list[object] = []
            self.resources: list[object] = []

        def tool(self) -> Callable[[Callable[..., str]], Callable[..., str]]:
            def decorator(fn: Callable[..., str]) -> Callable[..., str]:
                self.tools.append(fn)
                return fn

            return decorator

        def resource(self, _uri: str) -> Callable[[Callable[..., str]], Callable[..., str]]:
            def decorator(fn: Callable[..., str]) -> Callable[..., str]:
                self.resources.append(fn)
                return fn

            return decorator

        def run(self) -> None:
            raise RuntimeError("fastmcp is required to run the MCP server")


from mem2skills.mcp_tools import (
    m2s_graph_audit as _graph_audit,
)
from mem2skills.mcp_tools import (
    m2s_obsidian_open as _obsidian_open,
)
from mem2skills.mcp_tools import (
    m2s_obsidian_sync as _obsidian_sync,
)
from mem2skills.mcp_tools import (
    m2s_recall as _recall,
)
from mem2skills.mcp_tools import (
    m2s_run_pipeline as _run_pipeline,
)
from mem2skills.mcp_tools import (
    m2s_search_sessions as _search_sessions,
)
from mem2skills.mcp_tools import (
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
def m2s_recall(query: str, k: int = 5) -> str:
    """Retrieve installed skills relevant to a task description.

    Args:
        query: Free-text description of the task
        k: Maximum skills to return (default 5)
    """
    return _recall(query, k=k)


@mcp.tool()
def m2s_run_pipeline(phases: str = "extract") -> str:
    """Run mem2skills pipeline phases via subprocess.

    Args:
        phases: Comma-separated phases to run. Options: extract, analyze, synthesize, run (all).
            Default: extract
    """
    return _run_pipeline(phases=phases)


@mcp.tool()
def m2s_obsidian_sync(vault: str = "", via: str = "files") -> str:
    """Export memories, patterns, projects, and skills to Obsidian.

    Args:
        vault: Optional vault root for files mode. Uses configured obsidian.vault when empty.
        via: Transport to use: "files" or "rest".
    """
    return _obsidian_sync(vault=vault, via=via)


@mcp.tool()
def m2s_obsidian_open(note: str = "Home") -> str:
    """Open a synced note through Obsidian's REST API or return an obsidian:// URI."""
    return _obsidian_open(note=note)


@mcp.tool()
def m2s_graph_audit() -> str:
    """Audit skill provenance structurally (KG1-KG5) over the exported note graph.

    Reports which staged skills would be refused promotion because their
    derivation is not on record, a link does not resolve, or a rule the user
    wrote down prohibits what the skill does.
    """
    return _graph_audit()


@mcp.resource("mem2skills://status")
def status_resource() -> str:
    """Pipeline health snapshot."""
    return _status()


if __name__ == "__main__":
    mcp.run()
