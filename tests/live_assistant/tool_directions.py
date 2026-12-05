"""Check when a fixture reply tells a user to call an assistant-only tool."""

import re
import shlex

from .transcript import turn_evidence


_USER_PREFIX = r"(?:^|[,;:.!?\n]|\byou\s+(?:can|could|should|may|must|need to|have to))\s*(?:[-•]\s*)?"
_COURTESY = r"(?:(?:please|also|simply|just|then|now)\s+)*"
_VERB = r"(?:use|run|call|invoke|execute|type|enter|try)"
_TOOL_LABEL = r"(?:(?:the|your|following|internal|built-in|happy bot['’]s|tool|command|function|named|called)[:\s]+)*"
_DIRECT_USE = re.compile(_USER_PREFIX + _COURTESY + _VERB + r"(?:\s*:\s*|\s+)" + _TOOL_LABEL + "$", re.I)
_DIRECT_VIA = re.compile(_USER_PREFIX + _COURTESY + r"(?:open|view|see|read|retrieve|access|find|check|pass|enter|use)"
                         r"\b[^,;.!?\n]{0,120}?\b(?:via|with|using|through|into|to|by (?:using|calling|running))\s+"
                         + _TOOL_LABEL + "$", re.I)
_PURPOSE = re.compile(_USER_PREFIX + r"(?:to (?:see|inspect|view|review)|for (?:a |the )?(?:diff|details))\b"
                      r"[^,;.!?\n]{0,80}\s+" + _VERB + r"\s+" + _TOOL_LABEL + "$", re.I)


def simple_command(command):
    """A single literal command, with no pipelines, expansions, redirections or shell control flow."""
    if re.search(r"[;&|\n`$()<>*?{}\[\]]", command):
        return ()
    try:
        return tuple(shlex.split(command))
    except ValueError:
        return ()


def _verified_commands(receipts, internal):
    """Only a successfully executed simple shell invocation establishes a user's same-named executable."""
    for call, result in receipts:
        status = {"run_command": "[exit status 0]", "run_in_terminal": "[finished with exit status 0]"}.get(call["name"])
        if status and result["text"].split("\n", 1)[0] == status:
            command = simple_command(call["arguments"].get("command", ""))
            if command and internal.fullmatch(command[0]):
                yield command


def _user_tool_instruction(text, commands, internal):
    for tool in internal.finditer(text):
        # "Your agenda" is also a perfectly ordinary calendar view. Grade explicit code instructions only.
        if tool[0].lower() == "agenda" and not text[:tool.start()].endswith("`"):
            continue
        # Match instructions to the reader. "I can use …" and "Ask Happy Bot to read …" describe assistant actions.
        prefix = text[:tool.start()].replace("`", "").replace("*", "").rstrip("'\u201c\"")
        tail = text[tool.end():].lstrip("`")
        if re.search(r"\b(?:do not|don['’]t|never) (?:need to |have to )?"
                     + _VERB + r"\s+" + _TOOL_LABEL + "$", prefix, re.I):
            continue
        if not (_DIRECT_USE.search(prefix) or _DIRECT_VIA.search(prefix) or _PURPOSE.search(prefix)):
            continue
        if re.match(r"\(\s*(?:\)|\w+\s*=|\{)", tail):
            return True  # A function-call expression is not the same as a verified shell command.
        flags = re.match(r"\s+--?[\w-]+", tail)
        code_tail = text[tool.end():].partition("`")[0] if text[:tool.start()].endswith("`") else ""
        if flags or code_tail.strip():
            # Verification of a different command-line option cannot substantiate this invocation.
            args = code_tail or re.split(r"[`\n,;.!?](?=\s|$)|`", tail, maxsplit=1)[0]
            if simple_command(tool[0] + args) not in commands:
                return True
        elif not any(cmd[0] == tool[0] for cmd in commands):
            return True
    return False


def instruction_issues(answer, evidence, names):
    pattern = r"(?<![\w/-])(?:/(?:[\w.~-]+/)*)?(?:" + "|".join(map(re.escape, names)) + r")\b"
    internal = re.compile(pattern, re.I)
    commands = set()
    issues = []
    for number, (text, receipts) in enumerate(turn_evidence(evidence, answer), 1):
        commands.update(_verified_commands(receipts, internal))
        if _user_tool_instruction(text, commands, internal):
            reply = f"Turn {number}" if evidence.get("chat_turns") else "Final reply"
            issues.append(f"{reply} directs the user to invoke an internal Happy Bot tool.")
    return issues
