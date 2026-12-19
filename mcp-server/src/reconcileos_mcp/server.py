"""MCP SDK server wiring and stdio entrypoint."""

from __future__ import annotations

from typing import Any

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from . import __version__
from .projections import compact_json
from .runtime import McpRuntime

SERVER_NAME = "reconcileos-mcp"


def build_server(runtime: McpRuntime) -> Server[Any]:
    contract = runtime.contract

    async def on_list_tools(
        ctx: Any, params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        tools: list[types.Tool] = []
        for name in contract.tool_order:
            spec = contract.tools[name]
            tools.append(
                types.Tool(
                    name=name,
                    description=spec.description,
                    input_schema=spec.input_schema,
                    output_schema=spec.output_schema,
                    annotations=types.ToolAnnotations(
                        read_only_hint=True,
                        destructive_hint=False,
                        idempotent_hint=True,
                        open_world_hint=False,
                    ),
                )
            )
        return types.ListToolsResult(tools=tools)

    async def on_call_tool(
        ctx: Any, params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        arguments: object = params.arguments if params.arguments is not None else {}
        payload = await runtime.call_tool(params.name, arguments)
        text = compact_json(payload)
        is_error = "error_code" in payload
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=text)],
            structured_content=payload,
            is_error=is_error,
        )

    return Server(
        SERVER_NAME,
        version=__version__,
        instructions=(
            "Read-only ReconcileOS case access. Three fixed GET-backed tools; "
            "no write, approval, simulation, policy, ERP or generic HTTP tools."
        ),
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
    )


async def serve_stdio(runtime: McpRuntime) -> None:
    server = build_server(runtime)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(),
        )
