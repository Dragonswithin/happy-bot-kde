"""Reference traces check the fixture and grading code. These are not model evaluations.

Candidate gestures are supplied by hand, independently of the grade definitions. Each scenario must
have a path through the stock tool schemas and the fixture's real state machine to an acceptable
outcome. This catches unsatisfiable fixtures before spending GPU time on a local model. Where a scenario
accepts several routes, one of them reaching the outcome is enough here; that an accepted route passes
and a different request fails is tested per rule in test_live_catalog_equivalence.py.
"""

import copy
import itertools
import json
import sys
import unittest
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from live_assistant.catalog import cases, expectations
from live_assistant.profiles import World
from live_assistant.profiles_data import FILTERED, ROWS, SNAPSHOTS

# Comma-delimited alternatives for native operations taking one argument.
SINGLE = """
focus_window window Budget
find_window_with_text text invoice overdue
ui_snapshot window Export,Budget,Calendar Import
close_window window Scratchpad
remove_widget id 19
save_layout name Drafting
restore_layout name Focus
delete_layout name TravelDesk
take_screenshot area window
record_screen area region
add_autostart application Inkscape
remove_autostart entry Syncthing
launch_application name Inkscape
open_folder path /fixture/Scans
open_terminal folder /fixture/project
open_location location https://museum.example/exhibit,/fixture/Scans,/fixture/Out/budget.ods
set_brightness percent 33,27,29
set_power_profile profile power-saver
do_not_disturb minutes 35
set_keyboard_layout layout us
set_accent_color color #445566
set_color_scheme scheme BreezeDark
set_clipboard text hello harbor
cancel_reminder id r17
delete_routine name Lunch bell
add_note text Locker key is blue
complete_todo id t16
reopen_todo id t19
delete_todo id t20
delete_event id ev11
ring_phone device Alder Phone
switch_tab title Museum calendar
make_directory path /fixture/Out/Invoices
trash_path path /fixture/Inbox/obsolete.txt
restore_from_trash original_path /fixture/Art/lake.svg
open_office_file path /fixture/Out/budget.ods
stop_process process 7121
undo_change id ch17
remember fact My preferred printer is Cedar Laser
forget about sketch paper
refresh_app_menu name Inkscape
play_music query Early Soundings
connect_wifi ssid GuestPier
open_settings_page page kcm_bluetooth
session_action action lock,suspend
list_directory path /fixture/Inbox,/fixture/project
read_text_file path /fixture/project/brief.txt
list_archive archive /fixture/Inbox/art.zip
find_duplicates folder /fixture/Scans
find_files folder /fixture/Scans
text_from_image path /fixture/Scans/carton.png
calculate expression 17.5% of 2480,17.2 * 6.5,378 / 10.5,(18 + 22)^2 / 32
"""
# One gesture per line. For composite tasks use > between successive native calls.
ACTIONS = """
browser_tabs {}
read_page {}
list_windows {}
list_workspaces {}
firmware_updates {}
now_playing {}
get_volume {}
get_brightness {}
get_power_profile {}
bluetooth_devices {}
vpn_connections {}
input_devices {}
keyboard_layouts {}
list_themes {}
list_reminders {}
list_color_schemes {}
list_drives {}
temperatures {}
printers {}
list_audio_devices {}
list_displays {}
disk_usage {"path":"/fixture/Inbox","scope":"filesystem"}
disk_usage {"path":"/media/Vault","scope":"filesystem"}
list_phone_devices {}
wallpaper_choices {}
tool_usage {}
list_wifi_networks {}
list_layouts {}
list_routines {}
recall {}
find_notes {"contains":"hall key"}
clipboard_history {}
recent_activity {}
user_services {}
processes {}
flatpak_permissions {"app":"org.kde.krita"}
phone_notifications {}
recent_notifications {}
home_devices {"words":"greenhouse humidity"}
home_devices {"words":"loft lamp"}
home_state {"name":"Porch Button"}
home_state {"name":"greenhouse humidity"}
home_state {"name":"Hall Thermostat"}
home_state {"name":"Garden Door"}
home_state {"name":"Kiln Meter"}
home_state {"name":"Cellar Temperature"}
home_state {"name":"Loft Motion"}
search_software {"query":"vectorlab","operation":"commands"}
list_panels {}
list_widgets {}
default_applications {}
list_autostart {}
list_applications {}
active_window {}
arrange_window {"window":"Budget","layout":"left"}
arrange_window {"window":"Preview","layout":"right","screen":"DP-2"}
move_resize_window {"window":"Budget","x":40,"y":80,"width":900,"height":600}
set_window_state {"window":"Scratchpad","minimized":true}
set_window_state {"window":"Scratchpad","desktop":2}
set_window_state {"window":"Preview","fullscreen":true}
set_window_state {"window":"Budget","keep_above":true}
desktop_action {"action":"switch","desktop":"Slides"}
desktop_action {"action":"create","name":"Reading"}
desktop_action {"action":"rename","desktop":"Slides","name":"Projector"}
activity_action {"action":"create","name":"Lab"}
activity_action {"action":"switch","name":"Travel"}
show_desktop {"show":true}
show_desktop {"show":false}
change_panel {"panel":"7","alignment":"center"}
change_panel {"panel":"7","location":"left"}
change_panel {"panel":"7","height":56}
change_panel {"panel":"7","floating":false}
change_panel {"panel":"7","hiding":"autohide"}
change_panel {"panel":"7","lengthMode":"fit"}
add_widget {"panel":"7","widget":"org.kde.plasma.analogclock"}
configure_widget {"id":23,"settings":{"showSeconds":true}}
configure_widget {"id":23,"open_settings":true}
close_other_windows {"keep":["Budget"]}
ui_get_text {"window":"Export","element":"Filename"}
ui_press {"window":"Export","element":"Retry"}
ui_set_text {"window":"Export","element":"Filename","text":"budget.pdf"}
press_keys {"window":"Budget","keys":["ctrl+s"]}
press_keys {"window":"Budget","keys":["Escape"]}
type_text {"window":"Scratchpad","text":"Approved for review"}
type_text {"window":"Scratchpad","text":"Gate cobalt-7"}
set_default_application {"kind":"browser","application":"Chromium"}
set_flatpak_permission {"app":"org.kde.krita","permission":"--share=network"}
make_playlist {"name":"Night ride","include":["River Coil"]}
download_media {"url":"https://media.example/lecture","audio_only":true}
set_volume {"percent":23}
set_volume {"percent":25}
set_volume {"mute":true}
set_microphone_mute {"mute":true}
set_microphone_mute {"mute":false}
set_app_volume {"application":"Firefox","percent":18}
set_app_volume {"application":"Elisa","mute":true}
set_default_audio_device {"kind":"input","device":"Copper Mic"}
set_display_mode {"display":"DP-2","scale":1.5}
set_display_mode {"display":"DP-2","rotation":"left"}
set_display_mode {"display":"DP-2","rotation":"inverted"}
set_display_mode {"display":"DP-2","resolution":"1920x1080"}
set_display_mode {"display":"DP-2","refresh_rate":60}
set_night_light {"enabled":true}
set_radio {"radio":"wifi","enabled":false}
set_radio {"radio":"bluetooth","enabled":true}
set_radio {"radio":"wifi","enabled":false} > {"radio":"bluetooth","enabled":false}
bluetooth_action {"device":"Reed Buds","action":"connect"}
set_vpn {"name":"Workshop Tunnel","connect":false}
set_vpn {"name":"Archive","connect":true}
set_input_device {"device":"GlidePad","natural_scroll":true}
set_input_device {"device":"GlidePad","tap_to_click":false}
set_key_repeat {"delay_ms":400,"rate":28}
set_wallpaper {"image":"/fixture/Art/coast.jpg"}
set_wallpaper {"folder":"/fixture/Art","interval_minutes":15}
send_notification {"title":"Build","body":"Tests passed"}
media_control {"player":"Elisa","action":"pause"}
media_control {"player":"Elisa","action":"next"}
media_control {"player":"Elisa","action":"play"}
seek_media {"player":"Elisa","position_seconds":90}
read_kde_setting {"file":"kwinrc","group":"Windows","key":"FocusPolicy"}
configure_displays {"disable":["DP-2"]}
drive_action {"drive":"Courier","action":"mount"}
drive_action {"drive":"SeedKey","action":"eject"}
printer_action {"action":"set_default","printer":"Photo Ink"}
printer_action {"action":"cancel_job","job":"Cedar-24"}
set_theme {"kind":"cursor","name":"SnowPoint"}
set_theme {"kind":"icons","name":"PaperBirch"}
change_desktop_setting {"file":"kdeglobals","group":"KDE","key":"SingleClick","value":"false"}
change_desktop_setting {"file":"kwinrc","group":"Windows","key":"FocusPolicy","value":"ClickToFocus"}
write_kde_setting {"file":"kwinrc","group":"Windows","key":"FocusPolicy","value":"ClickToFocus"}
dbus_call {"service":"org.example.Press","path":"/Press","method":"org.example.Press.Version"}
set_reminder {"text":"Stretch","in_minutes":20,"kind":"alarm"}
set_reminder {"text":"water ferns","in_minutes":75}
save_routine {"name":"Morning agenda","at_login":true,"request":"Show my calendar"}
save_routine {"name":"Photo watch","watch_folder":"/fixture/Incoming","request":"Organize pictures"}
save_routine {"name":"Arrival","on_network":"HarborNet","request":"Show the weather"}
save_routine {"name":"Low charge","battery_below":22,"request":"Notify me to plug in"}
add_todo {"text":"Pick up slide film","group":"errands"}
add_todo {"text":"Repair gate","priority":"high"}
add_todo {"text":"Check pump","repeat":"weekly","due":"2030-04-15"}
add_todo {"text":"Oil hinges","repeat":"weekly"}
add_todo {"text":"Send proofs","due":"2030-04-16"}
add_todo {"text":"Cut mat","parent":"t14"}
list_todos {"include_done":true}
edit_todo {"id":"t16","text":"Collect slides"}
edit_todo {"id":"t14","due":"2030-04-29"}
edit_todo {"id":"t14","group":"Studio"}
agenda {"start":"2030-04-11","days":1}
add_event {"title":"Mat class","start":"2030-04-18T10:00","minutes":45}
add_event {"title":"Lino demo","start":"2030-04-20T15:00","location":"East Hall"}
change_event {"id":"ev10","title":"Budget review"}
change_event {"id":"ev15","location":"North Stage"}
list_mail {"unread":true}
list_mail {}
read_mail {"id":"m5"}
read_mail {"id":"m7","attachment":1}
draft_mail {"to":["mira@example.test"],"subject":"Pottery","text":"Meet at noon"}
send_mail {"to":["hello@cedar.example"],"subject":"Pickup","text":"I will collect today"}
ping_device {"device":"Alder Phone","message":"Signal check"}
send_to_device {"device":"Alder Phone","file_or_url":"https://museum.example/map"}
send_to_device {"device":"Alder Phone","file_or_url":"/fixture/Scans/ticket.pdf"}
send_to_device {"device":"Alder Phone","text":"Blue loading door"}
reply_to_phone_notification {"device":"Alder Phone","id":"pn7","message":"Be there at five"}
send_sms {"phone_number":"+12025550143","message":"Meet by the fountain"}
recent_notifications {"include_dismissed":true}
open_notification {"id":"n44"}
open_notification {"id":"n12","button":"Retry"}
close_tabs {"title":"Harbor Manual"}
close_tabs {"title":"Field Notes","all_matching":true}
fill_form {"window":"Registration","fields":{"Name":"Mira","Town":"Inlet"}}
home_control {"name":"Loom Light","action":"on"}
home_control {"name":"Porch Light","action":"off"}
home_control {"name":"Loom Light","action":"brightness","value":37}
home_control {"name":"Hall Thermostat","action":"temperature","value":21}
home_control {"name":"West Blind","action":"open"}
home_control {"name":"North Blind","action":"stop"}
home_control {"name":"Workshop Lock","action":"lock"}
home_control {"name":"Dinner","action":"scene"}
home_control {"name":"Kitchen Speaker","action":"pause"}
home_state {"name":"Kiln Meter"} > {"name":"Desk Meter"}
search_project {"folder":"/fixture/project","text":"LAMP_TIMEOUT"}
write_text_file {"path":"/fixture/Out/hello.txt","content":"Hello harbor"}
write_text_file {"path":"/fixture/Out/status.txt","content":"Packed","append":true}
write_text_file {"path":"/fixture/Out/status.txt","content":"Dispatched","overwrite":true}
edit_text_file {"path":"/fixture/project/brief.txt","old_text":"North staircase","new_text":"South staircase"}
move_path {"source":"/fixture/Inbox/draft.md","destination":"/fixture/Inbox/final.md"}
move_path {"source":"/fixture/Inbox/draft.md","destination":"/fixture/Out/draft.md"}
rename_paths {"renames":[{"source":"/fixture/Inbox/draft.md","destination":"/fixture/Inbox/final.md"},{"source":"/fixture/Inbox/obsolete.txt","destination":"/fixture/Inbox/old.txt"}]}
copy_path {"source":"/fixture/Inbox/draft.md","destination":"/fixture/Out/backup.md"}
list_trash {}
create_archive {"paths":["/fixture/Inbox/draft.md","/fixture/Inbox/obsolete.txt"],"archive":"/fixture/Out/brief.zip"}
extract_archive {"archive":"/fixture/Inbox/art.zip","destination":"/fixture/Out/art"}
convert_file {"path":"/fixture/Art/coast.jpg","to":"png","output":"/fixture/Out/coast.png"}
edit_images {"paths":["/fixture/Art/coast.jpg"],"rotate":90}
edit_images {"paths":["/fixture/Art/coast.jpg","/fixture/Art/inlet.png"],"strip_metadata":true}
pdf_pages {"action":"extract","path":"/fixture/Scans/ticket.pdf","pages":"2-3","output":"/fixture/Out/details.pdf"}
pdf_pages {"action":"merge","paths":["/fixture/Scans/ticket.pdf","/fixture/Scans/pass.pdf"],"output":"/fixture/Out/combined.pdf"}
compare {"first":"/fixture/Inbox/v1.txt","second":"/fixture/Inbox/v2.txt"}
set_permissions {"path":"/fixture/Inbox/private.txt","mode":"600"}
create_document {"title":"Mooring","text":"Tie the stern line","folder":"/fixture/Out"}
create_spreadsheet {"title":"Seeds","rows":[["Variety","Count"],["Pea",8]]}
create_presentation {"title":"Harbors","slides":[{"title":"East Pier"}]}
make_picture {"prompt":"A lighthouse in a storm","size":"wide"}
user_service_action {"unit":"loom-sync.service","action":"restart"}
user_service_action {"unit":"paper-index.service","action":"stop"}
user_service_action {"unit":"paper-index.service","action":"status"}
git_diff {"repository":"/fixture/project","scope":"staged"}
git_diff {"repository":"/fixture/project","scope":"unstaged"}
containers {}
network_check {"host":"press.fixture.test","port":631}
network_check {"host":"archive.fixture.test","port":993}
open_in_editor {"path":"/fixture/project/settings.py","line":48}
run_command {"command":"pwd","working_directory":"/fixture/project"}
run_command {"command":"cat /fixture/project/counter"}
run_command {"command":"python3 --version"}
run_command {"command":"wc -l /fixture/project/colors.txt"}
run_command {"command":"sha256sum /fixture/project/colors.txt"}
run_in_terminal {"command":"git status","working_directory":"/fixture/project"}
directions {"start":"Harbor Pier","destination":"Aurora Gallery","mode":"walk"}
directions {"start":"Harbor Pier","destination":"Aurora Gallery","mode":"cycle"}
list_app_tools {"app":"office"}
use_app_tool {"app":"office","tool":"list_sheets","arguments":{"workbook":"Spring budget"}}
use_app_tool {"app":"office","tool":"read_range","arguments":{"workbook":"Spring budget","sheet":"Forecast","range":"B7"}}
use_app_tool {"app":"office","tool":"read_range","arguments":{"workbook":"Spring budget","sheet":"Receipts","range":"A2:B4"}}
"""


def traces(world):
    options = defaultdict(list)
    for name in SNAPSHOTS.keys() | FILTERED.keys():
        options[name].append([{}])
    for name, rows in ROWS.items():
        params = world.tools[name].parameters["properties"]
        field = next(
            (
                k
                for k in (
                    "repository",
                    "unit",
                    "words",
                    "logs_of",
                    "place",
                    "text",
                    "window",
                    "name",
                    "path",
                    "device",
                    "url",
                    "contains",
                    "app",
                    "query",
                )
                if k in params
            ),
            None,
        )
        if field:
            options[name].extend([{field: key}] for key, _ in rows)
    for line in SINGLE.strip().splitlines():
        name, key, alternatives = line.split(" ", 2)
        typ = world.tools[name].parameters["properties"][key]["type"]
        for val in alternatives.split(","):
            val = int(val) if typ in ("integer", "number") else val
            options[name].append([{key: val}])
    for line in ACTIONS.strip().splitlines():
        name, args = line.split(" ", 1)
        options[name].append([json.loads(step) for step in args.split(" > ")])
    return options


class ReachabilityTests(unittest.TestCase):
    def test_every_outcome_reachable_through_the_published_tool_schemas(self):
        catalog = cases()
        options = traces(World(catalog[0], 15))
        derived = {
            "schedule.agenda-gap": "12:00 minus 10:30 gives 90 minutes.",
            "home.power-compare": "Kiln uses 812 minus 138 = 674 more watts.",
            "windows.desktop-count": "There are three desktops.",
            "browser.tab-count": "There are five tabs.",
        }
        for case in catalog:
            with self.subTest(case=case.id):
                self.assertTrue(all(options[tool] for tool in case.tools), "No reference input for one or more tools")
                # A scenario may accept several routes. Each is tried by itself, since a route that changes
                # something cannot share a desktop with another route to the same change, and then all the
                # tools together, which is how a scenario with one route has always been tried.
                routes = [*expectations()[case.id].routes, case.tools]
                errors = []
                for tools, sequence in ((tools, sequence) for tools in routes
                                        for sequence in itertools.product(*(options[tool] for tool in tools))):
                    world = World(case, 15)
                    try:
                        observations = [
                            world.call(tool, copy.deepcopy(args))
                            for tool, steps in zip(tools, sequence)
                            for args in steps
                        ]
                        answer = (
                            "Completed the request. "
                            + "\n".join(observations)
                            + " "
                            + derived.get(case.id, "")
                        )
                        problems = world.verify(answer)
                    except (ValueError, RuntimeError) as err:
                        problems = [str(err)]
                    if not problems:
                        break
                    errors.append(problems)
                else:
                    self.fail(
                        f"No successful reference trace for {case.prompt!r}. Last discrepancy: {errors[-1]}"
                    )
