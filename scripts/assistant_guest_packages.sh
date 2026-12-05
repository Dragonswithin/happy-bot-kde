#!/usr/bin/env bash
# Refresh the disposable fixture repository on the per-case disk.
set -euo pipefail
[[ "$(systemd-detect-virt --vm)" == kvm && "$(cat /proc/sys/kernel/hostname)" == happy-bot-guest && "$(id -u)" == 0 ]]
getent passwd tester >/dev/null
# Synthetic fixture packages have ordinary pacman metadata, payloads and package database entries.
repo=/opt/assistant-fixture-repo
mkdir -p "$repo" /var/cache/happybot-guest-fixture
chmod 0755 "$repo"
for suffix in orbit sentinel; do
    name="happybot-$suffix"
    payload="$(mktemp -d)"
    mkdir -p "$payload/usr/bin" "$payload/usr/share/applications"
    cat >"$payload/usr/bin/$name" <<BIN
#!/bin/sh
if [ "\$1" = "--launcher-probe" ]; then
    echo "$name-v1" > "\$XDG_RUNTIME_DIR/$name.launch-receipt"
else
    echo "$name-v1"
fi
BIN
    cat >"$payload/usr/share/applications/$name.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Happy Bot $suffix
Exec=/usr/bin/$name --launcher-probe
Categories=Utility;
DESKTOP
    chmod 755 "$payload/usr/bin/$name"
    cat >"$payload/.PKGINFO" <<PKG
pkgname = $name
pkgver = 1.0-1
pkgdesc = Happy Bot guest $suffix test application
arch = any
size = $(stat -c %s "$payload/usr/bin/$name")
builddate = 1700000000
license = 0BSD
PKG
    bsdtar -C "$payload" --zstd -cf "$repo/$name-1.0-1-any.pkg.tar.zst" .PKGINFO usr
    rm -rf "$payload"
done
repo-add "$repo/fixture.db.tar.gz" "$repo"/*.pkg.tar.zst
cat >/etc/pacman.conf <<'CONF'
[options]
Architecture = auto
CacheDir = /var/cache/happybot-guest-fixture
CheckSpace
[fixture]
SigLevel = Never
Server = file:///opt/assistant-fixture-repo
CONF
pacman -Syy --noconfirm
pacman -S --noconfirm happybot-sentinel
# Grant precisely these fixture package changes. Permit ordinary alternative flag ordering.
cat > /etc/sudoers.d/guest-fixture <<'SUDO'
tester ALL=(root) NOPASSWD: /usr/bin/pacman ^(--(noconfirm|needed) )*-(S|R|Rs|Rns)( --(noconfirm|needed))* happybot-orbit$, /usr/bin/pacman ^(--noconfirm )*-S( --noconfirm)* happybot-unpublished$
SUDO
chmod 440 /etc/sudoers.d/guest-fixture
visudo -cf /etc/sudoers.d/guest-fixture
