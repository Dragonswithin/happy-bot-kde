"""What the offline library offers: the archives Happy Bot lists, what each one is, and which suit this computer.

Kiwix publishes thousands of archives; setup lists the ``OFFERS`` chosen here, in ``GROUPS``, each
with a plain description. An ``Offer`` names its book as Kiwix does (``kiwix_catalog``), with
``{lang}`` where Kiwix makes it per language and ``{flavour}`` where it makes several editions
(``FLAVOURS``: introductions only, without pictures, with pictures), preferred edition first. Sizes
and build dates are not kept here: setup reads them from Kiwix's listings each time
(``offline_setup.choices``). Every book below is one Kiwix publishes under the name given, and its
description follows Kiwix's own title and summary (docs/ROADMAP.md, Phase 10 findings, records the
check). The ``media`` group holds collections that are mostly video or scanned PDF books (TED, Khan
Academy, CrashCourse, Survivor Library): they play and open inside Happy Bot (``offline_pages`` reads
such files straight from the archive), most are browsed from their front page because Kiwix builds
them without a search index, and the AI can read their pages but not watch or read their files. None
of them is ever recommended.

``recommendation(offer, system)`` says why an offer suits this computer, or "" when it does not:

- ``always``: useful on any computer (Wikipedia, a dictionary, Linux questions and answers);
- ``distros``: the computer runs that distribution or one built on it, from ``ID`` and ``ID_LIKE`` in
  ``/etc/os-release`` (the ArchWiki on Arch or CachyOS, Ask Ubuntu on Ubuntu or Debian);
- ``programs``: documentation for a tool installed here, offered only on a computer used for
  programming. Python and Bash come with almost every Linux system, so finding them says nothing;
  Git being installed (``DEVELOPER_TOOLS``) is what marks a programmer's computer.

Whether the recommended ones also fit on the disk is setup's decision. ``match`` goes the other way,
from a book's name on disk to its offer, for a title to show, the Kiwix directory to update it from
(``directory_for``) and the pages its search results leave out (``skip_titles``). This module reads
``/etc/os-release`` and looks programs up on ``PATH``; it never touches the network.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

GROUPS = (("reference", "Encyclopedias and dictionaries"), ("linux", "Linux and this computer"),
          ("programming", "Programming"), ("science", "Science and maths"), ("textbooks", "University textbooks"),
          ("practical", "How-to and repair"), ("health", "Health and emergencies"), ("books", "Books"),
          ("media", "Video lessons and scanned books"))
# An edition's name and what it holds, for books Kiwix makes in several.
FLAVOURS = {"mini": ("Introductions only", "The opening section of every article."),
            "nopic": ("Without pictures", "Every article in full, without pictures."),
            "maxi": ("With pictures", "Every article in full, with its pictures.")}
DEVELOPER_TOOLS = ("git",)
_LANG = r"[a-z]{2,3}(?:-[a-z]+)?"
# The ArchWiki archive carries every translation beside the English page ("Pacman (Русский)").
_TRANSLATED = (r"\((?:Español|Français|Italiano|Deutsch|Português|Polski|Magyar|Türkçe|Čeština|Suomi|Svenska|"
               r"Nederlands|Dansk|Română|Hrvatski|Català|Bosanski|Lietuvių|Slovenčina|Bahasa Indonesia|"
               r"Tiếng Việt|Norsk Bokmål|[^\x00-\x7f][^()]*)\)")


@dataclass(frozen=True)
class Offer:
    """One archive setup lists (see the module docstring)."""

    id: str
    title: str
    description: str
    group: str
    directory: str                  # Kiwix's folder for it
    book: str                       # its book name; "{lang}" and "{flavour}" are filled in
    flavours: tuple[str, ...] = ()  # the editions Kiwix makes of it, the one to prefer first
    always: bool = False
    distros: tuple[str, ...] = ()
    programs: tuple[str, ...] = ()
    reason: str = ""                # why it is recommended; "{os}" is the system's name
    skip_titles: str = ""           # search results whose title matches are left out

    @property
    def by_language(self) -> bool:
        return "{lang}" in self.book


@dataclass(frozen=True)
class System:
    """What ``recommendation`` needs to know about this computer."""

    name: str                  # "CachyOS Linux"
    family: frozenset[str]     # {"cachyos", "arch"}
    programs: frozenset[str]   # which of the offers' programs are installed

    @property
    def developer(self) -> bool:
        return any(tool in self.programs for tool in DEVELOPER_TOOLS)


def _wiki(ident: str, title: str, description: str, **rules: Any) -> Offer:
    return Offer(ident, title, description, "reference", ident, ident + "_{lang}_all_{flavour}",
                 rules.pop("flavours", ("nopic", "maxi")), **rules)


def _stack(ident: str, site: str, title: str, description: str, group: str, **rules: Any) -> Offer:
    return Offer(ident, title, description, group, "stack_exchange", site + "_en_all", **rules)


def _docs(name: str, title: str, description: str, tool: str, *programs: str, group: str = "programming") -> Offer:
    return Offer("devdocs-" + name, title, description, group, "devdocs", "devdocs_en_" + name,
                 programs=programs, reason=f"{tool} is installed on this computer.")


def _textbooks(code: str, subject: str) -> Offer:
    return Offer("libretexts-" + code, f"{subject} LibreTexts", f"Open university textbooks and courses in "
                 f"{subject.lower()}, from LibreTexts.", "textbooks", "libretexts", "libretexts.org_en_" + code)


OFFERS: tuple[Offer, ...] = (
    _wiki("wikipedia", "Wikipedia", "The free encyclopedia: millions of articles on people, places, history, "
          "science and culture.", flavours=("nopic", "mini", "maxi"), always=True,
          reason="The best single source for everyday questions."),
    _wiki("wiktionary", "Wiktionary", "A dictionary of many languages: definitions, word origins, pronunciation "
          "and translations.", always=True, reason="Definitions and translations without the internet."),
    _wiki("wikibooks", "Wikibooks", "Free textbooks and manuals written by volunteers, from cooking to programming."),
    _wiki("wikiversity", "Wikiversity", "Tutorials and course materials for school, university and self-study."),
    _wiki("wikiquote", "Wikiquote", "Quotations from notable people and works, with their sources."),
    _wiki("wikisource", "Wikisource", "A library of public-domain texts: historical documents, speeches, laws, "
          "poems and books."),
    _wiki("wikivoyage", "Wikivoyage", "A travel guide to countries, cities and sights: what to see, where to eat "
          "and how to get around."),

    Offer("archlinux", "ArchWiki", "The Arch Linux documentation: detailed, current guides to installing, "
          "configuring and fixing a Linux system.", "linux", "other", "archlinux_en_all_maxi", distros=("arch",),
          reason="This computer runs {os}, which the ArchWiki covers.", skip_titles=_TRANSLATED),
    Offer("gentoo", "Gentoo Wiki", "The Gentoo Linux documentation: guides, handbooks and configuration.",
          "linux", "other", "gentoo_en_all_maxi", distros=("gentoo",), reason="This computer runs {os}."),
    Offer("alpinelinux", "Alpine Linux Wiki", "The documentation of Alpine Linux, a small, security-minded "
          "distribution.", "linux", "other", "alpinelinux_en_all_maxi", distros=("alpine",),
          reason="This computer runs {os}."),
    _stack("askubuntu", "askubuntu.com", "Ask Ubuntu", "Questions and answers for Ubuntu and the systems built "
           "on it.", "linux", distros=("ubuntu", "debian"), reason="This computer runs {os}."),
    _stack("unix", "unix.stackexchange.com", "Unix & Linux", "Questions and answers about Linux and other "
           "Unix-like systems: the shell, files, services and hardware.", "linux", always=True,
           reason="Answers about the Linux system this computer runs."),
    _stack("superuser", "superuser.com", "Super User", "Questions and answers for computer enthusiasts: "
           "hardware, software and networks.", "linux"),
    _stack("serverfault", "serverfault.com", "Server Fault", "Questions and answers for system and network "
           "administrators.", "linux"),
    Offer("devdocs-man", "Linux manual pages", "The manual pages of Linux commands, system calls and "
          "configuration files.", "linux", "devdocs", "devdocs_en_man", programs=("man",),
          reason="This computer is set up for programming, and these explain its commands."),

    _stack("stackoverflow", "stackoverflow.com", "Stack Overflow", "Questions and answers on programming in "
           "every language. Very large.", "programming"),
    _stack("softwareengineering", "softwareengineering.stackexchange.com", "Software Engineering", "Questions "
           "and answers on software design, architecture and development practice.", "programming"),
    _docs("python", "Python documentation", "The Python language and its standard library.", "Python", "python3",
          "python"),
    _docs("bash", "Bash documentation", "The Bash shell's reference manual.", "Bash", "bash"),
    _docs("git", "Git documentation", "The Git reference: every command and its options.", "Git", "git"),
    _docs("c", "C documentation", "The C language and its standard library.", "A C compiler", "gcc", "clang", "cc"),
    _docs("cpp", "C++ documentation", "The C++ language and its standard library.", "A C++ compiler", "g++",
          "clang++", "c++"),
    _docs("cmake", "CMake documentation", "The CMake build system's commands, variables and modules.", "CMake",
          "cmake"),
    _docs("rust", "Rust documentation", "The Rust language and its standard library.", "Rust", "rustc", "cargo"),
    _docs("go", "Go documentation", "The Go language and its standard packages.", "Go", "go"),
    _docs("qt", "Qt documentation", "The Qt framework's classes and QML types.", "Qt", "qmake6",
          "qmake", "qtcreator"),
    _docs("openjdk", "Java documentation", "The Java platform's classes, from OpenJDK.", "A Java compiler", "javac"),
    _docs("kotlin", "Kotlin documentation", "The Kotlin language and its standard library.", "Kotlin", "kotlinc",
          "kotlin"),
    _docs("javascript", "JavaScript documentation", "The JavaScript language reference.", "Node.js", "node", "deno",
          "bun"),
    _docs("typescript", "TypeScript documentation", "The TypeScript language handbook and reference.", "TypeScript",
          "tsc"),
    _docs("node", "Node.js documentation", "The Node.js runtime's built-in modules.", "Node.js", "node"),
    _docs("html", "HTML reference", "Every HTML element and attribute.", "Node.js", "node", "npm"),
    _docs("css", "CSS reference", "Every CSS property, selector and function.", "Node.js", "node", "npm"),
    _docs("php", "PHP documentation", "The PHP language and its built-in functions.", "PHP", "php"),
    _docs("ruby", "Ruby documentation", "The Ruby language and its core classes.", "Ruby", "ruby"),
    _docs("docker", "Docker documentation", "Docker's commands, files and engine reference.", "Docker or Podman",
          "docker", "podman"),
    _docs("postgresql", "PostgreSQL documentation", "The PostgreSQL database manual.", "PostgreSQL", "psql"),
    _docs("sqlite", "SQLite documentation", "The SQLite database's SQL and programming interface.", "SQLite",
          "sqlite3"),

    _stack("math", "math.stackexchange.com", "Mathematics", "Questions and answers on mathematics at every "
           "level.", "science"),
    _stack("physics", "physics.stackexchange.com", "Physics", "Questions and answers for students and "
           "researchers of physics.", "science"),
    _stack("stats", "stats.stackexchange.com", "Cross Validated", "Questions and answers on statistics, machine "
           "learning and data analysis.", "science"),
    _stack("electronics", "electronics.stackexchange.com", "Electronics", "Questions and answers on electronics "
           "and electrical engineering.", "science"),

    *(_textbooks(code, subject) for code, subject in (
        ("math", "Mathematics"), ("stats", "Statistics"), ("phys", "Physics"), ("chem", "Chemistry"),
        ("bio", "Biology"), ("eng", "Engineering"), ("geo", "Geosciences"), ("med", "Medicine"),
        ("human", "Humanities"), ("socialsci", "Social Sciences"), ("biz", "Business"),
        ("k12", "K-12 Education"), ("workforce", "Workforce"))),

    Offer("ifixit", "iFixit", "Repair guides for phones, computers, appliances and vehicles, step by step "
          "with pictures.", "practical", "ifixit", "ifixit_{lang}_all"),
    _stack("diy", "diy.stackexchange.com", "Home Improvement", "Questions and answers for home repairs and "
           "building work.", "practical"),
    _stack("mechanics", "mechanics.stackexchange.com", "Motor Vehicle Mechanics", "Questions and answers for "
           "owners and mechanics of cars, trucks and motorcycles.", "practical"),
    _stack("cooking", "cooking.stackexchange.com", "Seasoned Advice (cooking)", "Questions and answers on "
           "cooking and kitchen technique.", "practical"),
    _stack("gardening", "gardening.stackexchange.com", "Gardening & Landscaping", "Questions and answers for "
           "gardeners.", "practical"),
    _stack("travel", "travel.stackexchange.com", "Travel", "Questions and answers on visas, transport and "
           "getting around.", "practical"),
    Offer("appropedia", "Appropedia", "Shared know-how for sustainable living: energy, water, food and building.",
          "practical", "other", "appropedia_en_all_maxi"),

    Offer("medlineplus", "MedlinePlus", "Health information in plain language from the US National Library of "
          "Medicine: conditions, medicines and tests.", "health", "zimit", "medlineplus.gov_en_all"),
    Offer("mdwiki", "MDWiki medical encyclopedia", "Healthcare articles curated by Wiki Project Med.", "health",
          "other", "mdwiki_en_all_maxi"),
    Offer("nhs-medicines", "NHS medicines A to Z", "How medicines work and how and when to take them, from the "
          "UK's National Health Service.", "health", "zimit", "nhs.uk_en_medicines"),
    Offer("ready", "Ready.gov", "The US government's guide to planning for disasters: weather, fire, making "
          "plans and building kits.", "health", "zimit", "ready.gov_en_all"),
    Offer("post-disaster", "Post-disaster library", "A collection of guides for the days after a disaster.",
          "health", "other", "zimgit-post-disaster_en"),
    Offer("field-medicine", "Field medicine library", "A collection of books on field and emergency medicine.",
          "health", "other", "zimgit-medicine_en"),
    Offer("water", "Water treatment library", "Resources on collecting and purifying water.", "health", "other",
          "zimgit-water_en"),

    Offer("gutenberg", "Project Gutenberg", "Tens of thousands of public-domain books: novels, plays, poetry "
          "and non-fiction. Very large.", "books", "gutenberg", "gutenberg_{lang}_all"),

    Offer("ted", "TED talks", "Every TED talk as video, with subtitles in many languages. They play inside "
          "Happy Bot. Very large.", "media", "ted", "ted_mul_all"),
    Offer("khanacademy", "Khan Academy", "Video lessons and exercises in maths, science and history for school "
          "and adult learners, as Kiwix packed them in 2023. Type its name in Search the web to open its front "
          "page. Very large.", "media", "other", "khanacademy_en_all"),
    Offer("crashcourse", "CrashCourse", "Educational video courses on science, history, literature and more. "
          "Type its name in Search the web to open its front page.", "media", "other", "crashcourse_en_all"),
    Offer("survivorlibrary", "Survivor Library", "Scanned books on living without modern technology: farming, "
          "building, medicine and trades. The books open inside Happy Bot. Very large.", "media", "zimit",
          "survivorlibrary.com_en_all"),
)


def _pattern(offer: Offer) -> re.Pattern[str]:
    escaped = re.escape(offer.book).replace(re.escape("{lang}"), f"(?P<lang>{_LANG})")
    return re.compile(escaped.replace(re.escape("{flavour}"), "(?P<flavour>maxi|nopic|mini)"))


_PATTERNS = tuple((offer, _pattern(offer)) for offer in OFFERS)
_BY_ID = {offer.id: offer for offer in OFFERS}


def offer(ident: str) -> Offer | None:
    return _BY_ID.get(ident)


def match(book: str) -> tuple[Offer, str, str] | None:
    """``(offer, language, flavour)`` for a book's name, or None when Happy Bot does not list it."""
    for candidate, pattern in _PATTERNS:
        found = pattern.fullmatch(book)
        if found:
            groups = found.groupdict()
            return candidate, groups.get("lang") or ("" if candidate.by_language else "en"), groups.get("flavour") or ""
    return None


def directory_for(book: str) -> str:
    """Kiwix's folder for ``book``, or "" when it is not one Happy Bot lists (it cannot be updated then)."""
    found = match(book)
    return found[0].directory if found else ""


def describe(book: str) -> dict[str, str]:
    """``{"title", "edition", "language", "offer"}`` to show for a book on disk; an unlisted book shows its name."""
    found = match(book)
    if not found:
        return {"title": book.replace("_", " "), "edition": "", "language": "", "offer": ""}
    listed, language, flavour = found
    return {"title": listed.title, "edition": FLAVOURS[flavour][0] if flavour else "", "language": language,
            "offer": listed.id}


def editions(listed: Offer, language: str, published: dict[str, Any]) -> tuple[str, list[tuple[str, str]]]:
    """``(language, [(flavour, book)])`` Kiwix publishes for ``listed``, preferred edition first: in
    ``language`` when it exists there, else in English. ``published`` is ``kiwix_catalog.books`` of its folder."""
    for lang in dict.fromkeys((language, "en")) if listed.by_language else ("en",):
        books = [(flavour, listed.book.format(lang=lang, flavour=flavour)) for flavour in listed.flavours or ("",)]
        found = [(flavour, book) for flavour, book in books if book in published]
        if found:
            return lang, found
    return language, []


def languages(published: Iterable[str]) -> list[str]:
    """The languages Wikipedia is published in, from the names in Kiwix's ``wikipedia`` folder."""
    pattern = _pattern(_BY_ID["wikipedia"])
    return sorted({found.group("lang") for book in published if (found := pattern.fullmatch(book))})


def system(os_release: Path = Path("/etc/os-release"), which: Callable[[str], str | None] = shutil.which) -> System:
    """This computer, as far as recommendations need it (see the module docstring)."""
    release: dict[str, str] = {}
    try:
        for line in os_release.read_text(encoding="utf-8", errors="replace").splitlines():
            key, separator, value = line.partition("=")
            if separator:
                release[key.strip()] = value.strip().strip('"\'')
    except OSError:
        pass
    family = frozenset(name.lower() for name in [release.get("ID", ""), *release.get("ID_LIKE", "").split()] if name)
    wanted = {program for listed in OFFERS for program in listed.programs} | set(DEVELOPER_TOOLS)
    return System(release.get("NAME") or release.get("PRETTY_NAME") or "Linux", family,
                  frozenset(program for program in wanted if which(program)))


def recommendation(listed: Offer, computer: System) -> str:
    """Why ``listed`` suits ``computer``, or "" when nothing about the computer suggests it."""
    if listed.always:
        return listed.reason
    if computer.family.intersection(listed.distros):
        return listed.reason.format(os=computer.name)
    if computer.developer and computer.programs.intersection(listed.programs):
        return listed.reason
    return ""
