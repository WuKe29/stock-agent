"""MCP client utilities for connecting to external MCP servers."""

from langchain_mcp_adapters.client import MultiServerMCPClient


def create_mcp_client(server_configs: dict) -> MultiServerMCPClient:
    """Create an MCP client that connects to multiple MCP servers.

    server_configs format:
    {
        "server_name": {
            "command": "python",
            "args": ["-m", "some_mcp_server"],
            "transport": "stdio",
        }
    }

    Or for SSE transport:
    {
        "server_name": {
            "url": "http://localhost:8080/sse",
            "transport": "sse",
        }
    }
    """
    return MultiServerMCPClient(server_configs)
