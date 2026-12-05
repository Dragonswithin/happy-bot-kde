"""Reconcile shipped tool specifications against a catalog, without invoking installed apps."""

import re
from collections import defaultdict
from unittest.mock import patch

from happy_bot import notification_log, settings
from happy_bot.ask_stream import _delegate_tool
from happy_bot.tools import project_workspace
from happy_bot.tools.catalog import build_registry
from happy_bot.tools.choices import choice_tools


class InventoryMcp:
    """Only the role's synthetic schema, no external process is started."""
    def list_tools(self, server):
        return [{"name": "search", "inputSchema": {"type": "object"}}]


def enabled_settings():
    value = settings.default_settings()
    value["pim"]["dav"].update(url="https://dav.invalid", user="tester", password="fixture")
    value["pim"]["mail"].update(address="tester@example.invalid", user="tester", password="fixture",
                                imap_host="imap.invalid", smtp_host="smtp.invalid")
    value["photos"].update(enabled=True, source="folders", folders=["/fixtures/photos"])
    value["pictures"]["enabled"] = True
    value["semantic_search"]["folders"] = ["/fixtures/documents"]
    value["home"].update(url="http://home.invalid", token="fixture")
    value["tool_servers"] = {"index": {"enabled": True, "read_only": True},
                             "web": {"enabled": True, "read_only": True},
                             "office": {"enabled": True, "read_only": True, "on_demand": True,
                                        "description": "Spreadsheets, worksheets and cell values in connected workbooks"}}
    value["roles"] = {"file_search": {"server": "index", "tool": "search", "query_argument": "query"},
                      "web_search": {"server": "web", "tool": "search", "query_argument": "query"}}
    return value


def shipped_tools():
    value = enabled_settings()
    with patch.object(notification_log, "current", return_value=object()):
        registry, warnings = build_registry(InventoryMcp(), value, lambda: value, lambda _: value)
    if warnings:
        raise ValueError("Could not enumerate the synthetic registry: " + str(warnings))
    tools = set(registry.names())
    tools.update(tool.name for tool in choice_tools())
    tools.update((project_workspace.selection_tool().name, _delegate_tool([], lambda _: None).name))
    return tools


def external_coverage():
    """Report the configured inventory; do not start someone's live tool servers just to run a test."""
    configured = settings.load_settings()
    enabled = {name: entry for name, entry in configured.get("tool_servers", {}).items() if entry.get("enabled", True)}
    result = {name: {"configured_operations": entry.get("tools"), "on_demand": bool(entry.get("on_demand")),
                   "scope": "configured external service; synthetic equivalents are reported separately"}
            for name, entry in sorted(enabled.items())}
    if configured.get("agent", {}).get("load_plugins"):
        from happy_bot.tools.plugins import plugin_dir
        for plugin in sorted(plugin_dir().glob("*.py")):
            result[f"plugin/{plugin.stem}"] = {"configured_operations": None,
                                               "scope": "local plugin; operation inventory requires its own disposable fixture"}
    return result


def audit(cases, required=None):
    required = shipped_tools() if required is None else required
    problems = []
    ids = set()
    prompts = set()
    by_tool = defaultdict(list)
    for case in cases:
        if not re.fullmatch(r"[a-z0-9][a-zA-Z0-9._-]*", case.id) or case.id in ids:
            problems.append(f"Invalid or duplicate case id {case.id!r}")
        ids.add(case.id)
        prompt = " ".join(case.prompt.casefold().split())
        if not prompt or prompt in prompts:
            problems.append(f"Empty or duplicate clear request in {case.id}")
        prompts.add(prompt)
        if (not case.oracle or not case.typo.strip() or case.prompt == case.typo
                or not case.conversation or not all(s.strip() for s in case.conversation)
                or case.conversation == (case.prompt,)):
            problems.append(f"{case.id} needs three distinct forms and an outcome check")
        for tool in case.tools:
            by_tool[tool].append(case.id)
    if len(ids) < 400:
        problems.append(f"Only {len(ids)} distinct tasks are cataloged; 400 are required.")
    return {"tasks": len(ids), "variants": len(ids) * 3, "shipped": sorted(required),
            "by_tool": dict(sorted(by_tool.items())), "unmapped": sorted(required - set(by_tool)),
            "errors": problems}
