"""User-local runtimes for the optional built-in features. Only reviewed packages can be installed."""
from __future__ import annotations

import fcntl
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from .network import urlopen

UV_VERSION = "0.13.10"
# SHA-256 of Astral's manylinux2014 wheels, from the pinned PyPI release.
UV_WHEELS = {
    "x86_64": ("8b/99/fad906311e48fce22e4db71ee4c3df29bdb17b29eb36878f52b8dcd79237/"
               "uv-0.13.10-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
               "7cc9c41b43d583e34c781fd3446405b06e9c5fa2db468ce2a534d353db6429e5", 17653768),
    "aarch64": ("97/4b/12a9e73be39829da3ece358385c3c019ecdea91a5fc704381d584ad9a387/"
                "uv-0.13.10-py3-none-manylinux_2_17_aarch64.manylinux2014_aarch64.musllinux_1_1_aarch64.whl",
                "e89dd26ea831dde70639ba0a798fa04a4c7c0226fd2b241da86218bfa370e495", 18137926),
}


class SetupError(ValueError):
    pass


def folder() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "happy-bot" / "features"


def download(url: str, target: Path, size: int, sha256: str, *, progress=None) -> None:
    """Publish a fixed-size, checksum-verified download only once complete."""
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if shutil.disk_usage(target.parent).free < size + 16 * 1024**2:
        raise SetupError("There is not enough free space. Free some space or choose a smaller download.")
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        pending = Path(tmp) / "download"
        digest = hashlib.sha256()
        received = 0
        with urlopen(url, timeout=90, public=True) as response, pending.open("wb") as output:
            while chunk := response.read(256 * 1024):
                received += len(chunk)
                if received > size:
                    raise SetupError("The download was larger than expected. Check for an updated Happy Bot release.")
                output.write(chunk)
                digest.update(chunk)
                if progress:
                    progress(received)
        if received != size or digest.hexdigest() != sha256:
            raise SetupError("The download failed its integrity check. Try the download again.")
        pending.replace(target)


def installer_supported() -> bool:
    return bool(shutil.which("uv") or platform.machine() in UV_WHEELS)


def uv() -> str:
    installed = shutil.which("uv")
    if installed:
        return installed
    arch = platform.machine()
    if arch not in UV_WHEELS:
        raise SetupError("Install uv from your distribution’s software manager, then try again.")
    root = folder() / f"uv-{UV_VERSION}"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    executable = root / "uv"
    with (root / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not executable.is_file():
            wheel_path, digest, size = UV_WHEELS[arch]
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                wheel = Path(tmp) / "uv.whl"
                download(f"https://files.pythonhosted.org/packages/{wheel_path}", wheel, size, digest)
                with zipfile.ZipFile(wheel) as archive, archive.open(f"uv-{UV_VERSION}.data/scripts/uv") as source:
                    pending = Path(tmp) / "uv"
                    with pending.open("wb") as output:
                        shutil.copyfileobj(source, output)
                    pending.chmod(0o700)
                    pending.replace(executable)
    return str(executable)


def managed_python(package: str) -> Path:
    return folder() / "environments" / package / "bin/python"


def install_python_package(package: str) -> Path:
    if package not in {"pywhispercpp==1.5.1", "piper-tts==1.8.0", "duckduckgo-mcp-server==0.7.0", "openzim-mcp==3.5.2",
                       "model2vec==0.11.0", "radicale==3.9.2", "vosk==0.3.45"}:
        raise SetupError("Unknown optional feature package.")
    python = managed_python(package)
    env = python.parent.parent
    env.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (env.parent / (package + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (env / ".ready").is_file() and python.is_file():
            return python
        installer = uv()
        # A private interpreter also works on distributions with older system Python.
        options = {**os.environ, "UV_PYTHON_INSTALL_DIR": str(folder() / "python"),
                   "UV_CACHE_DIR": str(folder() / "cache"), "UV_NO_PROGRESS": "1"}
        minimum = (3, 12) if package.startswith("openzim-mcp==") else (3, 11)
        interpreter = sys.executable if minimum <= sys.version_info[:2] <= (3, 13) else "3.13"
        commands = [[installer, "--no-config", "venv", "--allow-existing", "--python", interpreter, str(env)],
                    [installer, "--no-config", "pip", "install", "--python", str(python),
                     "--only-binary", ":all:", "--default-index", "https://pypi.org/simple", package,
                     *(["llm==0.38"] if package == "model2vec==0.11.0" else []),
                     # Vosk's other requirements serve only its download helpers, and srt has no wheel
                     # (wake_worker.py stands in for them): its C library needs just cffi.
                     *(["--no-deps", "cffi==2.1.1", "pycparser==3.12"] if package == "vosk==0.3.45" else [])]]
        for cmd in commands:
            try:
                subprocess.run(cmd, env=options, check=True, timeout=300, capture_output=True)
            except (OSError, subprocess.SubprocessError) as exc:
                raise SetupError("Could not install this feature. Check free space and internet access, then try again.") from exc
        (env / ".ready").touch(mode=0o600)
    return python


def executable(package: str, program: str, *, install: bool = False) -> str | None:
    installed = shutil.which(program)
    if installed:
        return installed
    python = managed_python(package)
    entry = python.with_name(program)
    if entry.is_file() and (python.parent.parent / ".ready").is_file():
        return str(entry)
    if install:
        install_python_package(package)
        if not entry.is_file():
            raise SetupError(f"The installed package did not provide {program}. Choose another option.")
        return str(entry)
    return None
