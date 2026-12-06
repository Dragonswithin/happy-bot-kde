"""The daemon's picture endpoints (pictures.py, picture_services.py, picture_setup.py), merged into its ``ROUTES``.

Setting up, from the setup wizard's Image generation step (PictureSetup.qml):

- ``GET /pictures``: the ``pictures`` settings without the key (``has_key`` instead), what this computer can
  run (``local``: picture_setup.py ``readiness``, with the models offered), the local setup's progress
  (``setup``), the online services' default addresses and models (``services``) and what this service
  cost this month (``spent``).
- ``POST /pictures/check`` (``{"service", "url", "api_key", "model", "own_server"}``; a null key means the
  saved one for the same address): test a service without making a picture.
- ``POST /pictures/test`` (the same fields): make one test picture with them (an online one costs what a
  picture costs) and return it, before anything is saved.
- ``POST /pictures``: change the settings: the body's fields are laid over the saved ones. The start screen
  shows "Make a picture" while picture making is on (``show_start_button``, also after a local setup). Turning a
  service on, or changing its address or key, checks it first. ``{"enabled": false}`` turns picture
  making off; ``{"family_safe": false}``, ``quality``, ``avoid_text``, ``detailed_prompts``, ``monthly_cap`` and
  ``price`` alone change only themselves. ``recommended`` (in ``GET /pictures``) holds the recommended values.
- ``POST /pictures/local`` (``{"model", "test"}``): set up Happy Bot's own generator, or switch its model,
  in the background (``"test": false`` skips the test picture); ``GET /pictures/local`` follows it. ``POST /pictures/local/remove`` (``{"delete_downloads"}``) removes it
  and turns picture making off when it pointed there.

Using the pictures (PicturesCard.qml, MakePicture.qml):

- ``POST /pictures/make`` (``{"prompt", "size", "edit"}``): the start screen's "Make a picture", without the
  chat: started in the background (one at a time, ``MakeJob``), since a picture may take a minute; ``GET
  /pictures/make`` follows it and finally holds the pictures or the problem. The family-safe check also asks
  a private chat AI here (pictures.py ``model_refusal``).
- ``POST /pictures/make`` also takes ``session`` (the picture session to add to, picture_sessions.py; a new one
  when "") and ``as_written`` (draw the words as they are: the user edited the description shown). ``GET
  /pictures/session?id=`` is one session with its pictures, for opening it from Conversations; ``POST
  /pictures/delete`` (``{"id", "session"}``) deletes a picture and takes it out of its session.
- ``POST /pictures/save``, ``/pictures/copy`` and ``/pictures/wallpaper`` (``{"id"}``): a picture into the
  Pictures folder (``{"path"}``), onto the clipboard (``wl-copy``), or saved and made the wallpaper (through
  tools/appearance.py ``set_wallpaper``, so the change can be undone).

Errors are ``{"ok": false, "error", "code": "invalid"}``.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
from contextvars import copy_context
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from . import network, picture_catalog, picture_services, picture_setup, pictures, spend
from .feature_runtime import SetupError
from .settings import SettingsError

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]
SERVICE_FIELDS = ("service", "url", "api_key", "model", "own_server")


def _invalid(message: str) -> Reply:
    return 400, {"ok": False, "error": message, "code": "invalid"}


class MakeJob:
    """The start screen's picture, made in the background: ``{"state": "idle"|"working"|"done"|"failed",
    "step", "pictures", "error", "prompt", "description", "session"}``. A new picture's words are first written
    out as a full description (pictures.py ``describe``; ``step`` "describing", then "drawing"), unless
    ``as_written`` (the user edited the description shown); a change to a picture is sent as typed. Whether
    the words ask for lettering is asked of the user's private AI each time (``wants_lettering``). The
    result is added to the picture session ``session`` (a new one when "", picture_sessions.py)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.state: dict[str, Any] = {"state": "idle", "pictures": [], "error": ""}

    def status(self) -> dict[str, Any]:
        with self.lock:
            return dict(self.state)

    def start(self, server: "AssistantServer", prompt: str, size: str, edit: list[str], session: str = "",
              as_written: bool = False) -> dict[str, Any]:
        from . import picture_sessions
        if not prompt.strip():
            raise pictures.PictureError("Describe the picture to make.")
        with self.lock:
            if self.state["state"] == "working":
                raise pictures.PictureError("A picture is already being made. Wait for it to finish.")
            self.state = {"state": "working", "step": "drawing" if edit or as_written else "describing",
                          "pictures": [], "error": "", "prompt": prompt, "description": "", "session": session}
        settings = server.settings

        def run() -> None:
            base = {"prompt": prompt, "session": session, "description": ""}
            try:
                description = prompt.strip() if edit or as_written else pictures.describe(settings, prompt)
                # The person's own words say whether they want lettering, whoever wrote the description.
                lettering = pictures.wants_lettering(settings, prompt)
                with self.lock:
                    self.state.update(step="drawing", description=description)
                made = pictures.generate(settings, description, size, edit, ask_model=True, lettering=lettering)
                kept = picture_sessions.add(session, prompt, made)
                result = {**base, "state": "done", "pictures": made, "error": "", "description": description,
                          "session": kept["id"]}
            except pictures.PictureError as error:
                result = {**base, "state": "failed", "pictures": [], "error": str(error)}
            except Exception as error:  # noqa: BLE001  never leave the job "working"
                result = {**base, "state": "failed", "pictures": [], "error": f"The picture could not be made: {error}"}
            with self.lock:
                self.state = result

        threading.Thread(target=copy_context().run, args=(run,), daemon=True, name="picture-make").start()
        return self.status()


def show_start_button(server: "AssistantServer") -> None:
    """Show "Make a picture" on the start screen while picture making is on, and not while it is off."""
    def change(settings: dict[str, Any]) -> None:
        buttons = list(settings["ui"].get("start_screen") or [])
        on = bool((settings.get("pictures") or {}).get("enabled"))
        if on and "pictures" not in buttons:
            settings["ui"]["start_screen"] = buttons + ["pictures"]
        elif not on and "pictures" in buttons:
            settings["ui"]["start_screen"] = [button for button in buttons if button != "pictures"]
    server.mutate_settings(change)


def _view(server: "AssistantServer") -> dict[str, Any]:
    saved = server.settings.get("pictures") or pictures.DEFAULTS
    view = {key: value for key, value in saved.items() if key != "api_key"}
    return {**view, "has_key": bool(saved.get("api_key")),
            "spent": spend.month_cost(pictures.ledger_name(saved)) if saved.get("enabled") else 0.0}


def status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    document = picture_catalog.catalog(refresh=True)  # at most once a day
    return 200, {"ok": True, **_view(server), "local": picture_setup.readiness(server.settings, server.unit_dir, document),
                 "setup": server.picture_setup.status(), "recommended": pictures.RECOMMENDED,
                 "services": {name: {"url": pictures.DEFAULT_URLS.get(name, ""),
                                     "model": picture_services.DEFAULT_MODELS.get(name, "")}
                              for name in pictures.SERVICES}}


def _trial(server: "AssistantServer", body: dict[str, Any]) -> dict[str, Any]:
    """The service in ``body`` over the saved settings; a null key is the saved one for the same address."""
    saved = server.settings.get("pictures") or pictures.DEFAULTS
    trial = {**saved, **{key: body[key] for key in SERVICE_FIELDS if key in body}}
    if trial.get("service") in pictures.DEFAULT_URLS and not trial.get("url"):
        trial["url"] = pictures.DEFAULT_URLS[trial["service"]]
    if body.get("api_key", "") is None:
        trial["api_key"] = saved.get("api_key", "") if network.same_origin(trial.get("url"), saved.get("url")) else ""
    if trial.get("service") != "local" and "own_server" not in body:
        trial["own_server"] = trial.get("service") in ("comfyui", "automatic1111") or network.is_local_address(trial["url"])
    return pictures.validate_pictures({**trial, "enabled": True})


def check(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        return 200, picture_services.check(_trial(server, body))
    except pictures.PictureError as error:
        return _invalid(str(error))


def test(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        trial = _trial(server, body)
        made = pictures.generate({**server.settings, "pictures": trial}, picture_setup.TEST_PROMPT, "square")
    except pictures.PictureError as error:
        return _invalid(str(error))
    return 200, {"ok": True, "pictures": made}


def save(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    saved = server.settings.get("pictures") or pictures.DEFAULTS
    try:
        if body.get("enabled") is False:
            changed = {**saved, "enabled": False}
        elif any(key in body for key in SERVICE_FIELDS):
            changed = _trial(server, body)
            picture_services.check(changed)
        else:
            changed = {**saved}
        for key in ("price", "monthly_cap", "family_safe", "quality", "avoid_text", "detailed_prompts"):
            if key in body:
                changed[key] = body[key]
        changed = pictures.validate_pictures(changed)
        server.mutate_settings(lambda settings: settings.update(pictures=changed))
        show_start_button(server)
    except (pictures.PictureError, SettingsError) as error:
        return _invalid(str(error))
    return status(server, query, body)


def local_start(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        return 200, {"ok": True, **server.picture_setup.start(server, str(body.get("model") or ""),
                                                                test=body.get("test") is not False)}
    except SetupError as error:
        return _invalid(str(error))


def local_status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, {"ok": True, **server.picture_setup.status()}


def local_remove(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        picture_setup.remove(server.unit_dir, picture_setup.folder(server.settings), body.get("delete_downloads") is True)
    except (SetupError, OSError) as error:
        return _invalid(str(error))
    if (server.settings.get("pictures") or {}).get("service") == "local":
        server.mutate_settings(lambda settings: settings["pictures"].update(enabled=False))
        show_start_button(server)
    return status(server, query, body)


def make(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    edit = body.get("edit") or []
    if not isinstance(edit, list) or not all(isinstance(item, str) for item in edit):
        return _invalid("edit must be a list of pictures")
    try:
        if not (server.settings.get("pictures") or {}).get("enabled"):
            raise pictures.PictureError("Picture making is not set up. Set it up in the setup wizard's Image generation step.")
        return 200, {"ok": True, **server.picture_make.start(server, str(body.get("prompt") or ""),
                                                            str(body.get("size") or "square"), edit[:4],
                                                            str(body.get("session") or ""), body.get("as_written") is True)}
    except pictures.PictureError as error:
        return _invalid(str(error))


def make_status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, {"ok": True, **server.picture_make.status()}


def session_status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    from . import picture_sessions
    record = picture_sessions.shown((query.get("id") or [""])[0])
    if record is None:
        return _invalid("Those pictures are no longer kept.")
    return 200, {"ok": True, **record}


def delete_picture(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    from . import picture_sessions
    picture_id = str(body.get("id") or "")
    try:
        pictures.picture(picture_id)
    except pictures.PictureError as error:
        return _invalid(str(error))
    picture_sessions.remove_picture(str(body.get("session") or ""), picture_id)
    return 200, {"ok": True}


def save_picture(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        return 200, {"ok": True, "path": pictures.save(str(body.get("id") or ""))}
    except (pictures.PictureError, OSError) as error:
        return _invalid(str(error))


def copy_picture(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        record = pictures.picture(str(body.get("id") or ""))
        if not shutil.which("wl-copy"):
            raise pictures.PictureError("Copying a picture needs wl-copy (from wl-clipboard).")
        kind = {".jpg": "image/jpeg", ".webp": "image/webp"}.get(Path(record["file"]).suffix, "image/png")
        with open(record["file"], "rb") as source:
            subprocess.run(["wl-copy", "--type", kind], stdin=source, check=True, timeout=10)
    except (pictures.PictureError, OSError, subprocess.SubprocessError) as error:
        return _invalid(str(error))
    return 200, {"ok": True}


def wallpaper(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    from .tools import appearance
    from .tools.registry import ToolFailure
    try:
        path = pictures.save(str(body.get("id") or ""))
        appearance.set_wallpaper({"image": path})
    except (pictures.PictureError, OSError, ToolFailure) as error:
        return _invalid(str(error))
    return 200, {"ok": True, "path": path}


ROUTES: dict[tuple[str, str], Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]] = {
    ("GET", "/pictures"): status,
    ("POST", "/pictures/check"): check,
    ("POST", "/pictures/test"): test,
    ("POST", "/pictures"): save,
    ("POST", "/pictures/local"): local_start,
    ("GET", "/pictures/local"): local_status,
    ("POST", "/pictures/local/remove"): local_remove,
    ("POST", "/pictures/make"): make,
    ("GET", "/pictures/make"): make_status,
    ("GET", "/pictures/session"): session_status,
    ("POST", "/pictures/delete"): delete_picture,
    ("POST", "/pictures/save"): save_picture,
    ("POST", "/pictures/copy"): copy_picture,
    ("POST", "/pictures/wallpaper"): wallpaper,
}
