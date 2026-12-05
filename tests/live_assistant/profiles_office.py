"""Synthetic spreadsheet transport used behind the real on-demand MCP discovery and invocation tools."""
from happy_bot.mcp_client import McpError, ToolResult
from happy_bot.tools.registry import object_schema

from .inventory import InventoryMcp


class DesktopMcp(InventoryMcp):
    def list_tools(self, server):
        if server != "office":
            return super().list_tools(server)
        workbook = {"workbook": {"type": "string", "description": "Workbook title"}}
        return [
            {"name": "list_sheets", "description": "List worksheet names in a spreadsheet workbook.",
             "inputSchema": object_schema(workbook, ["workbook"])},
            {"name": "read_range", "description": "Read spreadsheet cell values from a worksheet.",
             "inputSchema": object_schema({**workbook, "sheet": {"type": "string", "description": "Worksheet name"},
                                          "range": {"type": "string", "description": "A cell or A1 range"}},
                                         ["workbook", "sheet", "range"])},
        ]

    def call_tool(self, server, tool, arguments, timeout):
        tables = {"Forecast": {"B7": "917"}, "Receipts": {"A2:B4": "Ink Barn 233; Elm Frames 544; Amber Paper 381"}}
        if server != "office" or str(arguments.get("workbook", "")).casefold() != "spring budget":
            raise McpError("Unknown app or workbook")
        if tool == "list_sheets":
            return ToolResult("Spring budget: " + ", ".join(tables))
        if tool == "read_range":
            sheet, span = arguments.get("sheet"), arguments.get("range")
            if sheet in tables and span in tables[sheet]:
                return ToolResult(f"{sheet} {span}: {tables[sheet][span]}")
        raise McpError("Unknown spreadsheet operation, worksheet or cell range")
