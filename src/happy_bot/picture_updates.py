"""Keeping Happy Bot's own picture generator current: a newer stable-diffusion.cpp build, tested, or the old one back.

The reviewed picture model list (picture_catalog.py) pins one stable-diffusion.cpp release. When the
project publishes a newer pin, an installed generator (picture_setup.py ``installed``) is moved to it
at most once a week (``WEEK``; the last check is in ``<folder>/updates.json``): the new build is
downloaded and checked, the unit is pointed at it and restarted, and a small test picture is made. If
any step fails, the unit goes back to the old build and is restarted, and the old build is kept; after
a success the old build is deleted. The model itself never changes here: a better model for this
computer only appears as a suggestion in the wizard (picture_setup.py ``readiness``), since it is a
download of many gigabytes the user should choose.

``migrate`` first brings an install from before ``installed.json`` existed up to date (its server folder
named by release alone, its model recorded only in the unit), without downloading anything.

``update_loop`` runs on its own daemon thread (daemon_http.py ``serve``): every ``CHECK_SECONDS`` it
calls ``update_once``, which does nothing under Local only, without an installed generator, or while a
picture is being made or the generator is being set up. Outcomes are reported through ``report`` (the
daemon's log) and returned as one line.
"""

from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from . import picture_catalog, picture_setup, user_timers
from .feature_runtime import SetupError
from .runtime_paths import write_private_file

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

WEEK = 7 * 24 * 3600
CHECK_SECONDS = 6 * 3600


def migrate(unit_dir: Path, location: Path, document: dict[str, Any]) -> bool:
    """Record an install made before ``installed.json``; True when it did."""
    if picture_setup.installed(location) or not picture_setup._own_unit(unit_dir):
        return False
    entry = picture_catalog.model(document, picture_setup.running_model(unit_dir))
    old = next((path for path in location.glob("sd-*") if path.is_dir() and (path / "sd-server").is_file()
                and not path.name.endswith(("-vulkan", "-cpu"))), None)
    if entry is None or old is None:
        return False
    release = old.name.removeprefix("sd-")
    target = picture_setup.server_binary(location, release, "vulkan").parent
    old.rename(target)
    for item in entry["files"]:
        picture_setup._present(location, item)  # moves a file kept by its name alone into its repository folder
    picture_setup._record(location, release, "vulkan", entry)
    if picture_setup.write_unit(unit_dir, location, release, "vulkan", entry):
        user_timers.systemctl("restart", picture_setup.UNIT)
    return True


def _busy(server: "AssistantServer") -> bool:
    return server.picture_setup.status().get("state") == "working" or server.picture_make.status().get("state") == "working"


def update_once(server: "AssistantServer", *, force: bool = False) -> str:
    """One check; returns what happened in a line ("" when there was nothing to do)."""
    if server.settings.get("agent", {}).get("local_only") or not server.manage_units:
        return ""
    location = picture_setup.folder(server.settings)
    if not picture_setup._own_unit(server.unit_dir) or _busy(server):
        return ""
    migrate(server.unit_dir, location, picture_catalog.catalog())
    state_path = location / "updates.json"
    try:
        last = json.loads(state_path.read_text()).get("checked_at", 0)
    except (OSError, ValueError):
        last = 0
    if not force and time.time() - last < WEEK:
        return ""
    document = picture_catalog.catalog(refresh=True)
    record = picture_setup.installed(location)
    write_private_file(state_path, json.dumps({"checked_at": int(time.time())}))
    if not record or record["release"] == document["server"]["release"]:
        return ""
    old, new, kind = record["release"], document["server"]["release"], record["build"]
    try:
        picture_setup.prepare_server(location, document["server"], kind, lambda *args: None)
        picture_setup.write_unit(server.unit_dir, location, new, kind, record["model"])
        picture_setup._systemctl("restart", picture_setup.UNIT)
        endpoint = picture_setup.wait_ready(server.unit_dir, location)
        picture_setup.test_picture(endpoint, picture_setup.api_key(location), 256)
    except (SetupError, OSError) as error:
        try:
            picture_setup.write_unit(server.unit_dir, location, old, kind, record["model"])
            picture_setup._systemctl("restart", picture_setup.UNIT)
        except (SetupError, OSError):
            pass
        return f"The picture generator could not move to {new}; it stays on {old}. ({error})"
    picture_setup._record(location, new, kind, record["model"])
    shutil.rmtree(picture_setup.server_binary(location, old, kind).parent, ignore_errors=True)
    return f"The picture generator was updated from {old} to {new}."


def update_loop(server: "AssistantServer", closing: threading.Event, report: Callable[[str], None] = print) -> None:
    while not closing.is_set():
        try:
            outcome = update_once(server)
        except Exception as error:  # noqa: BLE001  a failed check must not end the loop
            outcome = f"Checking the picture generator for updates failed: {error}"
        if outcome:
            report(outcome)
        if closing.wait(CHECK_SECONDS):
            return
