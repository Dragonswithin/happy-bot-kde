"""A task describes an observable user outcome; variants exercise that same outcome.

A variant is one of the three wordings in ``VARIANTS``, or a repeat (``repeat(n)``: "run1", "run2", ...):
the clear wording asked again. Repeats are scheduled by the runs that measure how often a request works
(``runner`` actions "measure" and "gate"), because one run of a sampled reply measures luck.
"""

from dataclasses import dataclass
import re

VARIANTS = ("clear", "typo", "conversation")
_REPEAT = re.compile(r"run[1-9][0-9]*")


def repeat(number: int) -> str:
    """The variant name of the numbered run of the clear wording."""
    return f"run{number}"


def is_repeat(variant: str) -> bool:
    return bool(_REPEAT.fullmatch(variant))

STATUSES = ("passed", "failed", "blocked", "unsupported")


@dataclass(frozen=True)
class Case:
    id: str
    area: str
    prompt: str
    typo: str
    conversation: tuple[str, ...]
    tools: tuple[str, ...]
    oracle: str
    profile: str = "desktop"
    requires: tuple[str, ...] = ()
    quick: bool = False
    workspace: str = ""  # Folder already selected when this conversation opens.

    def turns(self, variant: str) -> tuple[str, ...]:
        if variant == "clear" or is_repeat(variant):
            return (self.prompt,)
        if variant == "typo":
            return (self.typo,)
        if variant == "conversation":
            return self.conversation
        raise ValueError(f"Unknown scenario variant {variant!r}")
