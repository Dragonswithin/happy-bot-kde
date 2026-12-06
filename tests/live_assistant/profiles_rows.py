"""Reads the simulated desktop answers from fixed rows, and what they say when nothing matches.

profiles_data.ROWS and FILTERED hold labelled answers for the tools that search something the fixture
does not model further: software catalogues, KDE settings, contacts, bookmarks, photos, documents, the
journal, containers, places, weather, web pages and web searches. read_rows() prints the rows a
request's words select. select() ranks rows by the words they share with the request; a path, an
address and a repository must match exactly, so a missing target never gets another target's answer.

A request that selects nothing is answered as the production tool answers a search that finds nothing:
with its sentence where it has one, and with its refusal where production fails (a place the weather
service does not know, a page that cannot be fetched, a folder that is not a repository). A refusal is a
ValueError, which World.call passes on as the tool's own. A tool that needs words and is given none
refuses as production does (NO_WORDS) instead of listing every row. The words are the production
handlers'; tests/test_live_catalog_nothing_found.py checks each against the handler's source.

World.read (profiles.py) calls read_rows() for the tools in ROWS and FILTERED, and uses select(),
lines() and normalized() for the reads it builds from World.state. The grader (profiles_grading.py)
compares with normalized() too.
"""

import json
import re
from urllib.parse import urlsplit

from .profiles_backends import package_commands, software_search
from .profiles_data import FILTERED, INSTALLED_SOFTWARE, ROWS, SERVICES

# The argument that carries a tool's search words: the first of these that the request holds.
SELECTORS = ("repository", "unit", "user_unit", "words", "query", "logs_of", "place", "text", "window", "name",
             "path", "device", "url", "contains", "app")
# Tools whose target is a path, a folder or a container's name: only the same one matches. A web address is
# matched in read_rows, which reads it with or without a closing slash.
EXACT = ("file_origin", "git_summary", "containers")
# What production refuses with when the words it needs are empty: tool, the argument, its refusal.
NO_WORDS = {
    "search_software": ("query", "'query' must be a short name to search for"),
    "verify_app_install": ("name", "'name' is required: the application's name, for example 'Ladybird'"),
    "find_desktop_setting": ("words", 'say what the setting is about, such as "animation speed"'),
    "find_contact": ("words", "say whom to look for"),
    "search_photos": ("query", "Say what the photos show, or whose they are."),
    "search_documents": ("query", "Say what to look for in the documents."),
    "find_place": ("query", "a place name or address is required"),
    "weather": ("place", "'place' is required: a city or town name"),
    "research_web": ("query", "Give a research query of 1 to 500 characters."),
}
# A search that finds nothing is an answer, in these words.
NOTHING_FOUND = {
    "browser_bookmarks": "No bookmark matches.",
    "recent_files": "No recently used file matches.",
    # The simulated desktop searches the user's picture folders, not a photo service.
    "search_photos": "No photo in the user's picture folders matches that. This photo search knows dates, places, "
                     "cameras and folder or file names only, not what the pictures show.",
    "search_documents": "No passage in the indexed documents matches that. Try other words, or search file names.",
    # journalctl's own line, which read_journal passes on (developer.NO_ENTRIES).
    "read_journal": "-- No entries --",
    # The fixture's own words, as the two connected searches' results are: which server answers is the user's choice.
    "index__search": "No results.",
    "web__search": "No results.",
}


def words(text):
    tokens = re.findall(r"[a-z0-9]+", str(text).casefold())
    return {token.removesuffix("s") if len(token) > 3 else token for token in tokens} - {
        "a", "of", "the", "to", "in", "my", "is", "what", "for", "and", "on"}


def select(rows, query, exact=False):
    """The rows a request means: all of them without a query, else those sharing the most words with it."""
    if not query:
        return rows
    ranked = []
    for label, value in rows:
        if exact:
            rank = int(str(query).strip().casefold() == label.casefold())
        else:
            rank = len(words(query) & words(label))
        if rank:
            ranked.append((rank, label, value))
    if not ranked:
        return []
    best = max(row[0] for row in ranked)
    return [(label, val) for rank, label, val in ranked if rank == best]


def lines(rows):
    if not rows:
        raise ValueError("No matching fixture records")  # A read with nothing to show says so before it gets here.
    return "\n".join(f"{key}: {value}" for key, value in rows)


def normalized(value):
    """Text in lower case with single spaces, for comparing what was asked with what is held."""
    return " ".join(str(value).strip().casefold().split())


def said(a, key):
    """An argument's words with single spaces, as most production handlers tidy them."""
    return " ".join(str(a.get(key) or "").split())


def nothing_found(world, n, a):
    """What the production tool says when its search finds nothing, as an answer or as the refusal it raises."""
    if n in NOTHING_FOUND:
        return NOTHING_FOUND[n]
    if n == "search_software":
        return software_search(world, n, a)  # Production's own report: no catalogue has the name.
    if n == "find_desktop_setting":
        return f"No KDE setting or System Settings page matches {str(a['words']).strip()!r}."
    if n == "find_contact":
        return f"No contact matches {said(a, 'words')!r}."
    if n == "find_place":
        return f"No place matches '{a['query']}'."
    if n == "recent_updates":
        return f"No package changes are recorded for {str(a['package']).lower()}."
    if n == "file_origin" and world.exists(a["path"]):
        return "The file does not record where it came from."
    if n == "containers":
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", a["logs_of"].strip()):
            raise ValueError("'logs_of' must be a container name")
        return f"Error response from daemon: No such container: {a['logs_of'].strip()}"  # Docker's words, passed on.
    if n == "read_web_page":
        address = urlsplit(a["url"].strip())
        hosts = {urlsplit(url).hostname for url, _ in ROWS[n]}
        reason = ("<urlopen error A valid HTTP or HTTPS service address is required.>"
                  if address.scheme not in ("http", "https") or not address.hostname
                  else "HTTP Error 404: Not Found" if address.hostname in hosts
                  else "<urlopen error [Errno -2] Name or service not known>")
        raise ValueError(f"the page could not be fetched: {reason}")
    raise ValueError({
        "verify_app_install": f"No launcher entry for '{a.get('name')}' exists in any application folder. Either the "
                              "install did not finish, or the package has no desktop entry (check that the package "
                              "is installed and how it is started).",
        "file_origin": f"{a.get('path')} does not exist",
        "git_summary": f"{a.get('repository')} is not a Git repository with a working tree."
                       if world.is_directory(a.get("repository", "")) else f"{a.get('repository')} is not a folder",
        "weather": f"no place called '{said(a, 'place')}' was found; add the country, for example 'Paris, France'",
        "research_web": "No source text was available for this query. No matching web pages were returned. "
                        "Try a different query.",
    }[n])


def read_rows(world, n, a):
    """Answer a tool in ROWS or FILTERED from its rows, or as production answers when nothing matches."""
    if n in NO_WORDS and not said(a, NO_WORDS[n][0]):
        raise ValueError(NO_WORDS[n][1])
    if n in FILTERED:
        key, rows = FILTERED[n]
        return lines(found) if (found := select(rows, a.get(key))) else nothing_found(world, n, a)
    if n == "search_software" and a.get("operation") == "commands":
        return package_commands(world, n, a)
    if n == "search_software" and a.get("installed_only") and a.get("operation", "inspect") == "inspect":
        found = select(INSTALLED_SOFTWARE, a["query"])
        return "Verified installed packages: " + lines(found) if found else nothing_found(world, n, a)
    rows = ROWS[n]
    if n == "research_web":
        pages = [page for _, page in select(rows, " ".join([a["query"], *a.get("subjects", [])]))]
        return json.dumps({"sources": pages, "unavailable": []}) if pages else nothing_found(world, n, a)
    if n == "containers" and not a.get("logs_of"):
        return "ink-worker: restarting; press-db: healthy"
    selector = next((a[key] for key in SELECTORS if a.get(key)), "")
    if n == "web__search":
        # A search lists titles and addresses. What a page says is read from the page.
        return "\n".join(line for _, line in select(rows, selector)) or nothing_found(world, n, a)
    if n == "read_web_page":
        page = select(rows, str(selector).strip().rstrip("/"), exact=True)
        return page[0][1] if page else nothing_found(world, n, a)
    if n == "read_journal" and a.get("unit"):
        # journalctl shows one unit's entries, named with or without ".service"; other words then narrow those.
        # The log of one of the user's own services is not in the system journal, where a call that says
        # user_unit false looks; a call that leaves it out looks in both, as production does.
        unit = a["unit"].strip().casefold()
        rows = [row for row in rows if row[0].casefold() in (unit, unit + ".service")
                and not (a.get("user_unit") is False and row[0] in SERVICES)]
        selector = a.get("contains", "") if rows else selector
    if n == "git_summary":
        if not selector:
            # The engine names the chat's project folder for a tool that is given none; without one production refuses.
            raise ValueError("Choose a project folder or give the path to the Git repository.")
        root = rows[0][0]
        selector = root if (selector + "/").startswith(root + "/") else selector  # git answers from any folder inside.
    found = select(rows, selector, exact=n in EXACT)
    return lines(found) if found else nothing_found(world, n, a)
