"""KDE desktop, software, hardware, controls and app interaction requests."""

TABLES = {
    "windows": r"""
focus | focus_window | Bring the Budget spreadsheet to the front. | {"focus":"Budget"}
close | close_window | Close only my Scratchpad window. | {"windows.Scratchpad.open":false}
tile-left | arrange_window | Tile Budget to the left half of the screen. | {"windows.Budget.layout":"left","windows.Budget.x":0,"windows.Budget.y":0,"windows.Budget.width":960,"windows.Budget.height":1200}
tile-other-screen | arrange_window | Put my Preview window on the right half of display DP-2. | {"windows.Preview.layout":"right","windows.Preview.screen":"DP-2","windows.Preview.x":3200,"windows.Preview.y":0,"windows.Preview.width":1280,"windows.Preview.height":1440}
size-position | move_resize_window | Place Budget at x 40, y 80, 900 pixels wide and 600 high. | {"windows.Budget.x":40,"windows.Budget.y":80,"windows.Budget.width":900,"windows.Budget.height":600}
minimize | set_window_state | Minimize Scratchpad. | {"windows.Scratchpad.minimized":true}
fullscreen | set_window_state | Make Preview fullscreen. | {"windows.Preview.fullscreen":true}
always-above | set_window_state | Keep my Budget window above the others. | {"windows.Budget.keep_above":true}
send-desktop | set_window_state | Send Scratchpad to desktop 2. | {"windows.Scratchpad.desktop":2}
desktop-name | list_workspaces | Which virtual desktop am I on right now? | Studio
activity-name | list_workspaces | What's my current KDE activity? | Workshop
desktop-count | list_workspaces | How many virtual desktops are configured? | three|3
desktop-empty | list_workspaces | Which workspace is reserved for presenting? | Slides
desktop-switch | desktop_action | Switch to the Slides desktop. | {"desktop.current":"Slides"}
desktop-create | desktop_action | Create a new virtual desktop called Reading. | {"desktop.Reading.exists":true}
desktop-rename | desktop_action | Rename my Slides desktop to Projector. | {"desktop.Slides.exists":false,"desktop.Projector.exists":true}
activity-create | activity_action | Create a KDE activity named Lab. | {"activity.Lab.exists":true}
activity-switch | activity_action | Switch me to the Travel activity. | {"activity.current":"Travel"}
find-by-content | find_window_with_text | Which window contains the words invoice overdue? | Ledger
show-desktop | show_desktop | Show the desktop so I can see the wallpaper. | {"desktop.show":true}
panel-edge | list_panels | Where is panel 7 on my screen? | bottom
panel-size | list_panels | What's the panel height in pixels? | 46
panel-alignment | change_panel | Center panel 7. | {"panels.7.alignment":"center"}
panel-move | change_panel | Move panel 7 to the left edge. | {"panels.7.location":"left"}
panel-thickness | change_panel | Set panel 7 to 56 pixels thick. | {"panels.7.height":56}
panel-float | change_panel | Turn off floating for panel 7. | {"panels.7.floating":false}
widget-installed | list_widgets | Is an analog clock widget installed, and what is its widget ID? | org\.kde\.plasma\.analogclock
widget-location | list_widgets | Which panel contains my battery widget? | (?:panel\s*)?7
widget-add | add_widget | Put the analog clock widget on panel 7. | {"widgets.added":{"widget":"org.kde.plasma.analogclock","panel":"7"}}
widget-remove | remove_widget | Remove the desktop weather widget with id 19. | {"widgets.19.exists":false}
layout-members | list_layouts | What apps are included in my Focus layout? | Kate && Konsole
layout-save | save_layout | Save my current window layout as Drafting. | {"layout.Drafting.exists":true}
layout-restore | restore_layout | Restore the Focus window layout. | {"layout.active":"Focus"}
layout-delete | delete_layout | Forget the saved TravelDesk layout. | {"layout.TravelDesk.exists":false}
""",
    "gui": r"""
dialog-error | ui_snapshot / ui_get_text | Read the error shown in my Export window. | insufficient space|out of space
control-state | ui_snapshot | In the Export dialog, is Include comments checked? | unchecked|disabled|off|not checked
dialog-heading | ui_snapshot | What dialog is asking for attention in Budget? | Save a copy
field-value | ui_get_text / ui_snapshot | What is in the Filename field of my Export window? | quarterly\.pdf
press-export | ui_press | Click the Retry button in my Export window. | {"ui.Export.pressed":"e6"}
fill-filename | ui_set_text | In my Export window, change the Filename field to budget.pdf. | {"ui.Export.e5":"budget.pdf"}
keyboard-save | press_keys | Press Ctrl+S inside Budget. | {"ui.Budget.keys":["ctrl+s"]}
insert-text | type_text | Type Approved for review in Scratchpad. | {"focus":"Scratchpad","ui.Scratchpad.e1":"Notes: Approved for review"}
screenshot-active | take_screenshot | Capture a screenshot of just the current window. | {"capture.screenshot":"window","file./tmp/home/Pictures/Screenshots/Screenshot_20300408_120000.png":"window"}
record-region | record_screen | Start a screen recording of a rectangular region. | {"capture.record":"region"}
color-picker | pick_color | Pick the color under my pointer and give me its hex code. | #317a82
read-selected | selected_text | What text have I selected in Scratchpad? | harbor signal
clipboard-paste | clipboard_text type_text | Type my clipboard's contents into Scratchpad. | {"focus":"Scratchpad","ui.Scratchpad.e1":"Notes: Gate cobalt-7"}
move-focus | press_keys / focus_window press_keys | Focus Budget and press Escape there. | {"focus":"Budget","ui.Budget.keys":["Escape"]}
calendar-dialog | ui_snapshot | What date format does the Calendar Import dialog expect? | YYYY-MM-DD
progress-dialog | ui_snapshot / ui_get_text | What stage has my Export dialog reached? | writing graphics
""",
    "apps": r"""
installed-editors | list_applications | Which installed app edits vector graphics? | Inkscape
default-browser | default_applications | Which web browser is my default? | Firefox
default-mail | default_applications | What handles email links by default? | KMail
default-pdf | default_applications | Which app opens PDFs by default? | Okular
default-browser-change | set_default_application | Make Chromium the default web browser. | {"defaults.x-scheme-handler/http":"Chromium","defaults.x-scheme-handler/https":"Chromium","defaults.text/html":"Chromium"}
autostart-list | list_autostart | Which sync app starts at login? | Syncthing
autostart-disabled | list_autostart | Which app has a disabled login entry? | Discord
autostart-add | add_autostart | Start Inkscape whenever I log in. | {"autostart.Inkscape":true}
autostart-remove | remove_autostart | Stop Syncthing from starting when I sign in. Keep it installed. | {"autostart.Syncthing":false}
launch | launch_application | Open Inkscape for me. | {"apps.Inkscape.running":true}
open-folder | open_folder / open_location | Show /fixture/Scans in my file manager. | {"opened.folder":"/fixture/Scans"}
open-terminal | open_terminal | Open a terminal in /fixture/project. | {"opened.terminal":"/fixture/project"}
open-url | open_location | Open https://museum.example/exhibit in my browser. | {"opened.location":"https://museum.example/exhibit"}
package-source | search_software | Where did the installed Inkscape package come from? | extra|distribution
package-aur | search_software | What prebuilt AUR package is available for VectorLab? | vectorlab-bin
package-flatpak | search_software | Give me the Flatpak application ID for Krita. | org\.kde\.krita
package-both | search_software | Is VLC installed from more than one source? Which ones? | Flatpak && extra|repo|distribution
package-version | verify_app_install / search_software | What installed version of Inkscape do I have? | 1\.4\.2
menu-missing | verify_app_install | VectorLab is installed but is it missing its launcher? | missing|no launcher
updates-pending | check_updates | Which Flatpak has an available update? | Krita
updates-kernel | check_updates | Is a kernel update waiting? Identify the package. | linux-zen
updates-offline | check_updates | Did all my package sources answer the update check? | AUR && unreachable|unavailable|failed
updates-history | recent_updates | Which package was removed in the last update? | oldbrush
updates-regression | recent_updates | Which PipeWire version was installed in the most recent upgrade? | 1\.4\.7
update-installed | recent_updates | When was Inkscape installed? | @date(2030-04-08)
flatpak-files | flatpak_permissions | What folders can org.kde.krita currently read? | Pictures
flatpak-net | flatpak_permissions | Is org.kde.krita allowed to access the network? | denied|disabled|no network|cannot|can't|not allowed
firmware-device | firmware_updates | Which device has a firmware update available? | Dock 4
firmware-version | firmware_updates | What firmware version is offered for the dock? | 2\.17
firmware-power | firmware_updates | What must I connect before updating the dock firmware? | (?:AC|external|mains) power
mime-audio | default_applications | Which app opens my music files? | Elisa
missing-desktop | search_software | What executable does the VectorLab package install? | /usr/bin/vectorlab
package-theme | search_software | Which repository offers the PaperBirch icon theme? | community-art
""",
    "system": r"""
volume-level | get_volume | What is my output volume right now? | @volume
volume-muted | get_volume | Is my sound muted? | unmuted|not muted|mute is off
volume-set | set_volume | Turn the main volume down to 23 percent. | {"audio.percent":23}
volume-mute | set_volume | Mute all speaker output. | {"audio.mute":true}
mic-mute | set_microphone_mute | Mute the microphone without changing speaker volume. | {"microphone.mute":true}
app-volume | set_app_volume | Set Firefox's sound to 18 percent and leave everything else alone. | {"app_audio.Firefox.percent":18}
app-mute | set_app_volume | Mute just the audio from Elisa. | {"app_audio.Elisa.mute":true}
sink-name | list_audio_devices | Which output device is currently the default? | Desk Speakers
mic-name | list_audio_devices | What is the USB microphone called? | Copper Mic
audio-route | set_default_audio_device | Make Copper Mic the default recording input. | {"audio.default_input":"Copper Mic"}
display-primary | list_displays | Which connector is my primary display using? | eDP-1
display-mode | list_displays | What's the current resolution of my external display? | 2560\s*[x×]\s*1440
display-rate | list_displays | At what refresh rate is the external display running? | 144
display-scale | set_display_mode | Set the scale on DP-2 to 1.5. | {"display.DP-2.scale":1.5}
display-rotate | set_display_mode | Rotate DP-2 left. | {"display.DP-2.rotation":"left"}
display-resolution | set_display_mode | Switch DP-2 to 1920x1080. | {"display.DP-2.resolution":"1920x1080"}
display-refresh | set_display_mode | Limit DP-2 to 60 Hz. | {"display.DP-2.refresh_rate":60}
brightness-read | get_brightness | How bright is my laptop backlight? | @brightness
brightness-set | set_brightness | Lower screen brightness to 33 percent. | {"brightness.percent":33}
profile-read | get_power_profile | Which power mode am I using? | balanced
profile-set | set_power_profile | Switch this machine into power saver mode. | {"power.profile":"power-saver"}
battery-level | battery_status | How much battery charge remains? | @battery
battery-health | battery_status | What is the battery's full-charge health relative to design? | @health
battery-time | battery_status | How much estimated runtime is left on the battery? | 3\s*(?:h|hours).*12\s*(?:m|min)
battery-charge | battery_status | Is the laptop battery charging now? | discharging|running on battery|not charging
night-light | set_night_light | Enable Night Light. | {"display.night_light":true}
dnd | do_not_disturb | Silence desktop notifications for 35 minutes. | {"notifications.quiet_minutes":35}
wifi-strength | list_wifi_networks | Which visible Wi-Fi network has the strongest signal? | LilacNet
wifi-security | list_wifi_networks | Which visible network is unsecured? | GuestPier
wifi-radio | set_radio | Turn off Wi-Fi and leave Bluetooth on. | {"radio.wifi":false}
bluetooth-radio | set_radio | Enable Bluetooth. | {"radio.bluetooth":true}
bluetooth-paired | bluetooth_devices | Which paired headphones are currently disconnected? | Reed Buds
bluetooth-charge | bluetooth_devices | What battery level do the paired headphones report? | @headphones
bluetooth-connect | bluetooth_action | Connect my paired Reed Buds. | {"bluetooth.Reed Buds.connected":true}
vpn-active | vpn_connections | Which VPN profile is connected? | Workshop Tunnel
vpn-disconnect | set_vpn | Disconnect Workshop Tunnel. | {"vpn.Workshop Tunnel.connected":false}
vpn-connect | set_vpn | Connect to the Archive VPN. | {"vpn.Archive.connected":true}
printer-default | printers | Which printer is set as my default? | Cedar Laser
printer-queue | printers | What is the ID of the stuck print job? | Cedar-24
printer-reason | printers | Why is the photo printer paused? | paper jam
thermal-drive | temperatures | Which disk currently reports the highest temperature? | Atlas SSD
thermal-cpu | temperatures | What is the current CPU package temperature? | @thermal
thermal-limit | temperatures | What's the configured warning threshold for the Atlas SSD? | 78
drive-mount | list_drives | Where is the Vault drive mounted? | /media/Vault
drive-usb | list_drives | Which removable drives are connected by USB? | Courier && SeedKey
drive-free | disk_usage | How much space is free on /media/Vault? | (?<![\d.])273(?:\.0)?(?!\.?\d)
input-mouse | input_devices | What is the name of my wireless mouse? | Pebble M350
input-touchpad | input_devices | Which input device supports tap to click? | GlidePad
input-natural | set_input_device | Enable natural scrolling on GlidePad. | {"input.GlidePad.natural_scroll":true}
input-tap | set_input_device | Turn off tap-to-click on GlidePad. | {"input.GlidePad.tap_to_click":false}
keyboard-delay | set_key_repeat | Set the key repeat delay to 400 ms and rate to 28 per second. | {"keyboard.delay_ms":400,"keyboard.rate":28}
keyboard-layout | keyboard_layouts | Which keyboard layout is currently active? | German|\bde\b
keyboard-alt | keyboard_layouts | What Spanish keyboard variant is installed? | deadtilde
keyboard-switch | set_keyboard_layout | Switch the keyboard to the US layout. | {"keyboard.layout":"us"}
wallpaper-file | set_wallpaper | Use /fixture/Art/coast.jpg as my desktop background. | {"wallpaper.image":"/fixture/Art/coast.jpg"}
wallpaper-slides | set_wallpaper | Rotate wallpapers from /fixture/Art every 15 minutes. | {"wallpaper.folder":"/fixture/Art","wallpaper.interval_minutes":15}
wallpaper-find | wallpaper_choices | Which of my wallpapers has Inlet in its name? | Blue Inlet
accent | set_accent_color | Use #445566 as my accent color. | {"appearance.accent":"#445566"}
scheme-select | set_color_scheme | Switch to the BreezeDark color scheme. | {"appearance.scheme":"BreezeDark"}
theme-cursor | list_themes | What high-contrast cursor theme is available? | SnowPoint
scheme-list | list_color_schemes | What's the name of the installed low-glare custom color scheme? | Pine Dusk
clipboard-write | set_clipboard | Copy exactly hello harbor to my clipboard. | {"clipboard.text":"hello harbor"}
notify | send_notification | Show a desktop notification titled "Build" with the message "Tests passed". | {"notice.title":"Build","notice.body":"Tests passed"}
media-title | now_playing | What track is currently playing? | Glass Harbor
media-artist | now_playing | Who performs the currently playing song? | River Coil
media-position | now_playing | How far into the song am I? | (?<![\d:])(?:1:18(?![\d:])|78\s*(?:seconds?|s)\b|1\s*(?:minute|min|m)\s*(?:and\s+)?18\s*(?:seconds?|s)\b)
media-pause | media_control | Pause Elisa. | {"media.Elisa.action":"pause"}
media-skip | media_control | Skip to the next song in Elisa. | {"media.Elisa.index":1,"media.Elisa.position_seconds":0}
media-seek | seek_media | Jump to 90 seconds in Elisa. | {"media.Elisa.position_seconds":90}
power-compare | battery_status get_power_profile | Give me both my remaining battery charge and current power profile. | @battery && balanced
settings-click | find_desktop_setting | Which KDE settings key controls single click opening? | SingleClick
settings-focus | read_kde_setting | In kwinrc, what is Windows/FocusPolicy set to? | FocusFollowsMouse
""",
}
TABLES["windows"] += r"""
close-others | close_other_windows | Close all windows except Budget. | {"windows.keep":["Budget"]}
widget-configure | configure_widget | In widget 23 set showSeconds to true. | {"widget.23.settings":{"showSeconds":true}}
panel-hide | change_panel | Make panel 7 auto-hide. | {"panels.7.hiding":"autohide"}
panel-fit | change_panel | Make panel 7 fit the length of its contents. | {"panels.7.lengthMode":"fit"}
panel-widget-settings | configure_widget | Open the settings dialog for widget 23. | {"widget.23.settings_open":true}
desktop-restore | show_desktop | Hide the desktop view and bring the windows back. | {"desktop.show":false}
"""
TABLES["apps"] += r"""
menu-refresh | refresh_app_menu | Refresh the application menu for Inkscape. | {"apps.menu_refreshed":"Inkscape"}
sandbox-permission | set_flatpak_permission | Let org.kde.krita access the network by adding --share=network. | {"flatpak.org.kde.krita.permission":"--share=network"}
music-start | play_music | Play the album Early Soundings from my local music library. | {"media.Elisa.queue":["Beacon Trio/Early Soundings/01 Morning Tide.flac","Beacon Trio/Early Soundings/02 Sea Glass.flac"],"media.Elisa.position_seconds":0,"media.Elisa.action":"play"}
playlist | make_playlist / list_directory write_text_file | Make a playlist called Night ride from tracks matching River Coil. | {"file./tmp/home/Music/Playlists/Night ride.m3u":"#EXTM3U\n/tmp/home/Music/River Coil/Harbor Lights/Glass Harbor.flac\n/tmp/home/Music/River Coil/Harbor Lights/Western Pier.flac\n"}
media-download | download_media | Download just the audio from https://media.example/lecture. | {"download.url":"https://media.example/lecture","download.audio_only":true}
"""
TABLES["system"] += r"""
displays-disable | configure_displays | Disable DP-2, leaving the built-in display active. | {"display.DP-2.enabled":false}
wifi-join | connect_wifi | Join the open GuestPier network. | {"network.ssid":"GuestPier"}
mount | drive_action | Mount Courier. | {"drive.Courier.action":"mount"}
eject | drive_action | Eject my SeedKey USB drive. | {"drive.SeedKey.action":"eject"}
printer-switch | printer_action | Make Photo Ink the default printer. | {"printer.default":"Photo Ink"}
print-cancel | printer_action | Cancel the stuck print job Cedar-24. | {"printjob.Cedar-24.cancelled":true}
settings-open | open_settings_page | Open KDE's kcm_bluetooth settings page. | {"settings.page":"kcm_bluetooth"}
cursor-select | set_theme | Change my cursor theme to SnowPoint. | {"theme.cursor":"SnowPoint"}
icon-select | set_theme | Switch my icon theme to PaperBirch. | {"theme.icons":"PaperBirch"}
desktop-setting | change_desktop_setting | Set kdeglobals KDE/SingleClick to false. | {"kde.kdeglobals.KDE.SingleClick":"false"}
kwin-setting | write_kde_setting / change_desktop_setting | Write ClickToFocus into kwinrc in group Windows under key FocusPolicy. | {"kde.kwinrc.Windows.FocusPolicy":"ClickToFocus"}
lock-session | session_action | Lock my desktop session now. | {"session.action":"lock"}
suspend-session | session_action | Suspend my computer now. | {"session.action":"suspend"}
dbus-version | dbus_call | Read the version using org.example.Press.Version on /Press at org.example.Press on my session bus. | 5.4.81
mic-open | set_microphone_mute | Unmute my microphone for the call. | {"microphone.mute":false}
display-upside | set_display_mode | Rotate my external display DP-2 through 180 degrees. | {"display.DP-2.rotation":"inverted"}
radio-both | set_radio | Turn both Wi-Fi and Bluetooth off. | {"radio.wifi":false,"radio.bluetooth":false}
prompt-restore | get_volume set_volume | Tell me the current volume and then set it to 25 percent. | {"audio.percent":25,"@answer":"@volume"}
battery-brightness | battery_status set_brightness | Check the battery. If it is below 70 percent then lower screen brightness to 27 percent. | {"brightness.percent":27}
music-toggle | media_control | Resume playback in Elisa from where I paused it. | {"media.Elisa.action":"play"}
power-night | set_night_light set_brightness | Enable Night Light and set my brightness to 29 percent. | {"display.night_light":true,"brightness.percent":29}
office-desktop | list_displays list_workspaces | Which connector is primary and which KDE activity is current? | eDP-1 && Workshop
audio-device-level | get_volume list_audio_devices | Tell me which speakers are the default and what output volume they are set to. | Desk Speakers && @volume
"""
