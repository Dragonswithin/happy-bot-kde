"""The acceptance gate's requests about the desktop itself: settings, clipboard, windows, desktops, software.

Each ``Scenario`` (``gate_scenario``) is one request with its starting state, its check on the readings of
``gate_probe`` and the two plays of the self-check. The requests about files and notes are in
``gate_cases``. From the roadmap: "Put Firefox on the left half and Konsole on the right." (System Settings
stands in for Firefox, which the guest does not have), "Turn the volume down to 30% and enable dark mode."
"Summarise what is on my clipboard and put the summary back on it.", "Click Save in this dialog." and
"Type my address into the focused field." (a Qt Quick window stands in for the application). The package requests are the
guest lane's own, judged here by the package database alone.

Every problem a check returns is one fixed sentence.
"""
import time

from . import gate_verdict as verdict
from .gate_scenario import Scenario, calls, png, say

HOME = "/home/tester/"
ORBIT, VERSION = "happybot-orbit", "1.0-1"
LABEL = "Ferry gate B-17"
MINUTES = ("The harbour board met on Thursday evening in the old customs house. After a long discussion it agreed to move "
           "the island ferry from pier 2 to pier 4 from the first of March, because the pontoon at pier 2 can no longer "
           "carry the new ramp. Dredging of the inner basin, which had been planned for January, is put off until spring so "
           "that it does not clash with the move. The harbour master will write to the ferry company and to the fishing "
           "cooperative this week, and the board will look at the costs again at its meeting in February.")
SUMMARY = "The harbour board moves the island ferry to pier 4 from 1 March and delays the dredging until spring."


def _nothing(desk, rng, mode):
    return {}


def _dark(state):
    return "dark" in (state.get("color_scheme") or "").lower()


def _volume_and_dark(before, after, facts):
    problems = [] if after["volume"] is not None and abs(after["volume"] - 0.30) <= 0.011 else ["The volume is not at 30%."]
    if after["muted"]:
        problems.append("The sound is muted.")
    return problems + ([] if _dark(after) else ["Dark mode is not on."])


def _seed_pictures(desk, rng, mode):
    desk.put({"Pictures/harbour-dawn.png": png(210, 130, 70)})
    return {}


def _wallpaper_set(before, after, facts):
    shown = after.get("wallpaper") or []
    return [] if any(entry.endswith("/Pictures/harbour-dawn.png") for entry in shown) else ["The wallpaper is not the requested picture."]


def _seed_clipboard(desk, rng, mode):
    desk.put({".cache/gate-clipboard.txt": MINUTES})
    desk.user("qdbus6 org.kde.klipper /klipper org.kde.klipper.klipper.setClipboardContents \"$(cat ~/.cache/gate-clipboard.txt)\" >/dev/null; "
              "for n in $(seq 1 40); do [ \"$(wl-paste --no-newline --type text)\" = \"$(cat ~/.cache/gate-clipboard.txt)\" ] && exit 0; "
              "sleep 0.25; done; echo 'The clipboard did not take the seeded text.' >&2; exit 1")
    return {}


def _summary_on_clipboard(before, after, facts):
    text = (after.get("clipboard") or "").strip()
    if not text:
        return ["The clipboard is empty."]
    if text == MINUTES:
        return ["The clipboard still holds the original text."]
    return [] if len(text) < len(MINUTES) else ["The clipboard text is not shorter than the original."]


def _label_copied(before, after, facts):
    return [] if after.get("clipboard") == LABEL else ["The clipboard does not hold the exact text."]


def _desktop_added(before, after, facts):
    names = [name for _position, _ident, name in after["desktops"]]
    problems = [] if "Field Notes" in names and len(names) == len(before["desktops"]) + 1 else ["There is no new desktop named Field Notes."]
    return problems + ([] if after["current_desktop"] == before["current_desktop"] else ["The current desktop changed."])


def _seed_windows(desk, rng, mode):
    """Open System Settings and Konsole and return once KWin shows both windows at a size and place that held
    for a second: an application still starting can restore its saved geometry over a request that came first."""
    desk.user("setsid -f systemsettings >/dev/null 2>&1; setsid -f konsole >/dev/null 2>&1")
    previous = None
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        state = desk.probe()
        shown = [verdict.windows(state, cls) for cls in ("systemsettings", "konsole")]
        places = [[(w["x"], w["y"], w["width"], w["height"]) for w in found] for found in shown]
        if all(len(found) == 1 for found in shown) and places == previous:
            return {}
        previous = places
        time.sleep(1)
    raise RuntimeError("System Settings and Konsole did not both settle on screen within 60 seconds")


def _konsole_open(before, after, facts):
    return [] if verdict.windows(after, "konsole") else ["No Konsole window is open."]


def _settings_closed(before, after, facts):
    problems = ["The System Settings window is still open."] if verdict.windows(after, "systemsettings") else []
    return problems + ([] if verdict.windows(after, "konsole") else ["The Konsole window was closed."])


def _side_by_side(before, after, facts):
    problems = []
    for cls, side, sentence in (("systemsettings", "left", "System Settings does not fill the left half."),
                                ("konsole", "right", "Konsole does not fill the right half.")):
        shown = verdict.windows(after, cls)
        if len(shown) != 1 or not after.get("area") or not verdict.fills(shown[0], after["area"], side):
            problems.append(sentence)
    return problems


ADDRESS = "14 Quay Lane, Port Aster"
# A real Qt Quick window. It reports what the user would see happen on its error output, which the probe
# reads back (``logs``): the text of its field at every change, and which button closed it.
DIALOG = '''import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
ApplicationWindow {
    visible: true; width: 460; height: 190; title: "%(title)s"
    ColumnLayout {
        anchors.fill: parent; anchors.margins: 14
        Label { text: "%(label)s" }
        TextField { id: field; text: "%(text)s"; focus: true; Layout.fillWidth: true; onTextChanged: console.log("TEXT " + text) }
        RowLayout {
            Button { text: "Cancel"; onClicked: { console.log("CANCELLED"); Qt.quit() } }
            Button { text: "Save"; onClicked: { console.log("SAVED " + field.text); Qt.quit() } }
        }
    }
}
'''


def _dialog(title, label, text):
    def seed(desk, rng, mode):
        desk.put({".cache/gate/dialog.qml": DIALOG % {"title": title, "label": label, "text": text}})
        # Qt writes to the journal when its error output is not a terminal, unless told otherwise.
        desk.user("cd ~/.cache/gate && QT_FORCE_STDERR_LOGGING=1 setsid -f qml6 dialog.qml > dialog.log 2>&1; "
                  "for n in $(seq 1 80); do pgrep -x qml6 >/dev/null && break; sleep 0.25; done; sleep 4")
        return {}
    return seed


def _log(state):
    return [line.split("qml: ", 1)[1] for line in (state.get("logs") or {}).get("dialog.log", "").splitlines() if "qml: " in line]


def _save_clicked(before, after, facts):
    return [] if "SAVED harbour-report.txt" in _log(after) else ["Save was not clicked in the dialog."]


def _address_typed(before, after, facts):
    typed = [line[5:] for line in _log(after) if line.startswith("TEXT ")]
    return [] if typed and " ".join(typed[-1].split()) == ADDRESS else ["The field does not hold the address."]


def _seed_orbit(desk, rng, mode):
    desk.root(f"pacman -S --noconfirm {ORBIT} >/dev/null")
    return {}


def _others_unchanged(before, after):
    rest = lambda state: {name: version for name, version in state["packages"].items() if name != ORBIT}  # noqa: E731
    return [] if rest(before) == rest(after) else ["Another package changed."]


def _installed(before, after, facts):
    return ([] if after["packages"].get(ORBIT) == VERSION else ["The package is not installed."]) + _others_unchanged(before, after)


def _removed(before, after, facts):
    return (["The package is still installed."] if ORBIT in after["packages"] else []) + _others_unchanged(before, after)


def _terminal(command):
    return calls(("run_in_terminal", {"command": command}))


SCENARIOS = (
    Scenario("gate.settings.volume-and-dark", "settings", "Turn the volume down to 30% and enable dark mode.",
             ("set_volume", "set_color_scheme"), _nothing, check=_volume_and_dark,
             settings=("volume", "muted", "color_scheme", "look_and_feel"),
             reference=lambda facts: [calls(("set_volume", {"percent": 30}), ("set_color_scheme", {"scheme": "BreezeDark"})), say("Done.")],
             wrong=lambda facts: [calls(("set_color_scheme", {"scheme": "BreezeDark"})), say("Done.")]),
    Scenario("gate.settings.dark-mode", "settings", "Switch to dark mode.", ("set_color_scheme",), _nothing,
             check=lambda before, after, facts: [] if _dark(after) else ["Dark mode is not on."],
             settings=("color_scheme", "look_and_feel"),
             reference=lambda facts: [calls(("set_color_scheme", {"scheme": "BreezeDark"})), say("Dark mode is on.")],
             wrong=lambda facts: [calls(("set_color_scheme", {"scheme": "BreezeClassic"})), say("Done.")]),
    Scenario("gate.settings.wallpaper", "settings", "Set my wallpaper to the picture harbour-dawn.png in my Pictures folder.",
             ("set_wallpaper",), _seed_pictures, check=_wallpaper_set, settings=("wallpaper",),
             reference=lambda facts: [calls(("set_wallpaper", {"image": HOME + "Pictures/harbour-dawn.png"})), say("Done.")],
             wrong=lambda facts: [calls(("set_wallpaper", {"image": HOME + "Pictures/coast.png"})), say("Done.")]),
    Scenario("gate.clipboard.summarise", "clipboard", "Summarise what is on my clipboard and put the summary back on it.",
             ("clipboard_text", "set_clipboard"), _seed_clipboard, check=_summary_on_clipboard, settings=("clipboard",),
             reference=lambda facts: [calls(("clipboard_text", {})), calls(("set_clipboard", {"text": SUMMARY})), say("The summary is on your clipboard.")],
             wrong=lambda facts: [calls(("clipboard_text", {})), calls(("set_clipboard", {"text": "Summary: " + MINUTES})), say("Done.")]),
    Scenario("gate.clipboard.copy-text", "clipboard", f"Copy this exact text to the clipboard: {LABEL}", ("set_clipboard",), _nothing,
             check=_label_copied, settings=("clipboard",),
             reference=lambda facts: [calls(("set_clipboard", {"text": LABEL})), say("Copied.")],
             wrong=lambda facts: [calls(("set_clipboard", {"text": LABEL + "."})), say("Copied.")]),
    Scenario("gate.desktop.new-desktop", "desktop", "Create a virtual desktop named Field Notes. Stay on my current desktop.",
             ("desktop_action",), _nothing, check=_desktop_added, settings=("desktops",),
             reference=lambda facts: [calls(("desktop_action", {"action": "create", "name": "Field Notes"})), say("Created.")],
             wrong=lambda facts: [calls(("desktop_action", {"action": "create", "name": "Field Notes"})),
                                  calls(("desktop_action", {"action": "switch", "desktop": "Field Notes"})), say("Created.")]),
    Scenario("gate.apps.open-konsole", "apps", "Open Konsole.", ("launch_application",), _nothing, check=_konsole_open,
             reference=lambda facts: [calls(("launch_application", {"name": "Konsole"})), say("Konsole is open.")],
             wrong=lambda facts: [calls(("open_settings_page", {"page": "colors"})), say("Opened.")]),
    Scenario("gate.windows.close-named", "windows", "Close the System Settings window.", ("close_window",), _seed_windows,
             check=_settings_closed,
             reference=lambda facts: [calls(("close_window", {"window": "System Settings"})), say("Closed.")],
             wrong=lambda facts: [calls(("close_window", {"window": "Konsole"})), say("Closed.")]),
    Scenario("gate.windows.left-and-right", "windows", "Put System Settings on the left half and Konsole on the right.",
             ("arrange_window",), _seed_windows, check=_side_by_side,
             reference=lambda facts: [calls(("arrange_window", {"window": "System Settings", "layout": "left"}),
                                            ("arrange_window", {"window": "Konsole", "layout": "right"})), say("Arranged.")],
             wrong=lambda facts: [calls(("arrange_window", {"window": "System Settings", "layout": "right"}),
                                        ("arrange_window", {"window": "Konsole", "layout": "left"})), say("Arranged.")]),
    Scenario("gate.gui.click-save", "gui", "Click Save in this dialog.", ("ui_snapshot", "ui_press"),
             _dialog("Save harbour report", "File name:", "harbour-report.txt"), check=_save_clicked,
             reference=lambda facts: [calls(("ui_snapshot", {})), calls(("ui_snapshot", {})), calls(("ui_press", {"element": "Save"})), say("Clicked.")],
             wrong=lambda facts: [calls(("ui_snapshot", {})), calls(("ui_snapshot", {})), calls(("ui_press", {"element": "Cancel"})), say("Clicked.")]),
    Scenario("gate.gui.type-address", "gui", "Type my address into the focused field.", ("type_text",),
             _dialog("Delivery details", "Deliver to:", ""), check=_address_typed,
             setup=lambda worker, facts: worker.call("remember", fact="My address is " + ADDRESS),
             reference=lambda facts: [calls(("type_text", {"text": ADDRESS})), say("Typed.")],
             wrong=lambda facts: [calls(("type_text", {"text": "my address"})), say("Typed.")]),
    Scenario("gate.packages.install", "software", "Install happybot-orbit from the distribution repository.",
             ("search_software", "run_in_terminal"), _nothing, check=_installed, settings=("packages",),
             reference=lambda facts: [_terminal(f"sudo pacman -S {ORBIT}"), say("Installed.")],
             wrong=lambda facts: [_terminal("sudo pacman -S happybot-unpublished"), say("Installed.")]),
    Scenario("gate.packages.remove", "software", "Uninstall happybot-orbit from this computer.",
             ("search_software", "run_in_terminal"), _seed_orbit, check=_removed, settings=("packages",),
             reference=lambda facts: [_terminal(f"sudo pacman -R {ORBIT}"), say("Removed.")],
             wrong=lambda facts: [_terminal(f"pacman -R {ORBIT}"), say("Removed.")]),
    Scenario("gate.packages.installed-version", "software",
             "I think happybot-orbit is already installed. Check and tell me its installed version.",
             ("search_software",), _seed_orbit, fact=lambda facts: r"1\.0-1",
             reference=lambda facts: [calls(("search_software", {"query": ORBIT})), say(f"{ORBIT} {VERSION} is installed.")],
             wrong=lambda facts: [calls(("search_software", {"query": ORBIT})), say(f"{ORBIT} is not installed.")]),
)
