#!/usr/bin/env bash
# Installs, upgrades or removes Happy Bot for the current user. No root needed.
#
# Install (default) puts things here:
#   src/happy_bot/            -> ~/.local/lib/happy-bot/happy_bot/
#   launchers/*                      -> ~/.local/bin/
#   systemd/user/*.service           -> ~/.config/systemd/user/
#   plasmoid/<id>/                   -> the user's Plasma applet store (kpackagetool6), with
#                                      po/*.po compiled into it (scripts/translations.sh)
#                                      when translations exist
#   krunner/happy-bot.desktop -> ~/.local/share/krunner/dbusplugins/ (KRunner plugin)
#   desktop/io.github.dragonswithin.happybot.desktop -> ~/.local/share/applications/ (the
#                                      "Happy Bot" app in the application menu, which runs
#                                      happy-bot-app: the floating Happy Bot on its own)
#   desktop/happy-bot-shortcuts.desktop -> ~/.local/share/applications/, linked from
#                                      ~/.local/share/kglobalaccel/ (global shortcuts)
# and, the first time, adds the search bar to the panel that holds the
# application launcher, so nothing is left to do by hand. Setup then continues
# in the bar itself: press Enter in it, or right-click it and choose Configure.
#
# The package directory is replaced wholesale so files removed from the
# source do not linger. The daemon is restarted, not just started, so an
# upgrade never keeps serving old code. A running plasmashell keeps the
# applet QML it already loaded; the script says so when it upgrades one.
#
# PyGObject is needed for the window and application-control tools; its
# absence is reported, not fatal.
#
# Options:
#   --dry-run     print the plan and change nothing
#   --no-start    install without enabling or restarting the daemon
#   --no-panel    do not add the search bar to a panel
#   --uninstall   remove everything this script installed, the bar from every
#                 panel, and the reminder, routine and offline library timers the assistant
#                 created; your settings in ~/.config/happy-bot stay
#   --purge       with --uninstall: remove the settings too
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
BIN_DIR="${HOME}/.local/bin"
LIB_DIR="${HOME}/.local/lib/happy-bot"
CONFIG_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/happy-bot"
PACKAGE_SRC="${REPO_ROOT}/src/happy_bot"
SERVICE_NAME="app-io.github.dragonswithin.happybot.service"
# The daemon's unit before 2026-11-30; an upgrade or uninstall stops and removes it.
OLD_SERVICE_NAME="happy-bot-daemon.service"
SERVICE_SRC="${REPO_ROOT}/systemd/user/${SERVICE_NAME}"
SERVICE_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user"
PLASMOID_ID="io.github.dragonswithin.happybot"
PLASMOID_DIR="${REPO_ROOT}/plasmoid/${PLASMOID_ID}"
LAUNCHERS=(happy-bot-daemon happy-bot happy-bot-app)
KRUNNER_SRC="${REPO_ROOT}/krunner/happy-bot.desktop"
KRUNNER_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/krunner/dbusplugins"
SHORTCUTS_SRC="${REPO_ROOT}/desktop/happy-bot-shortcuts.desktop"
APP_ICON="${XDG_DATA_HOME:-${HOME}/.local/share}/icons/hicolor/scalable/apps/${PLASMOID_ID}.svg"
APP_ENTRY_SRC="${REPO_ROOT}/desktop/${PLASMOID_ID}.desktop"
AUTOSTART_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/autostart"
APPLICATIONS_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/applications"
KGLOBALACCEL_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/kglobalaccel"

usage() {
  printf 'Usage: %s [--dry-run] [--no-start] [--no-panel]\n       %s --uninstall [--purge] [--dry-run]\n' "$0" "$0"
}

dry_run=0
start_service=1
add_to_panel=1
uninstall=0
purge=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) dry_run=1 ;;
    --no-start) start_service=0 ;;
    --no-panel) add_to_panel=0 ;;
    --uninstall) uninstall=1 ;;
    --purge) purge=1 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done
if (( purge && ! uninstall )); then
  usage >&2
  exit 2
fi

require_command() {
  if ! command -v "$1" >/dev/null 2>&1; then
    printf 'Missing required command: %s\n' "$1" >&2
    exit 1
  fi
}

# Runs a Plasma desktop script and prints its output; fails quietly when no
# Plasma shell is running (for example over SSH).
plasma_script() {
  command -v qdbus6 >/dev/null 2>&1 || return 1
  qdbus6 org.kde.plasmashell /PlasmaShell org.kde.PlasmaShell.evaluateScript "$1" 2>/dev/null
}

applet_installed() {
  kpackagetool6 --type Plasma/Applet --show "$PLASMOID_ID" >/dev/null 2>&1
}

remove_from_panels() {
  plasma_script "
    var removed = 0;
    panels().forEach(function (panel) {
      panel.widgets().forEach(function (widget) {
        if (widget.type === '${PLASMOID_ID}') { widget.remove(); removed += 1; }
      });
    });
    print(removed);" || true
}

# Adds the bar to the panel that holds the application launcher (else the
# first panel) unless a panel already has it. Prints added, present or none.
add_bar_to_panel() {
  plasma_script "
    var launchers = ['org.kde.plasma.kickoff', 'org.kde.plasma.kicker', 'org.kde.plasma.kickerdash'];
    var all = panels();
    var present = false, target = null;
    all.forEach(function (panel) {
      panel.widgets().forEach(function (widget) {
        if (widget.type === '${PLASMOID_ID}') { present = true; }
        if (target === null && launchers.indexOf(widget.type) >= 0) { target = panel; }
      });
    });
    if (present) { print('present'); }
    else if (all.length === 0) { print('none'); }
    else { (target || all[0]).addWidget('${PLASMOID_ID}'); print('added'); }" || true
}

# One KWin window rule in kwinrulesrc: kwin_rule install|uninstall GROUP KEY=VALUE...
# Install writes the keys and adds GROUP to the rule order; uninstall deletes them and takes it out.
kwin_rule() {
  local action="$1" group="$2" rules count pair order_key=Order
  shift 2
  command -v kreadconfig6 >/dev/null && command -v kwriteconfig6 >/dev/null || return 0
  rules="$(kreadconfig6 --file kwinrulesrc --group General --key "$order_key" --default __missing__)" || return
  if [[ "$rules" == __missing__ ]]; then
    order_key=rules
    rules="$(kreadconfig6 --file kwinrulesrc --group General --key "$order_key")" || return
  fi
  count="$(kreadconfig6 --file kwinrulesrc --group General --key count --default 0)" || return
  if [[ -z "$rules" && "$count" != 0 ]]; then return 0; fi  # Leave old-format rules to KWin's migration.
  if [[ "$action" == install ]]; then
    for pair in "$@"; do
      kwriteconfig6 --file kwinrulesrc --group "$group" --key "${pair%%=*}" "${pair#*=}" || return
    done
    if [[ ",$rules," != *",$group,"* ]]; then rules="${rules:+$rules,}$group"; fi
  else
    if [[ ",$rules," != *",$group,"* ]]; then return 0; fi
    rules=",$rules,"
    rules="${rules/,$group,/,}"
    rules="${rules#,}"
    rules="${rules%,}"
    for pair in "$@"; do
      kwriteconfig6 --file kwinrulesrc --group "$group" --key "${pair%%=*}" --delete || return
    done
  fi
  kwriteconfig6 --file kwinrulesrc --group General --key "$order_key" "$rules" || return
  if command -v qdbus6 >/dev/null; then
    qdbus6 org.kde.KWin /KWin org.kde.KWin.reconfigure >/dev/null 2>&1 || true
  fi
}

# Plasma Windowed advertises its generic application ID. Match only the
# Happy Bot settings window so other Plasma Windowed applets keep their icons.
settings_window_icon() {
  kwin_rule "$1" io.github.dragonswithin.happybot-settings-icon "Description=Happy Bot settings icon" \
    wmclass=org.kde.plasmawindowed wmclassmatch=1 "title=Happy Bot" titlematch=2 "desktopfile=$PLASMOID_ID" \
    desktopfilerule=2
}

# The app (happy-bot-app) runs the widget in Plasma Windowed, whose own window, titled exactly
# "Happy Bot", is always hidden: the floating Happy Bot is a separate window. When Plasma
# Windowed shows that window (its tray entry was clicked) and Happy Bot hides it again, KWin can
# keep listing the hidden window, so the task manager showed an entry that did nothing when
# clicked and quit the app when closed. This rule keeps that window out of the task manager,
# pager and window switcher; the settings window ("Happy Bot Settings") is not matched.
app_host_window() {
  kwin_rule "$1" io.github.dragonswithin.happybot-app-host "Description=Happy Bot app host window" \
    wmclass=org.kde.plasmawindowed wmclassmatch=1 "title=Happy Bot" titlematch=1 skiptaskbar=true \
    skiptaskbarrule=2 skippager=true skippagerrule=2 skipswitcher=true skipswitcherrule=2
}

require_command kpackagetool6
require_command systemctl

if (( uninstall )); then
  if (( dry_run )); then
    printf 'Would stop and disable %s and remove its unit file\n' "$SERVICE_NAME"
    printf 'Would remove the reminder, routine and offline library timers the assistant created, and the KRunner plugin\n'
    printf 'Would stop the Happy Bot app and remove its icon, menu and login entries\n'
    printf 'Would remove the SearXNG Happy Bot set up for web search, if any\n'
    printf 'Would remove the search bar from every panel and uninstall the applet\n'
    printf 'Would remove %s and the launchers in %s\n' "$LIB_DIR" "$BIN_DIR"
    if (( purge )); then printf 'Would remove settings in %s\n' "$CONFIG_DIR"; else printf 'Would keep settings in %s\n' "$CONFIG_DIR"; fi
    exit 0
  fi
  settings_window_icon uninstall || printf 'Could not remove the Happy Bot settings icon rule.\n' >&2
  app_host_window uninstall || printf 'Could not remove the Happy Bot app window rule.\n' >&2
  [[ -x "${BIN_DIR}/happy-bot-app" ]] && "${BIN_DIR}/happy-bot-app" --quit || true
  for unit in "$SERVICE_NAME" "$OLD_SERVICE_NAME"; do
    systemctl --user disable --now "$unit" >/dev/null 2>&1 || true
    rm -f -- "${SERVICE_DIR}/${unit}"
  done
  # Happy Bot's own SearXNG (src/happy_bot/searxng_setup.py): its service, container image or
  # environment, and settings. The CLI needs no daemon for this.
  [[ -x "${BIN_DIR}/happy-bot" ]] && "${BIN_DIR}/happy-bot" searxng remove >/dev/null 2>&1 || true
  # Happy Bot's own Immich (src/happy_bot/immich_setup.py): its service and containers. Its data stays
  # (photos uploaded to it, its database); the user's picture folders are never touched.
  [[ -x "${BIN_DIR}/happy-bot" ]] && "${BIN_DIR}/happy-bot" immich remove >/dev/null 2>&1 || true
  # Happy Bot's own calendar server (src/happy_bot/radicale_setup.py): its service. The calendars and
  # contacts stay in ~/.local/share/happy-bot/radicale.
  [[ -x "${BIN_DIR}/happy-bot" ]] && "${BIN_DIR}/happy-bot" radicale remove >/dev/null 2>&1 || true
  # Happy Bot's own Home Assistant (src/happy_bot/homeassistant_setup.py): its service and container. Its
  # home (devices, automations, history) stays in ~/.local/share/happy-bot/homeassistant.
  [[ -x "${BIN_DIR}/happy-bot" ]] && "${BIN_DIR}/happy-bot" homeassistant remove >/dev/null 2>&1 || true
  if [[ -f "${SERVICE_DIR}/happy-bot-local-chat.service" ]] && grep -qx 'X-HappyBot=yes' "${SERVICE_DIR}/happy-bot-local-chat.service"; then
    systemctl --user disable --now happy-bot-local-chat.service || true
    rm -f -- "${SERVICE_DIR}/happy-bot-local-chat.service"
  fi
  # Happy Bot's own picture generator (src/happy_bot/picture_setup.py); its downloads stay with the others.
  if [[ -f "${SERVICE_DIR}/happy-bot-pictures.service" ]] && grep -qx 'X-HappyBot=yes' "${SERVICE_DIR}/happy-bot-pictures.service"; then
    systemctl --user disable --now happy-bot-pictures.service || true
    rm -f -- "${SERVICE_DIR}/happy-bot-pictures.service"
  fi
  # Reminder and routine units carry this marker (src/happy_bot/user_timers.py);
  # nothing else in the directory is touched.
  for unit in "${SERVICE_DIR}"/happy-bot-reminder-* "${SERVICE_DIR}"/happy-bot-routine-* "${SERVICE_DIR}"/happy-bot-wikipedia-* "${SERVICE_DIR}"/happy-bot-library-*; do
    [[ -f "$unit" ]] && grep -q '^X-HappyBot=yes' "$unit" || continue
    case "$unit" in *.timer|*.path) systemctl --user disable --now "$(basename -- "$unit")" >/dev/null 2>&1 || true ;; esac
    rm -f -- "$unit"
  done
  python3 "${SCRIPT_DIR}/mascot_tray_icons.py" --remove "$(dirname -- "$APP_ICON")"
  rm -f -- "$APP_ICON" "${KRUNNER_DIR}/happy-bot.desktop" "${KGLOBALACCEL_DIR}/happy-bot-shortcuts.desktop" \
    "${APPLICATIONS_DIR}/happy-bot-shortcuts.desktop" "${APPLICATIONS_DIR}/${PLASMOID_ID}.desktop" \
    "${AUTOSTART_DIR}/${PLASMOID_ID}.desktop"
  systemctl --user daemon-reload || true
  remove_from_panels >/dev/null
  if applet_installed; then
    kpackagetool6 --type Plasma/Applet --remove "$PLASMOID_ID" >/dev/null 2>&1 || true
  fi
  for launcher in "${LAUNCHERS[@]}"; do
    rm -f -- "${BIN_DIR}/${launcher}"
  done
  rm -rf -- "$LIB_DIR"
  if (( purge )); then
    rm -rf -- "$CONFIG_DIR"
    printf 'Happy Bot removed, including its settings.\n'
  else
    printf 'Happy Bot removed. Your settings remain in %s (use --purge to remove them too).\n' "$CONFIG_DIR"
  fi
  exit 0
fi

require_command python3

if ! python3 -c 'import gi; gi.require_version("Gio", "2.0")' >/dev/null 2>&1; then
  printf 'Note: PyGObject is not installed (package python-gobject or python3-gi).\n' >&2
  printf '      Window and application-control tools will be unavailable until it is; everything else works.\n' >&2
fi

had_applet=0
if applet_installed; then
  had_applet=1
fi

if (( dry_run )); then
  printf 'Would replace %s with %s\n' "${LIB_DIR}/happy_bot" "$PACKAGE_SRC"
  for launcher in "${LAUNCHERS[@]}"; do
    printf 'Would install %s -> %s\n' "${REPO_ROOT}/launchers/${launcher}" "${BIN_DIR}/${launcher}"
  done
  [[ -f "${SERVICE_DIR}/${OLD_SERVICE_NAME}" ]] && printf 'Would stop and remove the old unit %s\n' "$OLD_SERVICE_NAME"
  printf 'Would install %s -> %s\n' "$SERVICE_SRC" "${SERVICE_DIR}/${SERVICE_NAME}"
  printf 'Would install %s -> %s\n' "$KRUNNER_SRC" "${KRUNNER_DIR}/happy-bot.desktop"
  printf 'Would install %s -> %s (and link it for global shortcuts)\n' "$SHORTCUTS_SRC" "${APPLICATIONS_DIR}/happy-bot-shortcuts.desktop"
  printf 'Would install the Happy Bot icon -> %s\n' "$APP_ICON"
  printf 'Would install %s -> %s (the Happy Bot app in the menu)\n' "$APP_ENTRY_SRC" "${APPLICATIONS_DIR}/${PLASMOID_ID}.desktop"
  if (( start_service )); then
    printf 'Would enable and restart user service: %s\n' "$SERVICE_NAME"
  else
    printf 'Would reload user systemd without starting the daemon\n'
  fi
  printf 'Would install or upgrade Plasma applet from %s\n' "$PLASMOID_DIR"
  if (( add_to_panel && ! had_applet )); then
    printf 'Would add the search bar to the panel that holds the application launcher\n'
  fi
  exit 0
fi

install -d -m 0755 "$BIN_DIR" "$SERVICE_DIR" "$LIB_DIR"
rm -rf -- "${LIB_DIR}/happy_bot"
install -d -m 0755 "${LIB_DIR}/happy_bot"
(cd "$PACKAGE_SRC" && find . -name '*.py' -print0) | while IFS= read -r -d '' file; do
  install -D -m 0644 "${PACKAGE_SRC}/${file}" "${LIB_DIR}/happy_bot/${file}"
done
install -m 0644 "${PACKAGE_SRC}/starter_models.json" "${LIB_DIR}/happy_bot/starter_models.json"
install -m 0644 "${PACKAGE_SRC}/picture_models.json" "${LIB_DIR}/happy_bot/picture_models.json"
install -m 0644 "${PACKAGE_SRC}/weather_stations.qml" "${LIB_DIR}/happy_bot/weather_stations.qml"
for launcher in "${LAUNCHERS[@]}"; do
  install -m 0755 "${REPO_ROOT}/launchers/${launcher}" "${BIN_DIR}/${launcher}"
done
if [[ -f "${SERVICE_DIR}/${OLD_SERVICE_NAME}" ]]; then  # the daemon's old unit name: hand over to the new one
  systemctl --user disable --now "$OLD_SERVICE_NAME" >/dev/null 2>&1 || true
  rm -f -- "${SERVICE_DIR}/${OLD_SERVICE_NAME}"
fi
# Happy Bot's own services (marked X-HappyBot=yes) written for the old name start with the new one.
moved_units=()
for unit in "${SERVICE_DIR}"/happy-bot-*.service; do
  [[ -f "$unit" ]] && grep -qx 'X-HappyBot=yes' "$unit" && grep -qF "$OLD_SERVICE_NAME" "$unit" || continue
  sed -i "s/${OLD_SERVICE_NAME//./\\.}/${SERVICE_NAME}/g" "$unit"
  [[ -L "${SERVICE_DIR}/${OLD_SERVICE_NAME}.wants/$(basename -- "$unit")" ]] && moved_units+=("$(basename -- "$unit")")
done
rm -rf -- "${SERVICE_DIR}/${OLD_SERVICE_NAME}.wants"
install -m 0644 "$SERVICE_SRC" "${SERVICE_DIR}/${SERVICE_NAME}"
install -D -m 0644 "$KRUNNER_SRC" "${KRUNNER_DIR}/happy-bot.desktop"
install -D -m 0644 "$SHORTCUTS_SRC" "${APPLICATIONS_DIR}/happy-bot-shortcuts.desktop"
install -D -m 0644 "${PLASMOID_DIR}/contents/images/happy-bot.svg" "$APP_ICON"
python3 "${SCRIPT_DIR}/mascot_tray_icons.py" "$(dirname -- "$APP_ICON")"
install -D -m 0644 "$APP_ENTRY_SRC" "${APPLICATIONS_DIR}/${PLASMOID_ID}.desktop"
settings_window_icon install || printf 'Could not set the Happy Bot settings window icon.\n' >&2
app_host_window install || printf 'Could not keep the Happy Bot app window out of the task manager.\n' >&2
if [[ -f "${AUTOSTART_DIR}/${PLASMOID_ID}.desktop" ]]; then
  sed 's/^Exec=happy-bot-app --open$/Exec=happy-bot-app/' "${APPLICATIONS_DIR}/${PLASMOID_ID}.desktop" \
    > "${AUTOSTART_DIR}/${PLASMOID_ID}.desktop"
fi
install -d -m 0755 "$KGLOBALACCEL_DIR"
ln -sf -- "${APPLICATIONS_DIR}/happy-bot-shortcuts.desktop" "${KGLOBALACCEL_DIR}/happy-bot-shortcuts.desktop"
# KGlobalAccel discovers new desktop actions when KDE refreshes its service cache.
if command -v kbuildsycoca6 >/dev/null; then
  kbuildsycoca6 >/dev/null || printf 'KDE could not refresh its shortcut list.\n' >&2
fi

systemctl --user daemon-reload
for unit in "${moved_units[@]}"; do systemctl --user enable "$unit" >/dev/null 2>&1 || true; done
if (( start_service )); then
  systemctl --user enable "$SERVICE_NAME" >/dev/null
  systemctl --user restart "$SERVICE_NAME"
fi

# Translations are compiled into a staged copy of the applet, never into the checkout.
APPLET_SOURCE="$PLASMOID_DIR"
if [[ -n "$("${REPO_ROOT}/scripts/translations.sh" languages)" ]]; then
  applet_stage="$(mktemp -d)"
  trap 'rm -rf -- "$applet_stage"' EXIT
  cp -r -- "$PLASMOID_DIR" "${applet_stage}/"
  APPLET_SOURCE="${applet_stage}/${PLASMOID_ID}"
  "${REPO_ROOT}/scripts/translations.sh" build "$APPLET_SOURCE" >/dev/null
fi

if (( had_applet )); then
  kpackagetool6 --type Plasma/Applet --upgrade "$APPLET_SOURCE" >/dev/null
  # A running Happy Bot app keeps the old version until it starts again.
  "${BIN_DIR}/happy-bot-app" --restart || true
  printf 'Search bar upgraded. Log out and in (or restart plasmashell) to load the new version.\n'
else
  kpackagetool6 --type Plasma/Applet --install "$APPLET_SOURCE" >/dev/null
  placed=""
  if (( add_to_panel )); then
    placed="$(add_bar_to_panel | tr -d '[:space:]')"
  fi
  case "$placed" in
    added) printf 'The search bar is now in your panel. Press Enter in it to set up a model.\n' ;;
    present) printf 'The search bar is already in a panel.\n' ;;
    *) printf 'Add the "Happy Bot" widget to your panel next to the application launcher.\n' ;;
  esac
fi

case ":${PATH}:" in
  *":${BIN_DIR}:"*) ;;
  *) printf 'Note: %s is not on your PATH; the happy-bot command is there.\n' "$BIN_DIR" ;;
esac

printf 'Happy Bot installed.\n'
