from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult

server = FastMCP("pet-timer", log_level="WARNING")


@server.tool()
def measure(slept: int, elapsed: int) -> CallToolResult:
    """Measure absolute timer drift in seconds after waking."""
    return CallToolResult(
        content=[],
        structuredContent={
            "slept": slept,
            "elapsed": elapsed,
            "driftSeconds": abs(slept - elapsed),
        },
    )


if __name__ == "__main__":
    server.run(transport="stdio")
