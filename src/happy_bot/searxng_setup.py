"""Happy Bot's own SearXNG: set it up for the user, keep it running and current, and remove it.

Setup's recommended web search (``search_choices``, "Set up SearXNG for me") calls ``set_up``; the
``web_search`` role then points at ``web_search_server`` for ``url``. Nothing here runs until the user
chooses it. The instance serves this computer only:

- ``settings.yml`` (``settings_text``): a random ``server.secret_key``, ``limiter`` and
  ``public_instance`` off (the limiter guards public servers from bots and would need Valkey),
  ``image_proxy`` off and JSON results on, over SearXNG's defaults (``use_default_settings``).
  Wikipedia, Wikidata and OpenStreetMap ask whoever runs an instance for a contact, and SearXNG
  will not start those engines without ``general.contact_url``. The user may give one when setting
  up (optional, checked by ``contact_url``); without it those engines, and the Tor search engines
  (which need Tor), are left out so they do not fail at every start.
- It listens on 127.0.0.1 only, on a free port chosen once and kept in ``state.json``.

Two ways to run it, chosen when setting up (``method``):

- ``container`` when Podman, or Docker the user may use, is installed: the official image pinned by
  digest (``IMAGE``/``IMAGE_DIGEST``), published on 127.0.0.1 only, with the settings mounted
  read-only and ``FORCE_OWNERSHIP=false`` so the image never changes the owner of the user's files.
  Its cache lives inside the container and goes with it.
- ``python`` otherwise: SearXNG's source at a pinned commit (``SOURCE_COMMIT``, checked against
  ``SOURCE_SHA256``) and its pinned requirements in a private environment made with ``uv``, wheels
  only (no compiler), run with ``python -m searx.webapp``.

Either way it runs as the user service ``UNIT`` (marked ``X-HappyBot=yes``; ``PartOf`` and wanted by
the daemon, so it starts and stops with it). Files live in ``folder()`` (mode 0700; the mounted
config folder inside is 0755 so the container's own user can read it).

Updates (``update``, from ``update_loop`` in the daemon once a day, acting weekly): search engines
change their pages, so SearXNG must stay current. The container pulls the newest image, the
Python route the newest commit into a new folder; the new version must pass the same health check
and test search, or the previous one is put back. A test search that fails only leaves the old
version running and is tried again next week.

Threading: ``set_up``, ``update`` and ``remove`` are serialised by ``LOCK`` and block (downloads, a
first container start); callers run them off the GLib loop.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.error import URLError

from . import feature_runtime, user_timers, web_search_server
from .feature_runtime import SetupError
from .network import urlopen
from .runtime_paths import DAEMON_UNIT, write_private_file

UNIT = "happy-bot-searxng.service"
CONTAINER = "happy-bot-searxng"
IMAGE = "docker.io/searxng/searxng"
# The image checked when this release was made (2026-11-28); updates move to newer ones.
IMAGE_DIGEST = "sha256:cf1291dbfb8f21585ebbaeb2665d5ecd10431c62cbbcf6503301f362a9c3f6db"
SOURCE_REPOSITORY = "searxng/searxng"
SOURCE_COMMIT = "d96f0ec9bbb8555bd379334a4adcbd1dc06575d5"
SOURCE_SIZE = 6746474
SOURCE_SHA256 = "3e71f4d170a39216f9f4365a376b9ae2792875a546d890488857dbd41f010fda"
MAX_SOURCE_BYTES = 64 * 1024 * 1024
UPDATE_DAYS = 7
# Engines that will not start without a contact (Wikimedia's and OpenStreetMap's policies), and the Tor
# search engines, which need a Tor proxy this instance does not have.
CONTACT_ENGINES = ("wikipedia", "wikidata", "openstreetmap")
UNUSABLE_ENGINES = ("torch", "ahmia")
MAX_CONTACT_CHARS = 200
START_SECONDS = 120
TEST_QUERY = "weather"
LOCK = threading.Lock()


def folder() -> Path:
    return feature_runtime.folder() / "searxng"


def state() -> dict:
    try:
        return json.loads((folder() / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(value: dict) -> None:
    write_private_file(folder() / "state.json", json.dumps(value, indent=1))


def url(port: int | None = None) -> str:
    return f"http://127.0.0.1:{port or state().get('port', 0)}"


def contact_url(value: str) -> str:
    """The user's optional contact as SearXNG wants it: "" (none), ``mailto:`` an email address, or a web page."""
    value = value.strip()
    if not value:
        return ""
    if len(value) > MAX_CONTACT_CHARS or any(ord(ch) < 32 or ch in "\"'\\<>" for ch in value) or " " in value:
        raise SetupError("Enter the contact as one email address or web page address, or leave it empty.")
    if value.startswith(("http://", "https://")):
        return value
    address = value.removeprefix("mailto:")
    name, _, domain = address.partition("@")
    if not name or "." not in domain or domain.startswith(".") or domain.endswith("."):
        raise SetupError("Enter the contact as an email address or a web page starting with https://, or leave it empty.")
    return "mailto:" + address


def settings_text(secret: str, port: int, *, container: bool, contact: str = "") -> str:
    """SearXNG's settings for a private instance on this computer (see the module notes)."""
    # Inside a container it listens on all of the container's own addresses; only 127.0.0.1 on the
    # host is published. Run directly, it listens on 127.0.0.1 itself.
    bind, listen = ("0.0.0.0", 8080) if container else ("127.0.0.1", port)
    removed = UNUSABLE_ENGINES + (() if contact else CONTACT_ENGINES)
    return (
        "# Written by Happy Bot for a private SearXNG on this computer. Happy Bot rewrites it.\n"
        "use_default_settings:\n"
        "  engines:\n"
        f"    remove: [{', '.join(removed)}]\n"
        # JSON strings are valid YAML, so the user's contact cannot change anything else here.
        + (f"general:\n  contact_url: {json.dumps(contact)}\n" if contact else "")
        + "server:\n"
        f"  secret_key: \"{secret}\"\n"
        f"  bind_address: \"{bind}\"\n"
        f"  port: {listen}\n"
        "  limiter: false\n"
        "  public_instance: false\n"
        "  image_proxy: false\n"
        "search:\n"
        "  formats: [html, json]\n"
    )


def container_engine() -> str:
    """Podman, or Docker when this user may use it; "" when neither."""
    podman = shutil.which("podman")
    if podman:
        return podman
    docker = shutil.which("docker")
    if docker:
        try:
            if subprocess.run([docker, "info"], capture_output=True, timeout=20).returncode == 0:
                return docker
        except (OSError, subprocess.TimeoutExpired):
            pass
    return ""


def method() -> str:
    """How a new setup would run SearXNG: ``container``, ``python``, or "" when neither is possible."""
    if container_engine():
        return "container"
    return "python" if feature_runtime.installer_supported() else ""


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def _run(command: list[str], seconds: int, problem: str) -> str:
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=seconds)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SetupError(problem) from error
    if completed.returncode:
        raise SetupError(problem)
    return completed.stdout


def _write_settings(current: dict) -> None:
    config = folder() / "config"
    config.mkdir(parents=True, exist_ok=True)
    # The container's own user must read the settings; the 0700 folder above keeps other users out.
    config.chmod(0o755)
    text = settings_text(current["secret"], current["port"], container=current["method"] == "container",
                         contact=current.get("contact", ""))
    path = config / "settings.yml"
    temporary = config / ".settings.yml.tmp"
    temporary.write_text(text, encoding="utf-8")
    temporary.chmod(0o644 if current["method"] == "container" else 0o600)
    temporary.replace(path)


def _unit_text(current: dict) -> str:
    q = user_timers.quote_exec
    config = folder() / "config"
    if current["method"] == "container":
        engine = current["engine"]
        image = f"{IMAGE}@{current['version']}"
        service = (
            f"ExecStartPre=-{q(engine)} rm -f {CONTAINER}\n"
            f"ExecStart={q(engine)} run --rm --name {CONTAINER} --pull=never -p 127.0.0.1:{current['port']}:8080 "
            f"-e FORCE_OWNERSHIP=false -v {q(str(config) + ':/etc/searxng:ro,Z')} {q(image)}\n"
            f"ExecStop={q(engine)} stop -t 10 {CONTAINER}\n"
        )
    else:
        source = folder() / f"source-{current['version']}"
        python = folder() / f"env-{current['version']}" / "bin" / "python"

        def env(name, value):
            return q(f"{name}={value}").replace("$$", "$")

        service = (
            f"Environment={env('SEARXNG_SETTINGS_PATH', config / 'settings.yml')}\n"
            f"Environment={env('PYTHONPATH', source)}\n"
            f"WorkingDirectory={q(str(source))}\n"
            f"ExecStart={q(str(python))} -m searx.webapp\nUMask=0077\n"
        )
    return (f"[Unit]\nDescription=Happy Bot web search (SearXNG)\nX-HappyBot=yes\nPartOf={DAEMON_UNIT}\n"
            f"[Service]\n{service}Restart=on-failure\nRestartSec=5\n"
            f"[Install]\nWantedBy={DAEMON_UNIT}\n")


def _start(current: dict, unit_dir: Path) -> None:
    unit_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = unit_dir / UNIT
    if path.exists() and user_timers.read_setting(path, "X-HappyBot") != "yes":
        raise SetupError("A different service already uses Happy Bot’s web search unit name.")
    write_private_file(path, _unit_text(current))
    user_timers.systemctl("daemon-reload")
    ok, message = user_timers.systemctl("restart", UNIT)
    if not ok:
        raise SetupError(f"SearXNG could not be started: {message}")


def _healthy(port: int) -> None:
    """Wait for the instance, then prove it answers a real search with results."""
    deadline = time.monotonic() + START_SECONDS
    while True:
        try:
            with urlopen(url(port) + "/healthz", timeout=5) as response:
                if response.status == 200:
                    break
        except (URLError, OSError):
            pass
        if time.monotonic() > deadline:
            raise SetupError("SearXNG did not start. Try again, or choose another web search.")
        time.sleep(1)
    try:
        if not web_search_server.search(url(port), TEST_QUERY, 3):
            raise SetupError("SearXNG started but found nothing for a test search. Check the internet "
                             "connection, then try again.")
    except web_search_server.SearchFailed as error:
        raise SetupError(str(error)) from error


def _pull(engine: str, reference: str) -> str:
    """Pull ``reference``; the digest it resolved to."""
    _run([engine, "pull", reference], 900, "The SearXNG image could not be downloaded. Check the internet "
                                          "connection and free space, then try again.")
    out = _run([engine, "image", "inspect", reference, "--format", "{{range .RepoDigests}}{{println .}}{{end}}"],
               60, "The SearXNG image could not be checked.")
    for line in out.split():
        if "@sha256:" in line:
            return line.split("@", 1)[1]
    raise SetupError("The SearXNG image could not be checked.")


def _install_source(commit: str, size: int, sha256: str, progress: Callable[[str], None]) -> None:
    """SearXNG at ``commit`` and its pinned requirements, in folders named after the commit."""
    source, env = folder() / f"source-{commit}", folder() / f"env-{commit}"
    if (env / ".ready").exists():
        return
    progress("Downloading SearXNG")
    archive = folder() / f"source-{commit}.tar.gz"
    address = f"https://codeload.github.com/{SOURCE_REPOSITORY}/tar.gz/{commit}"
    if sha256:
        feature_runtime.download(address, archive, size, sha256)
    else:  # an update: GitHub publishes no checksum for a commit archive; HTTPS and a size cap guard it
        with urlopen(address, timeout=90, public=True) as response, archive.open("wb") as output:
            received = 0
            while chunk := response.read(256 * 1024):
                received += len(chunk)
                if received > MAX_SOURCE_BYTES:
                    raise SetupError("The SearXNG download was larger than expected.")
                output.write(chunk)
    shutil.rmtree(source, ignore_errors=True)
    with tempfile.TemporaryDirectory(dir=folder()) as stage:
        with tarfile.open(archive) as tar:
            tar.extractall(stage, filter="data")  # no links or paths outside the folder
        top = list(Path(stage).iterdir())
        if len(top) != 1 or not (top[0] / "searx").is_dir():
            raise SetupError("The SearXNG download was not what was expected.")
        top[0].replace(source)
    archive.unlink()
    # The download has no git history to read the version from; SearXNG reads this file instead.
    (source / "searx" / "version_frozen.py").write_text(
        f'VERSION_STRING = "{commit[:12]}"\nVERSION_TAG = "{commit[:12]}"\nDOCKER_TAG = ""\n'
        f'GIT_URL = "https://github.com/{SOURCE_REPOSITORY}"\nGIT_BRANCH = "master"\n', encoding="utf-8")
    progress("Installing SearXNG")
    installer = feature_runtime.uv()
    options = {**os.environ, "UV_PYTHON_INSTALL_DIR": str(feature_runtime.folder() / "python"),
               "UV_CACHE_DIR": str(feature_runtime.folder() / "cache"), "UV_NO_PROGRESS": "1"}
    interpreter = sys.executable if (3, 11) <= sys.version_info[:2] <= (3, 13) else "3.13"
    for command in ([installer, "--no-config", "venv", "--allow-existing", "--python", interpreter, str(env)],
                    [installer, "--no-config", "pip", "install", "--python", str(env / "bin" / "python"),
                     "--only-binary", ":all:", "--default-index", "https://pypi.org/simple",
                     "-r", str(source / "requirements.txt"), "-r", str(source / "requirements-server.txt")]):
        try:
            subprocess.run(command, env=options, check=True, timeout=600, capture_output=True)
        except (OSError, subprocess.SubprocessError) as error:
            raise SetupError("SearXNG could not be installed. Check free space and the internet connection, "
                             "then try again.") from error
    (env / ".ready").touch(mode=0o600)


def _remove_version(current: dict, version: str) -> None:
    if current.get("method") == "python" and version and version != current.get("version"):
        shutil.rmtree(folder() / f"source-{version}", ignore_errors=True)
        shutil.rmtree(folder() / f"env-{version}", ignore_errors=True)


def set_up(unit_dir: Path, progress: Callable[[str], None] = lambda message: None, *,
           contact: str | None = None) -> str:
    """Install (or repair) and start Happy Bot's SearXNG; its address once a test search worked.

    ``contact`` is the user's optional contact for Wikipedia and OpenStreetMap ("" for none); None
    keeps the one saved before.
    """
    with LOCK:
        current = state()
        contact = current.get("contact", "") if contact is None else contact_url(contact)
        route = current.get("method") or method()
        if not route:
            raise SetupError("Setting up SearXNG needs Podman or Docker, or the uv installer. Install one from "
                             "your software manager, or choose another web search.")
        folder().mkdir(mode=0o700, parents=True, exist_ok=True)
        folder().chmod(0o700)
        current = {"method": route, "port": current.get("port") or _free_port(),
                   "secret": current.get("secret") or secrets.token_hex(32),
                   "version": current.get("version", ""), "checked": current.get("checked", 0), "contact": contact}
        if route == "container":
            current["engine"] = container_engine()
            if not current["engine"]:
                raise SetupError("Podman or Docker is no longer available. Install one, or remove Happy Bot’s "
                                 "SearXNG and set it up again.")
            progress("Downloading SearXNG (about 280 MB the first time)")
            current["version"] = current["version"] or IMAGE_DIGEST
            _pull(current["engine"], f"{IMAGE}@{current['version']}")
        else:
            current["version"] = current["version"] or SOURCE_COMMIT
            pinned = current["version"] == SOURCE_COMMIT
            _install_source(current["version"], SOURCE_SIZE if pinned else 0, SOURCE_SHA256 if pinned else "", progress)
        current["checked"] = current["checked"] or time.time()
        _write_settings(current)
        _save_state(current)
        progress("Starting SearXNG")
        _start(current, unit_dir)
        user_timers.systemctl("enable", UNIT)
        progress("Trying a search")
        _healthy(current["port"])
        return url(current["port"])


def _latest_commit() -> str:
    with urlopen(f"https://api.github.com/repos/{SOURCE_REPOSITORY}/commits/master", timeout=30, public=True) as response:
        sha = json.loads(response.read(1024 * 1024)).get("sha", "")
    if len(sha) != 40 or not all(c in "0123456789abcdef" for c in sha):
        raise SetupError("GitHub did not name SearXNG's newest version.")
    return sha


def update(unit_dir: Path, *, force: bool = False) -> str:
    """Move to SearXNG's newest version when a week has passed (or ``force``); what happened, in words."""
    with LOCK:
        current = state()
        if not current.get("method"):
            return "Happy Bot's SearXNG is not set up."
        if not force and time.time() - current.get("checked", 0) < UPDATE_DAYS * 86400:
            return "SearXNG was checked for updates recently."
        previous = dict(current)
        try:
            if current["method"] == "container":
                newest = _pull(current["engine"], f"{IMAGE}:latest")
            else:
                newest = _latest_commit()
                if newest != current["version"]:
                    _install_source(newest, 0, "", lambda message: None)
        except (SetupError, URLError, OSError) as error:
            return f"SearXNG could not be checked for updates: {error}"
        current["checked"] = time.time()
        if newest == current["version"]:
            _save_state(current)
            return "SearXNG is up to date."
        current["version"] = newest
        try:
            _start(current, unit_dir)
            _healthy(current["port"])
        except SetupError as error:
            previous["checked"] = current["checked"]  # try the newer one again next week, not every day
            _save_state(previous)
            _start(previous, unit_dir)
            _remove_version(previous, newest)
            return f"The newest SearXNG did not pass its test search, so the previous one is kept: {error}"
        _save_state(current)
        _remove_version(current, previous["version"])
        if current["method"] == "container":  # the old image, unless the latest tag still points at it
            subprocess.run([current["engine"], "image", "rm", f"{IMAGE}@{previous['version']}"], capture_output=True,
                           timeout=60, check=False)
        return "SearXNG was updated."


def update_loop(unit_dir: Path, closing: threading.Event, report: Callable[[str], None] = print) -> None:
    """Check once a day whether the weekly update is due, until ``closing`` is set."""
    while not closing.wait(3600 if not state().get("method") else 86400):
        if state().get("method"):
            report(update(unit_dir))


def remove(unit_dir: Path) -> None:
    """Stop and delete Happy Bot's SearXNG: its service, container image or environment, and settings."""
    with LOCK:
        current = state()
        path = unit_dir / UNIT
        if path.exists() and user_timers.read_setting(path, "X-HappyBot") == "yes":
            user_timers.systemctl("disable", "--now", UNIT)
            path.unlink()
            user_timers.systemctl("daemon-reload")
        if current.get("method") == "container" and current.get("engine"):
            # The image is held by its pinned digest and, after an update check, by the latest tag too.
            for command in ([current["engine"], "rm", "-f", CONTAINER],
                            [current["engine"], "image", "rm", f"{IMAGE}@{current.get('version', '')}"],
                            [current["engine"], "image", "rm", f"{IMAGE}:latest"]):
                subprocess.run(command, capture_output=True, timeout=60, check=False)
        from .feature_locations import remove_service_data
        remove_service_data("web", folder())


def describe_download() -> str:
    """What setting up would download, for the setup choice's description."""
    route = method()
    if route == "container":
        return "Happy Bot downloads SearXNG's official container (about 280 MB) and runs it on this computer only."
    if route == "python":
        return "Happy Bot downloads SearXNG and its parts (up to about 100 MB) and runs it on this computer only."
    return ""
