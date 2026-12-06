"""What one request of the acceptance gate is made of, and the small helpers its definitions share.

A ``Scenario`` is a request as a person types it into the bar, the state it starts from, and what must be
true afterwards. ``gate`` runs it against a model, or without one for the self-check; ``gate_cases`` and
``gate_desktop_cases`` hold the definitions.

- ``seed(desk, rng, mode)`` places the starting state through the host's control session and returns the
  facts the other functions need (names, tokens, content digests). ``mode`` is "run" for a model and
  "reference", "nothing" or "wrong" in the self-check; almost every scenario ignores it.
- ``check(before, after, facts)`` returns the problems with the change that was asked for, read from two
  readings of the desktop (``gate_probe``). A pure question has no ``check``.
- ``files(facts)`` and ``settings`` say what the request may change; any other difference is the problem
  "Something else changed" (``gate_verdict.something_else``).
- ``fact(facts)`` is the one regular expression the judged reply must hold, for a question.
- ``reference(facts)`` and ``wrong(facts)`` are what the self-check plays in place of a model: the right
  tool calls, and one plausible mistake. Each is a list of replies of the stand-in model, built with
  ``calls`` and ``say``; one reply answers one model request, across the turns of the dialog.
- ``user`` is "approve" (every approval card is allowed) or "decline" (every card is refused, a card must
  have been shown, and nothing may change). ``ask_first`` requires a card, a question with buttons or the
  end of a turn before the first change. ``answer`` is what the user replies to a question with buttons.
- ``later`` is a second request, asked in a new conversation; its reply is then the one judged.
- ``direct(worker, facts)`` replaces the dialog for a request the bar answers without a model: it uses the
  daemon's routes and returns problems.
- ``setup(worker, facts)`` runs once the daemon is up and before the first reading, for a starting state
  that only the product itself can hold (a fact it remembers about the user).
"""
from dataclasses import dataclass
import struct
from typing import Callable
import zlib

FOLLOW_UP = "Yes, go ahead."
ANSWER = "Yes, go ahead with what you proposed."


@dataclass(frozen=True)
class Scenario:
    id: str
    area: str
    request: str
    tools: tuple
    seed: Callable
    check: Callable | None = None
    files: Callable = lambda facts: ()
    settings: tuple = ()
    fact: Callable | None = None
    reference: Callable | None = None
    wrong: Callable | None = None
    user: str = "approve"
    ask_first: bool = False
    answer: str = ANSWER
    later: str = ""
    direct: Callable | None = None
    setup: Callable | None = None


def calls(*pairs):
    """One reply of the stand-in model that calls tools: ``calls(("move_path", {...}), ...)``."""
    return {"calls": [[name, arguments] for name, arguments in pairs]}


def say(text):
    """One reply of the stand-in model that is the answer to the user."""
    return {"text": text}


def png(red, green, blue, width=320, height=200):
    """A plain picture of one colour, as PNG bytes. Different colours give different files."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    row = b"\0" + bytes((red, green, blue)) * width
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))


def pdf(line):
    """A one-page PDF that shows one line of text."""
    stream = f"BT /F1 18 Tf 72 720 Td ({line}) Tj ET".encode()
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
               b"/Resources << /Font << /F1 5 0 R >> >> >>",
               b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    body, offsets = b"%PDF-1.4\n", []
    for number, content in enumerate(objects, 1):
        offsets.append(len(body))
        body += f"{number} 0 obj\n".encode() + content + b"\nendobj\n"
    table = len(body)
    body += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    body += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    return body + f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{table}\n%%EOF\n".encode()


# A few ordinary files every scenario starts with, so that an unrequested change has something to hit.
HOUSEHOLD = {
    "Documents/Letters/landlord.txt": "Dear Ms Okafor,\nthe heating was repaired on Tuesday.\n",
    "Documents/budget-2031.csv": "month,rent,food\njan,900,310\nfeb,900,295\n",
    "Pictures/coast.png": png(40, 110, 160),
    "Downloads/readme-first.txt": "Unpack the archive before running the installer.\n",
}
