"""Research a question using the configured search role and passages from public pages."""

from __future__ import annotations

import http.client
import json
import re
from collections import Counter
from typing import Any, Callable
from urllib.parse import urldefrag

from ..instant_search import search_web
from ..mcp_client import McpError, McpManager
from ..tool_roles import RoleNotConfigured
from .finding import fetch_page
from .registry import MAX_RESULT_CHARS, RISK_READ, Tool, ToolFailure, ToolResult, cancel_requested, object_schema, report_progress

MAX_SOURCES = 3
MAX_ATTEMPTS = 6
PASSAGE_CHARS = 650


def _passages(text: str, query: str) -> str:
    """Choose two chunks containing the most distinct query terms, in document order."""
    terms = {term for term in re.findall(r"\w+", query.casefold()) if len(term) > 2}
    # Keep document scanning bounded even for very large pages.
    words = " ".join(text[:200_000].split())
    chunks = []
    start = 0
    while start < len(words):
        end = start + PASSAGE_CHARS
        if end < len(words):
            boundary = words.rfind(" ", start, end)
            if boundary > start:
                end = boundary
        chunks.append(words[start:end].strip())
        start = end + int(words[end:end + 1] == " ")

    def score(index: int) -> int:
        return len(terms.intersection(re.findall(r"\w+", chunks[index].casefold())))

    best = sorted(range(len(chunks)), key=score, reverse=True)[:2]
    return " … ".join(chunks[index] for index in sorted(best))


def _available(settings: dict) -> bool:
    role = settings.get("roles", {}).get("web_search") or {}
    entry = settings.get("tool_servers", {}).get(role.get("server")) or {}
    allowed = entry.get("tools")
    return bool(not settings.get("agent", {}).get("local_only") and entry.get("enabled", True)
                and entry.get("read_only") and role.get("tool") and (allowed is None or role["tool"] in allowed))


def _source_card(result: str) -> dict | None:
    sources = json.loads(result)["sources"]
    links = [{"url": item["url"], "title": item["title"]} for item in sources]
    return {"kind": "web_sources", "links": links} if links else None


def _plain_terms(query: str) -> bool:
    return bool(re.fullmatch(r"[\w\s.,?-]+", query) and not re.search(r"(?:^|\s)-\w", query))


def _comparison_names(query: str) -> list[str]:
    """Recognize simple named comparisons. Keep quoted queries, operators and URLs intact."""
    if not _plain_terms(query):
        return []
    pair = re.search(r"\b([\w-]+)\s+(and|vs\.?|versus)\s+([\w-]+)\b", query, re.I)
    pair_names = [pair[1], pair[3]] if pair and pair[1].casefold() != pair[3].casefold() else []
    if pair_names and pair[2].casefold() != "and":
        return pair_names
    words = query.split()
    counts = Counter(w.casefold() for w in words)
    repeated_context = sum(n >= 2 for n in counts.values()) >= 2
    if pair_names and all(n[0].isupper() for n in pair_names):
        return pair_names
    if not repeated_context and not re.search(r"\b(?:compare|comparison|between)\b", query, re.I):
        return []
    names = [w for w in words if w[:1].isupper() and counts[w.casefold()] == 1
             and w.casefold() not in {"compare", "comparison", "between"}]
    if len(names) != 2 and pair_names:
        names = pair_names
    elif len(names) != 2 and repeated_context:
        names = [w for w in words if counts[w.casefold()] == 1]
    return names if len(names) == 2 and all(re.fullmatch(r"\w+(?:-\w+)*", w) for w in names) else []


def _focused_query(query: str, name: str, names: list[str]) -> str:
    # Reuse only submitted terms. A scoped or quoted query passes through verbatim.
    if _plain_terms(query):
        other_names = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
        context = re.sub(r"(?<!\w)(?:" + other_names + r")(?!\w)", " ", query, flags=re.I)
        if context != query:
            joins = {"and", "vs", "versus", "compare", "between"}
            query = " ".join(dict.fromkeys(w for w in context.split() if w.strip(".,?").casefold() not in joins))
    return f"{name} {query}".strip()


def _subject_match(name: str, title: str, excerpt: str) -> str:
    """Return a literal page label. A possible typo needs the full label in both title and passage."""
    flags = 0 if name.isupper() and len(name) <= 3 else re.I
    exact = re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", f"{title}\n{excerpt}", flags)
    if exact:
        return exact[0]
    matches = {}
    for word in re.finditer(r"\w+", name):
        token = word[0].casefold()
        if len(token) < 5 or not token.isalpha():
            continue
        # Keep all other words and separators literal, including shared product descriptors
        # and model numbers. Similarity of the loose words in a search hit is insufficient.
        pattern = (r"(?<!\w)" + re.escape(name[:word.start()]) + r"([^\W\d_]+)"
                   + re.escape(name[word.end():]) + r"(?!\w)")
        for label in re.finditer(pattern, title[:512], re.I):
            if _one_typo(token, label[1].casefold()) and re.search(
                    r"(?<!\w)" + re.escape(label[0]) + r"(?!\w)", excerpt, re.I):
                matches[label[0].casefold()] = label[0]
                if len(matches) > 1:
                    return ""
    return next(iter(matches.values()), "")


def _one_typo(a: str, b: str) -> bool:
    """One inserted, omitted, substituted, or transposed letter."""
    if abs(len(a) - len(b)) > 1:
        return False
    different = next((i for i, (left, right) in enumerate(zip(a, b)) if left != right), min(len(a), len(b)))
    a, b = a[different:], b[different:]
    if len(a) != len(b):
        return a[1:] == b if len(a) > len(b) else b[1:] == a
    return a[1:] == b[1:] or (a[:2] == b[:2][::-1] and a[2:] == b[2:])


def _different_sites(hits):
    seen_sites = set()
    first, extra = [], []
    for hit in hits:
        site = hit.get("site_host")
        (extra if site in seen_sites else first).append(hit)
        seen_sites.add(site)
    return first + extra


def research_tool(manager: McpManager, read_settings: Callable[[], dict]) -> Tool | None:
    if not _available(read_settings()):
        return None

    def online_settings():
        if cancel_requested():
            raise ToolFailure("Web research was stopped.")
        settings = read_settings()
        if not _available(settings):
            raise ToolFailure("Web research needs online access and an enabled read-only web search source.")
        return settings

    def research(arguments: dict[str, Any]) -> str:
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip() or len(query) > 500:
            raise ToolFailure("Give a research query of 1 to 500 characters.")
        query = query.strip()
        subjects = arguments.get("subjects")
        if subjects is not None:
            if (not isinstance(subjects, list) or not 2 <= len(subjects) <= MAX_SOURCES
                    or any(not isinstance(s, str) or not 1 <= len(s.strip()) <= 80 for s in subjects)
                    or len({s.strip().casefold() for s in subjects}) != len(subjects)):
                raise ToolFailure("Give two or three distinct, named public subjects and the shared search topic.")
            subjects = [s.strip() for s in subjects]
            if any(len(s) + 1 + len(query) > 500 for s in subjects):
                raise ToolFailure("Keep the shared query and each subject within 500 characters together.")
        names = subjects or _comparison_names(query)
        # A joint topic may be fully answered by one page. Separate citations matter for comparisons.
        joint_topic = bool(names and not subjects and re.search(r"\band\b", query, re.I)
                          and not re.search(r"\b(?:compare|comparison|versus|vs|both)\b", query, re.I))
        sources, unavailable = [], []
        covered, visited, seen_pages, seen_text = set(), set(), set(), set()

        def collect(terms, target, allowance):
            settings = online_settings()
            report_progress(f"Searching for {target}…" if target else "Searching the web…")
            try:
                hits = search_web(manager, settings, terms, limit=12, timeout=20)
            except (McpError, RoleNotConfigured) as error:
                if not target:
                    raise ToolFailure(f"The configured web search failed: {error}") from error
                unavailable.append(f"The search for {target} failed: {error}"[:160])
                return
            attempts = 0
            for hit in _different_sites(hits):
                location = urldefrag(hit["location"]).url
                if location in visited:
                    continue
                if attempts >= allowance or len(visited) >= MAX_ATTEMPTS or len(sources) >= MAX_SOURCES:
                    break
                online_settings()
                visited.add(location)
                attempts += 1
                report_progress(f"Reading {hit.get('site_host') or 'web page'}…")
                try:
                    url, title, body = fetch_page(hit["location"], timeout=8)
                    excerpt = _passages(body, terms)
                    if not excerpt:
                        raise ToolFailure("No readable text.")
                except (ToolFailure, OSError, ValueError, http.client.HTTPException) as error:
                    unavailable.append(f"{hit.get('site_host') or 'page'}: {error}"[:160])
                    continue
                page = urldefrag(url).url
                if page in seen_pages or excerpt in seen_text:
                    continue
                # Search snippets and suggested titles can describe a different product from the page itself.
                label = title if title != url else ""
                matches = {n: spelling for n in names if (spelling := _subject_match(n, label, excerpt))}
                # Two nearby requested names may describe different products. One observed
                # spelling can support its exact name, but cannot resolve both subjects.
                spellings = Counter(spelling.casefold() for spelling in matches.values())
                matches = {n: spelling for n, spelling in matches.items()
                           if spelling.casefold() == n.casefold() or spellings[spelling.casefold()] == 1}
                if target and not matches:
                    continue
                new = [n for n in matches if n not in covered]
                if matches and not new and (target or not joint_topic):
                    continue
                if names and not matches and not joint_topic and len(sources) >= MAX_SOURCES - (len(names) - len(covered)):
                    continue
                # A review mentioning both names cannot replace a separate citation for each subject.
                labeled = [n for n in new if matches[n].casefold() in label.casefold()]
                candidates = labeled or new
                subject = target if target in candidates else next(iter(candidates), "")
                source = {"title": (title or url)[:160], "url": url, "passages": excerpt}
                if subject and matches[subject].casefold() != subject.casefold():
                    source["possible_spellings_on_page"] = {subject: matches[subject]}
                if len(json.dumps({"sources": [*sources, source], "unavailable": []}, ensure_ascii=False)) > MAX_RESULT_CHARS:
                    unavailable.append("A source's text and citation exceeded the remaining response space.")
                    continue
                if joint_topic:
                    covered.update(matches)
                elif subject:
                    covered.add(subject)
                seen_pages.add(page)
                seen_text.add(excerpt)
                sources.append(source)
                if (target and target == subject) or (names and not joint_topic and len(covered) == len(names)):
                    break

        if subjects:
            for name in subjects:
                if name not in covered:
                    collect(_focused_query(query, name, subjects), name, MAX_ATTEMPTS // len(subjects))
        else:
            collect(query, "", MAX_ATTEMPTS - 2 if names and not joint_topic else MAX_ATTEMPTS)
            missing = [n for n in names if n not in covered]
            if covered and len(missing) == 1 and len(sources) < MAX_SOURCES and len(visited) < MAX_ATTEMPTS:
                collect(_focused_query(query, missing[0], names), missing[0], MAX_ATTEMPTS - len(visited))
        if cancel_requested():
            raise ToolFailure("Web research was stopped.")
        missing = [n for n in names if n not in covered]
        if missing and (covered or not joint_topic):
            unavailable.insert(0, "No separate matching page verified for " + ", ".join(missing)
                               + ". Retry with the shared topic and each name or its likely spelling separately.")
        if not sources:
            reason = "; ".join(unavailable) or "No matching web pages were returned."
            raise ToolFailure(f"No source text was available for this query. {reason} Try a different query.")
        result = {"sources": sources, "unavailable": unavailable}
        while unavailable and len(json.dumps(result, ensure_ascii=False)) > MAX_RESULT_CHARS:
            unavailable.pop()
        count = len(sources)
        summary = "Read 1 source page." if count == 1 else f"Read {count} source pages."
        if missing and (covered or not joint_topic):
            summary += " Still missing a verified source for " + ", ".join(missing) + "."
        return ToolResult(json.dumps(result, ensure_ascii=False), summary)

    return Tool("research_web", "Research public questions by reading source pages. For comparisons, provide subjects "
                "separately and the shared topic as query. Check likely spellings against each page, follow up on "
                "missing subjects, and cite each finding from its primary source.",
                object_schema({"query": {"type": "string", "description": "Public search terms shared by the subjects"},
                               "subjects": {"type": "array", "minItems": 2, "maxItems": MAX_SOURCES,
                                            "items": {"type": "string"}, "description": "Names to compare separately"}},
                              ["query"]), RISK_READ, research, summarize=lambda a: f"Research {a.get('query', '')}", card=_source_card)
