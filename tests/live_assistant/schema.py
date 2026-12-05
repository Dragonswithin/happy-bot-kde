"""A task describes an observable user outcome; variants exercise that same outcome."""

from dataclasses import dataclass

VARIANTS = ("clear", "typo", "conversation")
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
        if variant == "clear":
            return (self.prompt,)
        if variant == "typo":
            return (self.typo,)
        if variant == "conversation":
            return self.conversation
        raise ValueError(f"Unknown scenario variant {variant!r}")
