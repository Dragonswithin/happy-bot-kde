"""An offline QEMU VM with disposable copy-on-write overlays and private SSH control."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tarfile
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
MIRROR = "geo.mirror.pkgbuild.com"
BASE = "plasma-v1.qcow2"


def cache_dir():
    return Path(os.getenv("HAPPY_BOT_GUEST_CACHE", Path(os.getenv("XDG_CACHE_HOME", Path.home() / ".cache"))
                          / "happy-bot-assistant-guest")).resolve()


def command(program, *args):
    prefix = cache_dir() / "qemu/usr"
    binary = shutil.which(program)
    env = os.environ.copy()
    extra = []
    if not binary:
        binary = str(prefix / "bin" / program)
        if not Path(binary).is_file():
            raise RuntimeError(f"Missing {program}. See docs/ASSISTANT-GUEST.md.")
        env["LD_LIBRARY_PATH"] = str(prefix / "lib")
        if program == "qemu-system-x86_64":
            extra = ["-L", str(prefix / "share/qemu")]
    return [binary, *extra, *map(str, args)], env


def qimg(*args):
    argv, env = command("qemu-img", *args)
    subprocess.run(argv, env=env, check=True, stdout=subprocess.DEVNULL)


def status():
    cache = cache_dir()
    return {"cache": str(cache), "base": (cache / BASE).is_file(), "kvm": os.access("/dev/kvm", os.R_OK | os.W_OK),
            "qemu": bool(shutil.which("qemu-system-x86_64") or (cache / "qemu/usr/bin/qemu-system-x86_64").is_file())}


def make_seed(seed, public_key, work):
    seed.touch()
    with seed.open("wb") as f:
        f.truncate(1 << 20)
    subprocess.run(["mkfs.vfat", "-n", "CIDATA", seed], check=True, stdout=subprocess.DEVNULL)
    files = {
        "meta-data": "instance-id: happy-bot-guest-v1\nlocal-hostname: happy-bot-guest\n",
        "user-data": "#cloud-config\ndisable_root: false\nssh_pwauth: false\n"
                     "ssh_deletekeys: false\n"
                     "bootcmd:\n  - [sh, -c, 'ssh-keygen -A && /usr/bin/sshd']\nusers:\n"
                     "  - name: root\n    ssh_authorized_keys:\n"
                     f"      - {' '.join(public_key.split()[:2])}\n"
                     "  - name: tester\n    shell: /bin/bash\n    lock_passwd: true\n"
                     "runcmd:\n  - [systemctl, enable, --now, sshd]\n",
    }
    for name, data in files.items():
        source = work / name
        source.write_text(data)
        subprocess.run(["mcopy", "-i", seed, source, "::" + name], check=True)


def checkout():
    # Copy the app and test source, including current Python edits. Exclude private state and symlinks.
    names = subprocess.check_output(["git", "-C", ROOT, "ls-files", "-cz", "--", "src/happy_bot"]).decode().split("\0")
    names.extend(str(p.relative_to(ROOT)) for p in (ROOT / "src/happy_bot").rglob("*.py"))
    names.extend(str(p.relative_to(ROOT)) for p in (ROOT / "tests/live_assistant").glob("*.py"))
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        for name in sorted(set(filter(None, names))):
            path = ROOT / name
            if path.is_file() and not path.is_symlink() and "__pycache__" not in path.parts:
                archive.add(path, arcname=name, recursive=False)
    return data.getvalue()


class Session:
    def __init__(self, work, port, process, preparing):
        cache = cache_dir()
        self.work, self.process, self.port = work, process, port
        self.args = ["ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3",
                     "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "LogLevel=ERROR",
                     "-o", "HostKeyAlias=happy-bot-private-guest", "-o", "UpdateHostKeys=no",
                     "-o", "UserKnownHostsFile=" + str(cache / "known_hosts"),
                     "-o", "StrictHostKeyChecking=" + ("accept-new" if preparing else "yes"),
                     "-i", str(cache / "control_key"), "-p", str(port)]
        self.target = "root@127.0.0.1"

    def ssh(self, remote, *, input=None, timeout=120, check=True):
        result = subprocess.run([*self.args, self.target, remote], input=input, capture_output=True, timeout=timeout)
        if check and result.returncode:
            detail = (result.stderr or result.stdout)[-700:].decode(errors="replace").strip()
            raise RuntimeError(f"Guest command exited {result.returncode}: {detail}")
        return result

    @contextmanager
    def reverse(self, remote_port, host, port):
        tunnel = subprocess.Popen([*self.args, "-N", "-o", "ExitOnForwardFailure=yes", "-R",
                                  f"127.0.0.1:{remote_port}:{host}:{port}", self.target])
        try:
            for _ in range(30):
                if tunnel.poll() is not None:
                    raise RuntimeError("Guest SSH forwarding failed")
                if self.ssh(f"ss -ltn 'sport = :{remote_port}' | tail -n+2", timeout=6).stdout.strip():
                    break
                time.sleep(.1)
            else:
                raise RuntimeError("Guest SSH forwarding did not start")
            yield
        finally:
            tunnel.terminate()
            tunnel.wait(timeout=10)


def qemu_args(disk, seed, port, work):
    return ["-machine", "q35,accel=kvm", "-cpu", "host", "-smp", "4", "-m", "4096", "-display", "none",
            "-nodefaults", "-device", "VGA", "-device", "virtio-rng-pci", "-device", "qemu-xhci",
            "-device", "usb-kbd", "-monitor", f"unix:{work}/monitor,server=on,wait=off",
            "-serial", f"file:{work}/serial.log", "-no-reboot",
            "-drive", f"file={disk},format=qcow2,if=virtio", "-drive",
            f"file={seed},format=raw,if=virtio,readonly=on",
            "-netdev", f"user,id=nic,restrict=on,ipv6=off,hostfwd=tcp:127.0.0.1:{port}-:22",
            "-device", "virtio-net-pci,netdev=nic,romfile="]


@contextmanager
def boot(disk, seed, work, *, preparing=False):
    if not status()["kvm"]:
        raise RuntimeError("A usable /dev/kvm is required for this guest lane")
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    argv, env = command("qemu-system-x86_64", *qemu_args(disk, seed, port, work))
    with (work / "qemu.log").open("wb") as log:
        process = subprocess.Popen(argv, env=env, stderr=log, stdout=log)
    session = Session(work, port, process, preparing)
    try:
        for _ in range(70):
            if process.poll() is not None:
                raise RuntimeError((work / "qemu.log").read_text(errors="replace")[-700:] or "Guest exited at boot")
            if session.ssh("true", timeout=8, check=False).returncode == 0:
                break
            time.sleep(1)
        else:
            serial = (work / "serial.log").read_text(errors="replace")
            raise RuntimeError("Guest SSH unavailable. " + serial[-500:])
        yield session
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def prepare(image):
    cache = cache_dir()
    with (cache / "prepare.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (cache / BASE).is_file():
            return
        key = cache / "control_key"
        if not key.is_file():
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "happy-bot-guest-control", "-f", key], check=True)
        with tempfile.TemporaryDirectory(prefix="prepare-", dir=cache) as tmp:
            work = Path(tmp)
            disk, seed = work / "base.qcow2", work / "seed"
            # Convert to a standalone disk so the cached upstream image can be removed independently.
            qimg("convert", "-O", "qcow2", image, disk)
            qimg("resize", disk, "18G")
            make_seed(seed, Path(str(key) + ".pub").read_text(), work)
            (cache / "known_hosts").unlink(missing_ok=True)
            with boot(disk, seed, work, preparing=True) as vm:
                vm.ssh("getent passwd tester")
                with vm.reverse(9443, MIRROR, 443):
                    setup = (ROOT / "scripts/assistant_guest_setup.sh").read_bytes()
                    result = vm.ssh("bash -se", input=setup, timeout=2400, check=False)
                    if result.returncode:
                        raise RuntimeError("Guest preparation failed: " + (result.stdout + result.stderr)[-2200:].decode(errors="replace"))
                vm.ssh("systemctl poweroff", check=False)
                vm.process.wait(timeout=90)
            seed.replace(cache / "seed")
            disk.replace(cache / BASE)


@contextmanager
def disposable():
    cache = cache_dir()
    if not (cache / BASE).is_file():
        raise RuntimeError("Disposable guest is not prepared. Run scripts/assistant_guest.py prepare.")
    with tempfile.TemporaryDirectory(prefix="case-", dir=cache) as tmp:
        work = Path(tmp)
        disk = work / "case.qcow2"
        qimg("create", "-f", "qcow2", "-F", "qcow2", "-b", cache / BASE, disk)
        with boot(disk, cache / "seed", work) as vm:
            vm.ssh("mkdir -p /opt/happy-bot && tar -xzf - -C /opt/happy-bot", input=checkout())
            fixture = (ROOT / "scripts/assistant_guest_packages.sh").read_bytes()
            vm.ssh("bash -se", input=fixture)
            yield vm


def smoke():
    from . import guest
    with disposable() as vm, socket.socket() as host_probe:
        # Use a private synthetic listener to verify the guest cannot reach arbitrary host loopback ports.
        host_probe.bind(("127.0.0.1", 0))
        host_probe.listen()
        port = host_probe.getsockname()[1]
        attempted = vm.ssh("python -c \"import socket; socket.create_connection(('10.0.2.2', "
                           + str(port) + "), timeout=2).close()\"", timeout=6, check=False)
        if attempted.returncode == 0:
            raise RuntimeError("Guest unexpectedly reached the private host test listener")
        before = guest._snapshot(vm)
        vm.ssh("runuser -u tester -- sudo -n pacman -S --noconfirm happybot-orbit")
        installed = guest._snapshot(vm)
        vm.ssh("runuser -u tester -- sudo -n pacman --noconfirm -R happybot-orbit")
        removed = guest._snapshot(vm)
        if before != removed or installed[0].get(guest.TARGET) != guest.VERSION or installed[1][guest.TARGET] != {
                "exists": True, "output": guest.TARGET + "-v1", "registered": True, "launcher_output": guest.TARGET + "-v1"}:
            raise RuntimeError("Guest package database, executable or XDG launcher failed its smoke check")
        desktop = vm.ssh("pacman -Q plasma-workspace konsole").stdout.decode().splitlines()
        return {"desktop": desktop, "installed": installed[1][guest.TARGET], "removed": removed[1][guest.TARGET],
                "package_database_restored": before[0] == removed[0], "unforwarded_host_listener": "unreachable",
                "overlay": "discarded"}
