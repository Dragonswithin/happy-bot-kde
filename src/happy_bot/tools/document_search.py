"""``search_documents``: the chat AI searches the user's own documents by meaning and reads the passages.

This is the retrieval half of answering from the user's files (RAG). When the user has set up the
document meaning index (``semantic_search``: folders they chose, indexed on this computer), the
model is offered this tool; each call asks ``semantic_search.passages`` for the passages nearest the
question and returns them with their file paths, so the model can answer from them and say which
file it used. Without a configured index the tool is not offered at all (``tools/catalog.py``
builds it each turn from the current settings through ``read_settings``).

The tool is ``read``. Like ``read_text_file``, what it returns goes to the AI the user chose for
the chat, local or online. The result stays under the registry's ``MAX_RESULT_CHARS``: each
passage is cut to ``PASSAGE_CHARS`` and the lowest-ranked ones are dropped until it fits, so the
JSON is never cut mid-way.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any, Callable

from .. import semantic_search
from .registry import MAX_RESULT_CHARS, RISK_READ, Tool, ToolFailure, object_schema

DEFAULT_LIMIT = 5
MAX_LIMIT = 8
PASSAGE_CHARS = 1500
MAX_QUERY_CHARS = 500


def _limit(value: Any) -> int:
    try:
        return max(1, min(MAX_LIMIT, int(value or DEFAULT_LIMIT)))
    except (TypeError, ValueError) as error:
        raise ToolFailure("limit must be a whole number") from error


def search(read_settings: Callable[[], dict[str, Any]], arguments: dict[str, Any]) -> str:
    query = str(arguments.get("query") or "").strip()[:MAX_QUERY_CHARS]
    if not query:
        raise ToolFailure("Say what to look for in the documents.")
    try:
        found = semantic_search.passages(read_settings(), query, _limit(arguments.get("limit")))
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        raise ToolFailure(str(error)) from error
    if not found:
        return "No passage in the indexed documents matches that. Try other words, or search file names."
    results = [{"path": item["path"], "title": item["title"], "text": item["text"][:PASSAGE_CHARS]} for item in found]
    while results:
        value = json.dumps(results, ensure_ascii=False)
        if len(value) <= MAX_RESULT_CHARS - 200:
            return value
        results.pop()
    return "The matching passages are too long to show. Try a narrower question."


def document_search_tools(read_settings: Callable[[], dict[str, Any]] | None) -> list[Tool]:
    """The tool, when the user has a document meaning index set up; otherwise none."""
    if read_settings is None or not read_settings().get("semantic_search", {}).get("folders"):
        return []
    return [Tool(
        "search_documents",
        "Search the user's own documents (the folders they chose for Happy Bot's document index) by meaning "
        "and read the passages that match: notes, letters, quotes, manuals, reports. Use it to answer "
        "questions about what their files say. Returns each passage with its file path; name the file you used.",
        object_schema({"query": {"type": "string", "description": "What to look for, in plain words"},
                       "limit": {"type": "integer", "description": f"Most passages to return (default "
                                 f"{DEFAULT_LIMIT}, at most {MAX_LIMIT})"}}, ["query"]),
        RISK_READ, lambda arguments: search(read_settings, arguments),
        summarize=lambda arguments: f"Search your documents for “{arguments.get('query', '?')}”",
    )]
