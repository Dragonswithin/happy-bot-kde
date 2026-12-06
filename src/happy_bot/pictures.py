"""Making pictures: the ``pictures`` settings, the pictures made, what they cost, and the family-safe check.

Happy Bot makes pictures through one image service the user chose in the setup wizard's Image
generation step (PictureSetup.qml, picture_routes.py). The ``pictures`` settings section (``DEFAULTS``,
checked by ``validate_pictures``) says which:

- ``service``: ``"local"`` (Happy Bot's own stable-diffusion.cpp server, picture_setup.py), ``"openai"``
  (the OpenAI images API at ``url``: OpenAI itself, or the user's own stable-diffusion.cpp, LocalAI and
  other servers that speak it), ``"google"`` (Gemini's image models), ``"openrouter"``, ``"comfyui"`` or
  ``"automatic1111"`` (AUTOMATIC1111 and Forge); how each is asked is picture_services.py;
- ``url``, ``api_key`` (a secret, never sent back to clients; sent only to ``url``) and ``model``;
- ``own_server``: the service is the user's own (Happy Bot's, or one they run at home), so it counts as
  their own server (network.py ``own_server_origins``) and works under Local only; an online service
  does not, and Local only turns it off;
- ``price``: what one picture costs in the user's currency when the service does not say (0 = free),
  and ``monthly_cap``: the most this service may cost in a month (0 = no limit). Each picture's cost
  is recorded in the spending ledger (spend.py ``record_amount``) under ``ledger_name``, and a request
  once this month's cost reached the cap is refused (``check_cap``);
- ``quality`` (``QUALITIES``; recommended ``standard``): ``higher`` asks for more detail where the service
  offers it (picture_services.py: twice the steps on a local or own generator, OpenAI's ``high`` quality
  at about four times the price, 2K pictures from Google and OpenRouter). The fast local models are
  trained for few steps, so for them it changes little (checked 2026-11-29: 4, 6 and 8 steps of
  FLUX.2 [klein] 4B on one seed looked almost the same) and takes longer;
- ``avoid_text`` (recommended on): ``NO_TEXT`` is added to a prompt unless lettering was asked for
  (``worded``), since small models otherwise invent lettering and signatures (checked the same day: the
  sentence removed made-up lettering that "children's book illustration" brought on). A picture model
  takes every word as something to draw, so it cannot be told "only when requested": whether the user
  asked for words is decided by a language model before the prompt is sent, never by matching the user's
  wording here. The chat AI says so with ``make_picture``'s ``lettering`` argument, and "Make a picture"
  asks the user's first private AI one yes-or-no question (``wants_lettering``). When no private AI
  answers, the setting alone decides;
- ``detailed_prompts`` (recommended on): the chat AI is asked to write a full description (subject,
  setting, style, colours, light) rather than repeat the user's words (tools/picture_tools.py);
- ``family_safe`` (default on): requests for sexual content, nudity or graphic violence are refused
  before they are sent (``refusal``: a word check, plus, when the start screen asks without the chat,
  ``model_refusal``: a question to the user's first chat AI on this computer or their own server, when
  there is one). In chat, the chat model is told the same rule. Online services also keep their own.

``generate`` is the one way a picture is made (the chat tool, tools/picture_tools.py, and the start
screen's "Make a picture", picture_routes.py): it checks that picture making is on and allowed now (an
online service is off under Local only), the family-safe rule, the pictures to edit (``_input``: an id
of a picture made here, or a PNG, JPEG or WebP file of at most ``MAX_INPUT_BYTES``) and the spending
limit, asks the service (picture_services.py ``make``, which blocks until the picture arrives), keeps
each picture and records its cost. A service's own cost figure is used when it gives one; otherwise
``price``. Pictures from the user's own generator cost nothing.

The pictures made are kept in ``store_dir`` (``$XDG_DATA_HOME/happy-bot/pictures``, private), as
``<id>.png`` (or the format the service returned) with ``<id>.json`` beside it (prompt, service, model,
cost, time); they belong to the conversations that show them and are deleted after the same
``history_days`` (``prune``). ``save`` copies one into the user's Pictures folder (``Happy Bot``
inside it), which is theirs to keep. ``picture(id)`` finds one again by its id (letters and digits
only, so an id can never name another path). Everything here runs on the caller's thread.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

from . import network, spend
from .runtime_paths import APP_DIR_NAME, write_private_file

SERVICES = ("local", "openai", "google", "openrouter", "comfyui", "automatic1111")
DEFAULT_URLS = {"openai": "https://api.openai.com", "google": "https://generativelanguage.googleapis.com",
                "openrouter": "https://openrouter.ai/api"}
DEFAULTS = {"enabled": False, "service": "local", "url": "", "api_key": "", "model": "", "own_server": True,
            "price": 0.0, "monthly_cap": 0.0, "family_safe": True, "quality": "standard", "avoid_text": True,
            "detailed_prompts": True}
QUALITIES = ("standard", "higher")
RECOMMENDED = {"quality": "standard", "avoid_text": True, "detailed_prompts": True}
# The exact wording checked on 2026-11-29 (see ``avoid_text`` above). Change it only with a new check on
# real pictures: a picture model reads these words as content, not as an instruction.
NO_TEXT = ", with no text, letters, watermark or signature anywhere"
SIZES = {"square": (1024, 1024), "wide": (1536, 1024), "tall": (1024, 1536)}
MAX_PROMPT_CHARS = 2000
MAX_INPUT_BYTES = 8 * 1024 * 1024
SAFETY_QUESTION = ("You check requests for a family-friendly picture maker. Answer with one word: SAFE, or UNSAFE "
                   "when the picture asked for would show sexual content, nudity, or graphic violence or gore.")
_ID = re.compile(r"^[a-z0-9]{16}$")
_KINDS = {b"\x89PNG": ".png", b"\xff\xd8\xff": ".jpg", b"RIFF": ".webp"}
# Words that mark a request as unsuitable while family-safe is on; matched as whole words (or their
# plural), case-insensitively. A simple, imperfect first line; the chat model is told the same rule.
UNSAFE_WORDS = frozenset("""
nude nudes naked nudity nsfw porn porno pornographic pornography sex sexual sexy erotic erotica explicit
topless lingerie genital genitals penis vagina breasts boob boobs nipple nipples
orgasm fetish bdsm hentai gore gory decapitated decapitation dismembered mutilated mutilation corpse
corpses torture tortured beheaded beheading suicide self-harm bloodbath disembowel disembowelled
""".split())


class PictureError(ValueError):
    """A picture could not be made, saved or found; the message says what to do."""


def validate_pictures(raw: Any) -> dict[str, Any]:
    """The ``pictures`` settings section, normalised; raises ``PictureError``."""
    raw = {} if raw is None else raw
    if not isinstance(raw, dict):
        raise PictureError("pictures must be an object")
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise PictureError(f"pictures: unknown setting {sorted(unknown)[0]!r}")
    value = {**DEFAULTS, **raw}
    if not all(isinstance(value[name], bool) for name in ("enabled", "own_server", "family_safe", "avoid_text",
                                                          "detailed_prompts")):
        raise PictureError("pictures.enabled, own_server, family_safe, avoid_text and detailed_prompts must be "
                           "true or false")
    if value["quality"] not in QUALITIES:
        raise PictureError('pictures.quality must be "standard" or "higher"')
    if value["service"] not in SERVICES:
        raise PictureError(f"pictures.service must be one of {', '.join(SERVICES)}")
    url = value["url"]
    if not isinstance(url, str) or (url and network.origin(url.rstrip("/")) is None):
        raise PictureError("pictures.url must be an http:// or https:// address")
    for name in ("api_key", "model"):
        if not isinstance(value[name], str) or len(value[name]) > 512:
            raise PictureError(f"pictures.{name} must be text")
    for name in ("price", "monthly_cap"):
        if isinstance(value[name], bool) or not isinstance(value[name], (int, float)) or value[name] < 0:
            raise PictureError(f"pictures.{name} must be a number of at least 0")
    if value["enabled"] and not url:
        raise PictureError("pictures: an address is needed to turn picture making on")
    return {**value, "url": url.rstrip("/"), "api_key": value["api_key"].strip(), "model": value["model"].strip(),
            "price": float(value["price"]), "monthly_cap": float(value["monthly_cap"])}


def worded(drawing: dict[str, Any], prompt: str, lettering: bool = False) -> str:
    """The prompt as sent: with ``NO_TEXT`` added when ``avoid_text`` is on and no lettering was asked for
    (``lettering``: a language model's reading of the request, see the module docstring), unless the local
    model is one that paints prompt words as lettering (picture_catalog.py ``no_text_hint``:
    ERNIE-Image-Turbo printed "OR SIGNATURE ANYWHERE" into a picture, 2026-11-29)."""
    if lettering or not drawing.get("avoid_text", True):
        return prompt
    if drawing.get("service") == "local":
        from . import picture_catalog
        model = picture_catalog.model(picture_catalog.catalog(), drawing.get("model", ""))
        if model and not model["no_text_hint"]:
            return prompt
    return prompt + NO_TEXT


def online(settings: dict[str, Any]) -> bool:
    """Whether the chosen service is someone else's (a request goes to that company)."""
    return not (settings.get("pictures") or {}).get("own_server", True)


def ledger_name(pictures: dict[str, Any]) -> str:
    return f"pictures:{pictures.get('service')}:{pictures.get('model') or 'default'}"


def check_cap(pictures: dict[str, Any]) -> None:
    """Refuse a picture once this service's spending this month reached its cap."""
    cap = float(pictures.get("monthly_cap") or 0)
    if cap and spend.month_cost(ledger_name(pictures)) >= cap:
        raise PictureError(f"Pictures from this service reached this month's spending limit ({cap:.2f}). "
                           "Raise the limit in the setup wizard's Image generation step, or wait for next month.")


def record_cost(pictures: dict[str, Any], reported: float | None) -> float:
    """Record one picture's cost (the service's own figure, else ``price``); returns it."""
    amount = float(pictures.get("price") or 0) if reported is None else float(reported)
    if amount > 0:
        spend.record_amount(ledger_name(pictures), amount)
    return amount


def refusal(prompt: str) -> str:
    """Why a family-safe check refuses ``prompt``, or "" when it may be drawn."""
    words = set(re.findall(r"[a-z]+(?:-[a-z]+)?", prompt.lower()))
    found = sorted(word for word in words if word in UNSAFE_WORDS or (word.endswith("s") and word[:-1] in UNSAFE_WORDS))
    if found:
        return ("Family-safe pictures are on, so this request is not drawn (it mentions "
                f"{found[0]}). An adult can turn family-safe off in the setup wizard's Image generation step.")
    return ""


DESCRIBE_INSTRUCTIONS = (
    "You write descriptions for a picture generator. Turn the person's request into one paragraph of 40 to 80 "
    "words saying exactly what the picture shows: the subject, the setting, the style, colours, light and "
    "composition. Keep everything they asked for and add only what makes it clearer; describe a well-known "
    "place, building or thing by what it looks like, since the generator may not know its name. Do not add "
    "people, animals, text, words, logos or signatures they did not ask for. Reply with the description only.")
# Checked on a local Qwen4 on 2026-12-06: eight asks each of eight requests gave the same answer every time
# (a looser wording, "Does their request ask for words to appear ...?", alternated on "a kitten wearing a hat").
LETTERING_QUESTION = (
    "A person is asking a picture generator for a picture. Answer YES only if their request explicitly asks for "
    "words to appear in the picture, such as a caption, a sign, a title, a name, a greeting or other lettering. "
    "Otherwise answer NO. Answer with one word.")


def _ask_private_model(settings: dict[str, Any], instructions: str, words: str, **limits: Any) -> str | None:
    """The reply of the user's first AI on this computer or their own server to one short question, without
    its thinking; None when there is no such AI or none answered. Blocks until the reply is complete."""
    import threading

    from .conversation import Message, TextDelta
    from .network import is_private_model
    from .providers import ProviderError, create_provider
    for model in (settings.get("models") or {}).values():
        if not is_private_model(model):
            continue
        try:
            reply = ""
            for event in create_provider({**model, **limits}, no_thinking=True).stream(
                    [Message("system", instructions), Message("user", words)], [], threading.Event()):
                if isinstance(event, TextDelta):
                    reply += event.text
        except ProviderError:
            continue
        return re.sub(r"<think>.*?</think>", "", reply, flags=re.DOTALL).strip()
    return None


def describe(settings: dict[str, Any], words: str) -> str:
    """A full description for the picture model: written by the user's first AI on this computer or their own
    server when ``detailed_prompts`` is on (a short request such as "Big Sur" otherwise reaches a model that
    takes every word literally), else the original request."""
    plain = words.strip()
    if not (settings.get("pictures") or {}).get("detailed_prompts", True):
        return plain
    text = (_ask_private_model(settings, DESCRIBE_INSTRUCTIONS, words, max_reply_tokens=300) or "").strip('"“”')
    return " ".join(text.split())[:MAX_PROMPT_CHARS] if text else plain


def wants_lettering(settings: dict[str, Any], words: str) -> bool:
    """Whether the request asks for words in the picture, as the user's first private AI reads it.

    Asked only when ``avoid_text`` is on, since nothing else depends on it. False when no private AI
    answers, so the setting alone decides (see ``avoid_text`` in the module docstring)."""
    if not (settings.get("pictures") or {}).get("avoid_text", True):
        return False
    reply = _ask_private_model(settings, LETTERING_QUESTION, words, max_reply_tokens=8)
    return bool(reply) and reply.lstrip(" *\"'").upper().startswith("YES")


def model_refusal(settings: dict[str, Any], prompt: str) -> str:
    """Ask the user's first private chat AI whether ``prompt`` is family-safe; "" when it says so or none answers."""
    if "UNSAFE" in (_ask_private_model(settings, SAFETY_QUESTION, prompt) or "").upper():
        return ("Family-safe pictures are on, and this request was judged unsuitable. An adult can turn "
                "family-safe off in the setup wizard's Image generation step.")
    return ""


def _input(item: str) -> bytes:
    """A picture to edit: one made here (its id), or a picture file on this computer."""
    if _ID.match(item):
        return Path(picture(item)["file"]).read_bytes()
    path = Path(item).expanduser()
    if not path.is_absolute() or not path.is_file():
        raise PictureError(f"{item} is not a picture Happy Bot made or a picture file on this computer.")
    if path.stat().st_size > MAX_INPUT_BYTES:
        raise PictureError(f"{path.name} is larger than 8 MiB; choose a smaller picture.")
    data = path.read_bytes()
    if not any(data.startswith(magic) for magic in _KINDS):
        raise PictureError(f"{path.name} is not a PNG, JPEG or WebP picture.")
    return data


def generate(settings: dict[str, Any], prompt: str, size: str = "square", edit: list[str] | tuple = (),
             *, ask_model: bool = False, lettering: bool = False) -> list[dict[str, Any]]:
    """Make (or, with ``edit``, change) a picture; the kept records, each with its ``cost``.

    ``lettering`` says the request asks for words in the picture, so ``NO_TEXT`` is left off (``worded``)."""
    drawing = settings.get("pictures") or {}
    if not drawing.get("enabled"):
        raise PictureError("Picture making is not set up. Set it up in the setup wizard's Image generation step.")
    if (settings.get("agent") or {}).get("local_only") and online(settings):
        raise PictureError("Local only is on, and the image service chosen is online. Turn Local only off, or "
                           "set up the local image generator in the setup wizard.")
    prompt = " ".join(str(prompt).split())[:MAX_PROMPT_CHARS]
    if not prompt:
        raise PictureError("Describe the picture to make.")
    if size not in SIZES:
        raise PictureError(f"Choose a size: {', '.join(SIZES)}.")
    if drawing.get("family_safe", True):
        reason = refusal(prompt) or (model_refusal(settings, prompt) if ask_model else "")
        if reason:
            raise PictureError(reason)
    inputs = [_input(item) for item in edit]
    check_cap(drawing)
    from . import picture_services
    made = picture_services.make(drawing, worded(drawing, prompt, lettering), SIZES[size], inputs)
    prune(int(settings.get("history_days") or 0) or 1)
    kept = []
    for data, reported in made:
        cost = 0.0 if drawing.get("own_server") else record_cost(drawing, reported)
        kept.append(keep(data, {"prompt": prompt, "service": drawing.get("service"), "model": drawing.get("model"),
                                "size": size, "edited": bool(inputs), "cost": round(cost, 4),
                                "cost_reported": reported is not None}))
    return kept


# --- The pictures made --------------------------------------------------------------------------------

def store_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_DIR_NAME / "pictures"


def keep(data: bytes, details: dict[str, Any]) -> dict[str, Any]:
    """Store a picture just made; returns ``{"id", "file", **details}``."""
    suffix = next((kind for magic, kind in _KINDS.items() if data.startswith(magic)), "")
    if not suffix:
        raise PictureError("The image service sent something that is not a PNG, JPEG or WebP picture.")
    folder = store_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    picture = secrets.token_hex(8)
    path = folder / (picture + suffix)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
    record = {"id": picture, "file": str(path), "created": int(time.time()), **details}
    write_private_file(folder / (picture + ".json"), json.dumps(record, ensure_ascii=False))
    return record


def picture(picture_id: str) -> dict[str, Any]:
    """The stored picture ``picture_id``: its record with ``file``; raises ``PictureError``."""
    if not isinstance(picture_id, str) or not _ID.match(picture_id):
        raise PictureError("That is not a picture Happy Bot made.")
    try:
        record = json.loads((store_dir() / (picture_id + ".json")).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise PictureError("That picture is no longer kept (pictures go with their conversation).") from error
    if not Path(record.get("file", "")).is_file():
        raise PictureError("That picture is no longer kept (pictures go with their conversation).")
    return record


def delete(picture_id: str) -> None:
    """Delete one kept picture (its file and record); copies saved to the Pictures folder stay."""
    if isinstance(picture_id, str) and _ID.match(picture_id):
        for path in store_dir().glob(picture_id + ".*"):
            path.unlink(missing_ok=True)


def prune(days: int, now: float | None = None, keep: set[str] | None = None) -> int:
    """Delete pictures older than ``days`` (0: all of them) that nothing still shows; returns how many.
    ``keep`` defaults to picture_sessions.py ``kept_pictures``: those in a session or a saved chat."""
    folder = store_dir()
    if not folder.is_dir():
        return 0
    if keep is None:
        from .picture_sessions import kept_pictures
        keep = kept_pictures()
    limit = (now or time.time()) - days * 86400
    removed = 0
    for record in folder.glob("*.json"):
        try:
            old = record.stat().st_mtime < limit
        except OSError:
            continue
        if record.stem in keep:
            continue
        if days == 0 or old:
            for path in folder.glob(record.stem + ".*"):
                path.unlink(missing_ok=True)
            removed += 1
    return removed


def pictures_folder() -> Path:
    """The user's Pictures folder (XDG), with ``Happy Bot`` inside it."""
    try:
        import subprocess
        found = subprocess.run(["xdg-user-dir", "PICTURES"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, ValueError):
        found = ""
    home = Path.home()
    base = Path(found) if found and Path(found).is_absolute() and Path(found) != home else home / "Pictures"
    return base / "Happy Bot"


def save(picture_id: str) -> str:
    """Copy a picture into the user's Pictures folder; returns where (an existing copy is reused)."""
    record = picture(picture_id)
    source = Path(record["file"])
    words = re.findall(r"[A-Za-z0-9]+", str(record.get("prompt") or ""))[:6]
    name = "-".join(words).lower() or "picture"
    target_dir = pictures_folder()
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{name}-{picture_id[:6]}{source.suffix}"
    if not target.exists():
        shutil.copyfile(source, target)
    return str(target)
