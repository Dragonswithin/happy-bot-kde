# Disposable Plasma guest checks

The guest lane sends a real chat through Happy Bot's normal daemon, runs approved actions in a Plasma session and checks the resulting machine state from a separate control session. Each task and wording variant starts with its own copy-on-write disk. A user declining an install, a missing package and an already installed program all have different expected outcomes.

## Prepare a machine once

Use an x86-64 Linux machine with access to KVM, at least 4 GiB of free memory for the guest, SSH, GnuPG, mtools, dosfstools, Git and Python. Allow about 10 GiB of free disk. The guest uses QEMU's user networking backend. Existing QEMU installations need the x86 system emulator, BIOS and VGA firmware, and qemu-img.

On an Arch-compatible host missing QEMU, extract the signed official packages into the user cache. This uses the existing distribution keyring and requires bsdtar.

```sh
python scripts/assistant_guest.py bootstrap-qemu
```

Build the base image and verify a fresh boot.

```sh
python scripts/assistant_guest.py prepare
python scripts/assistant_guest.py status
python scripts/assistant_guest.py smoke
```

Preparation downloads the current official Arch cloud image, verifies its detached signature with the Arch Boxes CI key, then boots KVM and installs Plasma and Konsole. On each test boot the controller creates the synthetic package repository from the checkout. Upstream image downloads and the CI key are published by [Arch Boxes](https://gitlab.archlinux.org/archlinux/arch-boxes) and the [Arch image mirror](https://geo.mirror.pkgbuild.com/images/latest/).

The default cache is `$XDG_CACHE_HOME/happy-bot-assistant-guest`, falling back to `~/.cache/happy-bot-assistant-guest`. Set `HAPPY_BOT_GUEST_CACHE` to select a different private directory. The cache contains the base image, seed and a unique private SSH control key. Preparation reuses the completed base. Use a new cache directory when intentionally rebuilding a different guest version. The model comes from Happy Bot's configured, advertised local models on the host.

Run the install and removal checks through the acceptance runner. Choose an installed local model by its Happy Bot name, or use its configured routing order.

```sh
python scripts/test_assistant.py quick --model @routed --case guest.packages.install --case guest.packages.remove --variant clear
```

## What a passing software test establishes

The guest repository contains two tiny native pacman packages. The sentinel starts installed. Orbit starts available or already installed according to the request. On an approved install or uninstall the real tool opens Konsole and runs the guest's package manager. The harness can accept pacman's ordinary confirmation in the guest window. The test user has passwordless privilege only for enumerated fixture package commands. The denial scenarios send a real rejection through the daemon's approval endpoint. Outside the requested action the scenario user allows a shell command only when it reads and changes nothing (`tests/live_assistant/guest_reads.py`), as a person asked "may I run this?" would, and declines everything else.

The host takes an inventory of the guest's whole package database before and after a turn and runs each installed fixture's executable as the unprivileged desktop user. An independent GIO probe looks up its desktop application ID, launches the registered entry and checks a fresh launch receipt. A successful terminal action, expected package version, executable output and preservation of other packages are required for a pass. Negative cases also grade the final chat response. The guest uses pacman. Other distributions' package managers and Shelly need their own fixtures.

## Isolation and checkout

Every boot uses restricted QEMU user networking, with only a random loopback port forwarded to guest SSH. Preparation forwards one port from guest loopback to the official Arch mirror for signed distro packages. Before any model acts, the guest package manager is pointed exclusively at the synthetic package repository. During a test the sole reverse forward ends at the suite's model-specific inference relay. Model discovery, engine credentials and the host SSH key stay on the host. The VM receives no host filesystem mount, desktop bus, browser session, clipboard, SSH agent, device passthrough or real account credentials. The emulated keyboard is available only to the local VM controller. QEMU documents its network controls in the [system invocation reference](https://www.qemu.org/docs/master/system/invocation.html).

At each boot, the host copies application sources and test workers from the current checkout into the transient disk. This includes in-progress Python source changes. Every case starts a new daemon, conversation and isolated desktop user session. Stopping the runner discards its transient disk through normal cleanup. An abrupt host shutdown may leave a private `case-*` directory in the cache. Runtime benchmark results are written by the top-level acceptance runner.
