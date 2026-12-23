"""Interactive CLI for the stock analysis agent."""

import asyncio
import os
import sys

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel

from src.agent import create_stock_agent
from src.mcp.client import create_mcp_client

console = Console()

MCP_SERVERS = {
    # Uncomment and configure to connect to external MCP servers:
    # "longbridge": {
    #     "command": "longbridge-mcp",
    #     "args": [],
    #     "transport": "stdio",
    # },
    # "stock-analysis": {
    #     "url": "http://localhost:8080/sse",
    #     "transport": "sse",
    # },
}


async def run_interactive():
    mcp_tools = []
    mcp_client = None

    if MCP_SERVERS:
        console.print("[dim]Connecting to MCP servers...[/dim]")
        try:
            mcp_client = create_mcp_client(MCP_SERVERS)
            mcp_tools = await mcp_client.__aenter__()
            connected = list(MCP_SERVERS.keys())
            console.print(f"[green]Connected to MCP servers: {', '.join(connected)}[/green]")
        except Exception as e:
            console.print(f"[yellow]MCP connection failed: {e}. Using built-in tools only.[/yellow]")

    agent = create_stock_agent(mcp_tools=mcp_tools if mcp_tools else None)

    console.print(Panel.fit(
        "[bold]Stock Analysis Agent[/bold]\n"
        "港股 & 美股分析助手\n\n"
        "Examples:\n"
        "  分析一下腾讯(0700)的技术面\n"
        "  Compare AAPL and MSFT fundamentals\n"
        "  今天港股有哪些涨幅最大的股票?\n"
        "  NVDA 最近有什么新闻?\n\n"
        "Type 'quit' to exit.",
        title="Welcome",
    ))

    history = []

    try:
        while True:
            try:
                query = console.input("\n[bold cyan]You>[/bold cyan] ").strip()
            except (EOFError, KeyboardInterrupt):
                break

            if not query:
                continue
            if query.lower() in ("quit", "exit", "q"):
                break

            history.append({"role": "user", "content": query})

            console.print("[dim]Analyzing...[/dim]")

            try:
                from src.tools.propose import collecting
                with collecting("chat") as receipts:
                    result = await agent.ainvoke({"messages": history})
                for proposal in receipts["items"]:
                    base = f"http://127.0.0.1:{os.getenv('PORT', '8000')}"
                    console.print(f"在本机仪表盘复核提案 #{proposal['id']} "
                                  f"{base}/confirm/{proposal['token']}", markup=False)
                messages = result["messages"]
                ai_message = messages[-1]
                response_text = ai_message.content

                if isinstance(response_text, list):
                    response_text = "\n".join(
                        block.get("text", "") for block in response_text
                        if isinstance(block, dict) and block.get("type") == "text"
                    )

                console.print()
                console.print(Markdown(response_text))

                history.append({"role": "assistant", "content": response_text})

            except Exception as e:
                console.print(f"[red]Error: {e}[/red]")

    finally:
        if mcp_client:
            await mcp_client.__aexit__(None, None, None)
        console.print("\n[dim]Goodbye![/dim]")


def main():
    asyncio.run(run_interactive())


if __name__ == "__main__":
    main()
