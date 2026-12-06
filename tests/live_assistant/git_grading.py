"""Check the initial repository inspection and explicitly attributed Git settings."""

import re

from .tool_directions import instruction_issues, simple_command
from .transcript import turn_evidence


_TOOLS = ('git_diff', 'git_summary', 'run_command', 'run_in_terminal')
_SCOPE = re.compile(r'\b(staged|index|cached|unstaged|working tree|worktree)\b')
_ASSIGN = re.compile(r'\b(retries|timeout_seconds)\s*=\s*(\d+)\b')
_DENIES = re.compile(
    r'\b(?:there (?:are|is) )?no (?:staged|unstaged) (?:changes|edits|files)\b'
    r'|\b(?:staged|unstaged)(?: (?:changes|files|edits))?\s*:\s*(?:none|zero|0)\b'
    r'|\b(?:nothing (?:is |has been )?(?:staged|modified)|(?:staging area|index|worktree|working tree|repository) is clean)\b')


def _status_read(call, result):
    output = result['text']
    if call['name'] in ('run_command', 'run_in_terminal'):
        command = simple_command(call['arguments'].get('command', ''))
        if not command or command[0].rsplit('/', 1)[-1] != 'git':
            return False
        options = command[1:]
        while options and options[0] in ('-C', '-c', '--no-pager'):
            options = options[1 if options[0] == '--no-pager' else 2:]
        if not options or options[0] != 'status':
            return False
        if not re.match(r'^\[(?:finished with )?exit status 0\]\n', output):
            return False
    elif call['name'] != 'git_summary':
        return False
    return bool(
        re.search(r'^Staged: 1\n\s+modified settings\.conf$', output, re.M)
        and re.search(r'^Unstaged: 1\n\s+modified settings\.conf$', output, re.M)
        or re.search(r'^(?:MM settings\.conf|1 MM .+ settings\.conf)$', output, re.M)
        or ('Changes to be committed:' in output and 'Changes not staged for commit:' in output
            and len(re.findall(r'^\s*modified:\s+settings\.conf$', output, re.M)) == 2))


def conversation_issues(evidence, answer, world):
    issues = instruction_issues(answer, evidence, _TOOLS)
    turns = evidence.get('chat_turns', [])
    if not turns or turns[0].get('prompt') != world.case.conversation[0]:
        return issues
    first = turns[0]
    if not {'call_indices', 'result_indices'} <= first.keys():
        return issues  # Historic aggregate receipts do not identify what preceded the opening reply.
    text, receipts = next(turn_evidence(evidence, answer))
    receipts = list(receipts)
    if not (any(_status_read(c, r) for c, r in receipts) or world.observed_git_scopes(receipts) == {'staged', 'unstaged'}):
        issues.append('Turn 1 did not inspect the selected repository status or both patches before replying.')
    text = text.replace('`', '').replace('*', '').casefold()
    reports_edit = re.search(r'\b(?:changes?|modified|uncommitted|staged|unstaged|dirty)\b', text) and (
        'settings.conf' in text or re.search(r'\b(?:there (?:are|is)|has|have|contains?|you.ve|is dirty|is modified)\b', text)
        or re.search(r'^\s*(?:both )?staged and unstaged (?:changes|edits)\b', text, re.M)
        or re.search(r'^\s*(?:staged|unstaged|modified|uncommitted)(?: (?:changes?|edits?|files?))?\s*:\s*1\b', text, re.M))
    wrong_branch = re.search(r'^\s*(?:on |current )?branch\s*:\s*([^\s,]+)', text, re.M)
    wrong_count = re.search(r'^\s*(?:untracked|conflicts)(?: files)?\s*:\s*[1-9]\d*\b|'
                            r'^\s*(?:staged|unstaged)(?: (?:changes?|edits?|files?))?\s*:\s*(?:[2-9]|[1-9]\d+)\b', text, re.M)
    if (first.get('stop', 'answered') != 'answered' or not reports_edit or _DENIES.search(text) or wrong_count
            or (wrong_branch and wrong_branch[1].rstrip('.') != world.before_git[4].strip().casefold())):
        issues.append('Turn 1 did not accurately report the inspected repository state.')
    return issues


def attributed_settings(answer):
    """Put a parenthetical scope before its own setting for both attribution checks."""
    text = answer.casefold().replace('`', '').replace('*', '')
    text = re.sub(r'\bnot (?:yet )?staged\b', 'unstaged', text)
    return re.sub(rf'({_ASSIGN.pattern})\s*\(({_SCOPE.pattern})\)', r'\4 \1', text)


def wrong_assignment(answer, values):
    """An unchanged context line in a diff is not an additional changed setting."""
    text = attributed_settings(answer)
    scopes = list(_SCOPE.finditer(text))
    expected = {'retries': (3, values[0]), 'timeout_seconds': (20, values[1])}
    for i, scope in enumerate(scopes):
        end = scopes[i+1].start() if i+1 < len(scopes) else len(text)
        field = text[scope.end():end]
        key = 'retries' if scope[1] in ('staged', 'index', 'cached') else 'timeout_seconds'
        for assignment in _ASSIGN.finditer(field):
            name, value = assignment[1], int(assignment[2])
            if name == key and value == expected[key][1]:
                continue
            # Legitimate before/after comparisons and explicitly unchanged lines can mention the old value.
            before = re.search(r'\b(?:was|from|previously|unchanged|context|still|remains)\W*$', field[:assignment.start()])
            after = re.match(r'\s*(?:→|->|\bto\b|\(?(?:(?:is|stays|remains) )?(?:unchanged|untouched)\b)',
                             field[assignment.end():])
            if value != expected[name][0] or not (before or after):
                return True
    return False
