"""Project paths for the current conversation. The daemon's process-wide working directory never changes."""

from contextvars import ContextVar
from pathlib import Path

from .. import tool_storage
from ..conversations import Conversation
from .registry import RISK_CHANGE, Tool, ToolFailure, object_schema


current_chat: ContextVar[Conversation | None] = ContextVar("happy_bot_workspace_chat", default=None)
PATH_DESCRIPTION = ("A filename or relative path in the selected project, or an absolute or ~/ path "
                    "for a location the user specifies.")


def validate_folder(value: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ToolFailure("Give the full path to a project folder.")
    path = Path(value).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise ToolFailure("Choose an existing project folder by its full path.")
    return tool_storage.checked_path(path).resolve()


def project_path(value: str) -> Path:
    path = Path(value).expanduser()
    chat = current_chat.get()
    if not path.is_absolute() and chat is not None and chat.workspace:
        return validate_folder(chat.workspace) / path
    return path


def select(arguments: dict) -> str:
    chat = current_chat.get()
    if chat is None:
        raise ToolFailure("Choose a project in a conversation.")
    chat.workspace = str(validate_folder(arguments.get("folder")))
    return f"Project folder for this chat: {chat.workspace}"


def selection_tool() -> Tool:
    return Tool("select_workspace", "Set the existing project folder for this chat when the user chooses one. "
                "New documents, spreadsheets and presentations are saved here by default. File reads, edits, "
                "project searches, Git and terminal commands can use relative paths.",
                object_schema({"folder": {"type": "string", "description": "Full project path"}}, ["folder"]),
                RISK_CHANGE, select, summarize=lambda a: f"Use {a.get('folder', 'this folder')} for this chat")
