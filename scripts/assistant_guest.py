#!/usr/bin/env python3
"""Prepare and inspect the private VM used by the assistant acceptance tests.

``bootstrap-qemu``, ``prepare``, ``status`` and ``smoke`` build and verify the disposable guest
(``tests/live_assistant/guest_vm.py``). ``gate-check [ID...]`` plays the acceptance gate's scenarios in
fresh guests without a model (``tests/live_assistant/gate.py`` ``self_check``) and exits non-zero unless
every reference action passes and every do-nothing and wrong action fails.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from live_assistant import guest_vm

MIRROR = "https://geo.mirror.pkgbuild.com/"
ARCH_BOXES_KEY = "656E4C5AC1CC3B86E539D97E343635A6859A9174"
IMAGE_KEY_URL = "https://gitlab.archlinux.org/archlinux/arch-boxes/-/raw/master/README.md"


def fetch(url, dest):
    if not dest.exists():
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as part:
            try:
                with urlopen(url, timeout=90) as source:
                    shutil.copyfileobj(source, part)
                part.flush()
                os.replace(part.name, dest)
            finally:
                Path(part.name).unlink(missing_ok=True)
    return dest


def bootstrap(cache):
    """Extract signed official Arch binaries under the user's cache, never through the host package manager."""
    if not shutil.which("pacman-key"):
        raise RuntimeError("For automatic QEMU download an Arch-compatible host trust store is required. "
                           "Otherwise provide qemu-system-x86_64 and qemu-img on PATH.")
    packages = ("qemu-system-x86", "qemu-system-x86-firmware", "qemu-common", "qemu-img", "seabios",
                "libslirp", "capstone", "vde2", "rdma-core", "libxdp", "libcbor", "ndctl", "dtc")
    base = MIRROR + "extra/os/x86_64/"
    listing = urlopen(base, timeout=30).read().decode()
    prefix = cache / "qemu"
    prefix.mkdir(exist_ok=True)

    def verified(name):
        match = re.search('href="(' + re.escape(name) + r'-[0-9][^"]+\.pkg\.tar\.zst)"', listing)
        if not match:
            raise RuntimeError(f"Could not find the official {name} package.")
        filename = match[1]
        package = fetch(base + filename, cache / filename)
        sig = fetch(base + filename + ".sig", cache / (filename + ".sig"))
        subprocess.run(["pacman-key", "--verify", sig, package], check=True)
        return package

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as workers:
        for package in workers.map(verified, packages):
            subprocess.run(["bsdtar", "-xf", package, "-C", prefix, "usr/"], check=True)


def cloud_image(cache):
    base = MIRROR + "images/latest/"
    index = urlopen(base, timeout=30).read().decode()
    name = re.search(r'href="(Arch-Linux-x86_64-cloudimg-[0-9.]+\.qcow2)"', index)[1]
    image = fetch(base + name, cache / name)
    signature = fetch(base + name + ".sig", cache / (name + ".sig"))
    readme = urlopen(IMAGE_KEY_URL, timeout=30).read()
    key = re.search(rb"-----BEGIN PGP PUBLIC KEY BLOCK-----.*?-----END PGP PUBLIC KEY BLOCK-----", readme, re.S)[0]
    with tempfile.TemporaryDirectory(dir=cache) as work:
        keyfile = Path(work) / "images.gpg"
        subprocess.run(["gpg", "--homedir", work, "--batch", "--dearmor", "--output", keyfile], input=key, check=True)
        result = subprocess.check_output(["gpgv", "--keyring", keyfile, "--status-fd=1", signature, image], text=True)
    if not re.search(r"^\[GNUPG:\] VALIDSIG " + ARCH_BOXES_KEY + " ", result, re.M):
        raise RuntimeError("Unexpected Arch cloud image signing key.")
    return image


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("bootstrap-qemu", "prepare", "status", "smoke", "gate-check"))
    parser.add_argument("ids", nargs="*", metavar="ID", help="With gate-check: the gate scenarios to play; all when none is named.")
    parser.add_argument("--jobs", type=int, default=4, help="With gate-check: how many guests run at once (default 4).")
    args = parser.parse_args()
    cache = guest_vm.cache_dir()
    if args.command == "status":
        print(json.dumps(guest_vm.status(), indent=2))
        return
    if args.command == "gate-check":
        # Plays every gate scenario without a model: the right action must pass, nothing and a wrong one must fail.
        from live_assistant import gate
        sys.exit(0 if gate.self_check(args.ids, jobs=args.jobs) else 1)
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.command == "bootstrap-qemu":
        bootstrap(cache)
    elif args.command == "prepare":
        guest_vm.prepare(cloud_image(cache))
    elif args.command == "smoke":
        print(json.dumps(guest_vm.smoke(), indent=2))


if __name__ == "__main__":
    main()
