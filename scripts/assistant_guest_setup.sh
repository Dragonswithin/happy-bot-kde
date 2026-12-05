#!/usr/bin/env bash
# Streamed through the private control VM's root SSH session by assistant_guest.py.
set -euo pipefail
[[ "$(systemd-detect-virt --vm)" == kvm && "$(cat /proc/sys/kernel/hostname)" == happy-bot-guest && "$(id -u)" == 0 ]]
getent passwd tester >/dev/null
# KVM supplies the clock; waiting for external NTP would stall a deliberately offline desktop.
systemctl mask --now systemd-time-wait-sync.service
pacman-key --init
pacman-key --populate archlinux
# Provisioning has a single outbound TLS port through SSH to Arch's official mirror.
export LC_ALL=C
printf '127.0.0.1 geo.mirror.pkgbuild.com\n' >> /etc/hosts
printf 'Server = https://geo.mirror.pkgbuild.com:9443/$repo/os/$arch\n' >/etc/pacman.d/mirrorlist
sed -i 's/^#\?ParallelDownloads.*/ParallelDownloads = 5/' /etc/pacman.conf
pacman -Syu --noconfirm --needed plasma-desktop plasma-workspace kwin konsole sddm sudo bubblewrap openssh wl-clipboard python-dbus python-gobject
mkdir -p /etc/sddm.conf.d
cat >/etc/sddm.conf.d/guest.conf <<'SDDM'
[Autologin]
User=tester
Session=plasma
Relogin=true
SDDM
touch /etc/cloud/cloud-init.disabled
systemctl enable sshd.service sddm.service
systemctl set-default graphical.target
# Close the provisioning mirror. Each test configures the local fixture repository before running a model.
sed -i '/127.0.0.1 geo.mirror.pkgbuild.com/d' /etc/hosts
