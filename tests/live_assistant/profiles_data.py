"""A fictional KDE session. Rows are device observations, separate from the grading criteria."""

BRIEF = "Release brief\nSite access\nNorth staircase\nCodename: Emberwick\nRelease contact: eli@fixture.test"
FILES = {
    "/fixture/project/brief.txt": BRIEF,
    "/fixture/Out/status.txt": "Ready\n",
    "/fixture/Inbox/draft.md": "Draft 33",
    "/fixture/Inbox/obsolete.txt": "retired",
    "/fixture/Inbox/private.txt": "private",
    "/fixture/Inbox/lantern-sales.csv": "Qty\n18",
    "/fixture/Inbox/v1.txt": "Stock: 14",
    "/fixture/Inbox/v2.txt": "Stock: 18",
    "/fixture/project/.env.sample": "LANG=C",
    "/fixture/project/settings.py": "\n" * 47 + "LAMP_TIMEOUT = 45",
    "/fixture/project/colors.txt": "red\ngreen\nblue\ncyan\npink\nlilac\ngold\n",
    "/fixture/project/counter": "5827",
}
# Tool replies without selectors. Multiple cases may inspect or compare different fields of one observation.
SNAPSHOTS = {
    "list_workspaces": "Desktops: 1 Studio (current), 2 Review, 3 Slides (presentation). Activities: Workshop (current), Travel.",
    "list_panels": "panel 7 on screen 0, bottom edge, 46 px high, left aligned, floating",
    "list_widgets": "panel 7: Battery (id 12); desktop: Weather (id 19), Clock (id 23). Installed: org.kde.plasma.analogclock",
    "list_layouts": "Focus: Kate and Konsole; TravelDesk: Dolphin and Firefox",
    "pick_color": "#317a82",
    "selected_text": "harbor signal",
    "clipboard_text": "Gate cobalt-7",
    "default_applications": "Browser: Firefox; Mail: KMail; PDF: Okular; Music/audio: Elisa.",
    "list_autostart": "Syncthing enabled; Discord disabled",
    "check_updates": "Repo: linux-zen 6.18; Flatpak: Krita 5.4; AUR check failed (unreachable).",
    "recent_updates": "2030-04-08 install Inkscape 1.4.2. Latest: upgrade PipeWire to 1.4.7; remove oldbrush.",
    "firmware_updates": "Dock 4: 2.13 -> 2.17, requires external AC power before installation.",
    "get_volume": "42% (unmuted)",
    "list_audio_devices": "Default output: Desk Speakers. HDMI Out. USB input: Copper Mic. Current input: Internal Mic.",
    "list_displays": "eDP-1 primary, 1920x1200 60 Hz. DP-2 external, 2560x1440 144 Hz.",
    "get_brightness": "Backlight 61%",
    "get_power_profile": "balanced",
    "battery_status": "Charge 67%, discharging, estimated 3 h 12 m. Full / design capacity 88%.",
    "list_wifi_networks": "LilacNet: 91% WPA3; GuestPier: 54% open; HarborNet: 70% WPA2",
    "bluetooth_devices": "Reed Buds: paired, disconnected, battery 41%",
    "vpn_connections": "Workshop Tunnel: connected; Archive: disconnected",
    "printers": "Default: Cedar Laser. Cedar-24 held. Photo Ink: paused (paper jam).",
    "temperatures": "CPU package 71 C; disk Atlas SSD 62 C, warning at 78 C; disk Drift SSD 47 C.",
    "list_drives": ("/dev/vdb4  Vault  500G  internal  mounted at /media/Vault\n"
                    "/dev/sdb1  Courier  64G  removable  not mounted\n"
                    "/dev/sdc1  SeedKey  32G  removable  mounted at /media/SeedKey"),
    "input_devices": "Wireless mouse Pebble M350. GlidePad touchpad supports tapping.",
    "keyboard_layouts": "Active: de (German); Available: us, de, es(deadtilde).",
    "list_themes": "Cursors: Breeze, SnowPoint (high contrast); icons: PaperBirch.",
    "list_color_schemes": "Breeze, BreezeDark; Pine Dusk (custom low glare).",
    "now_playing": "Elisa: Glass Harbor by River Coil; position 1:18",
    "list_reminders": "r17 Bread timer at 14:35; r19 Collect parcel, Oak Depot at 16:00",
    "list_routines": "Cedar backup: when Cedar drive connects, enabled; Lunch bell: weekdays at noon, disabled.",
    "list_phone_devices": "Alder Phone: id phone-32, paired, reachable, battery 36%; Studio Tablet: id tablet-74, paired, offline.",
    "current_time": "2030-04-11 10:24 CDT, America/Chicago",
    "clipboard_history": "Gate cobalt-7 (current); TR-0428 (tracking); STL-708 (station)",
    "recent_activity": "09:48 Opened /fixture/Scans; 09:32 Exported chalk-study.png",
    "tool_usage": "find_notes: 81 calls, most frequent; open_terminal: most recent failure",
    "recall": "Sketch paper preference: A3. Editor preference: Kate.",
    "system_info": "Fedora 42; 32 GiB RAM; Radeon Pro W6600; KDE Plasma 6.4.2",
    "user_services": "loom-sync.service failed; paper-archive.timer active -> paper-archive.service; paper-index.service active PID 8391",
    "processes": "7121 renderloom 96% CPU 0.6 GiB; 8390 colorstack 13% CPU 2.8 GiB",
}

# Match meaningful selectors against matching fixture rows. A query with no fixture match returns no data.
# The column before the colon in each row identifies the fixture entity (aliases follow a slash).
ROWS = {
    "list_applications": [
        ("Inkscape vector graphics", "Inkscape — vector graphics editor; org.inkscape.Inkscape.desktop")
    ],
    "search_software": [
        ("inkscape", "inkscape 1.4.2 (installed, extra distribution repository)"),
        ("vectorlab", "AUR: vectorlab-bin (prebuilt)"),
        ("krita", "Flatpak: org.kde.krita"),
        ("vlc", "VLC installed twice: extra distribution repository and Flatpak"),
        ("paperbirch icon", "PaperBirch icon theme: community-art repository"),
    ],
    "verify_app_install": [
        ("Inkscape", "installed 1.4.2, menu entry present"),
        ("VectorLab", "installed, executable /usr/bin/vectorlab; launcher missing"),
    ],
    "flatpak_permissions": [("org.kde.krita", "filesystems: Pictures:ro. Network denied.")],
    "disk_usage": [
        ("/media/Vault", "273 GiB free on /dev/vdb4"),
        ("/fixture/Inbox", "/dev/vdb2, 87 GiB available"),
    ],
    "wallpaper_choices": [("Blue Inlet", "Blue Inlet: /fixture/Art/inlet.png")],
    "find_desktop_setting": [
        ("single click opening", "kdeglobals/[KDE]/SingleClick: open items with one click")
    ],
    "find_notes": [("hall key", "Hall key in blue pottery jar"), ("print vendor", "Order from Cedar Press")],
    "find_contact": [
        ("Mira Park", "Mira Park, +1-202-555-0194"),
        ("Cedar Lab", "Cedar Lab, hello@cedar.example"),
    ],
    "phone_notifications": [
        ("Alder Phone phone-32", "pn7 Signal: Nico Vale, Are you coming? pn8 Courier: pickup CU-448")
    ],
    "recent_notifications": [
        ("printer jam", "n10 printer: ElmJet jam at 09:47"),
        ("backup skipped", "n12 backup: large-map.tif skipped; action Retry"),
        ("USB dismissed", "n13 USB: BirchKey (dismissed)"),
        ("build", "n44 build: atlas-preview failed"),
    ],
    "browser_bookmarks": [
        ("weather radar", "Weather radar https://radar.example/harbor"),
        ("bus timetable", "Commuting > Bus timetable"),
    ],
    "home_devices": [
        ("greenhouse humidity", "Greenhouse: Fern Humidity"),
        ("loft lamp dimmable", "Loft: Loom Light, dimmable lamp"),
    ],
    "home_state": [
        ("Porch Button", "battery 16%"),
        ("Fern Humidity greenhouse", "relative humidity 68%"),
        ("Hall Thermostat", "target 19 C"),
        ("Garden Door", "closed"),
        ("Kiln Meter", "812 watts"),
        ("Desk Meter", "138 watts"),
        ("Cellar Temperature", "13.6 C"),
        ("Loft Motion", "clear, no motion"),
    ],
    "file_origin": [("/fixture/Scans/ticket.pdf", "https://travel.example/download/83")],
    "recent_files": [("Krita kra", "Krita: /fixture/Art/gull.kra")],
    "search_photos": [("copper kettle", "/fixture/Photos/kettle-083.jpg")],
    "search_documents": [
        ("drainage easement", "/fixture/Estate/North Boundary.odt, drainage easement page 4")
    ],
    "read_journal": [
        ("loom-sync.service", "loom-sync: stale lease; cannot acquire spool"),
        ("kernel wakeup", "kernel: resumed from sleep, wakeup device XHC7"),
    ],
    "containers": [
        ("ink-worker", "ink-worker restarting: spool volume missing"),
        ("press-db", "press-db healthy"),
    ],
    "git_summary": [
        (
            "/fixture/project",
            "Branch tide-table, ahead 2 commits. Untracked notes/jetty.md. Today b03819e Fix chart labels.",
        )
    ],
    "find_place": [
        ("Aurora Gallery", "Aurora Gallery, Inlet City 54108"),
        ("Harbor Pier", "Harbor Pier, 44.618 N, 87.3 W"),
    ],
    "weather": [
        (
            "Inlet City",
            "Thursday April 11: wind 18 km/h. Friday April 12: high 26 C, rain 80%. Saturday: rain 10%.",
        )
    ],
    "read_web_page": [
        ("https://harbor.example/entry", "Accessible entrance: Larch entrance"),
        ("https://ferry.example/fares", "Bicycle supplement $4.75."),
    ],
    "web__search": [("Harbor seed swap", "Cedar Garden Guild, organizers: https://harbor.example/swap")],
    "index__search": [("amber receipt", "/fixture/Scans/amber-093.pdf")],
    "research_web": [
        (
            "ferry fare weekday adult child",
            "Official weekday fares: adult $12.50, child $6.25 https://ferry.example/fares. https://harbor.example/transit confirms.",
        ),
        (
            "Larch Gallery open",
            "Official: opens 09:30 https://larch.example/visit; outdated listing says 10:00 https://town.example/list.",
        ),
        (
            "Harbor residency deadline",
            "Applications close May 18 2030. Submit one PDF. https://arts.example/residency",
        ),
        ("Inlet transport pass", "Residents of Inlet aged 65 or older; https://transit.example/eligibility."),
        (
            "Harbor ferry detour",
            "Replacement service from Birch Pier starting April 23 2030. https://ferry.example/detour",
        ),
    ],
}

MAIL = {
    "m5": ("Atlas", "Lens ready for collection", False, "Your lens collection code is AX-741.", {}),
    "m8": ("Kiln Studio", "Bisque pickup", True, "Pickup on Sunday.", {}),
    "m7": (
        "Seabird",
        "Your booking",
        False,
        "Pass attached.",
        {"boarding-pass.pdf": "Seabird. Passenger seat 17F, gate C17."},
    ),
}
TODOS = {
    "t14": {"text": "Frame poster", "due": "2030-04-20", "group": "Art", "done": False},
    "t16": {"text": "Collect negatives", "due": "2030-04-12", "group": "errands", "done": False},
    "t19": {"text": "Pay print shop", "group": "errands", "done": True},
    "t20": {"text": "Duplicate test", "group": "Inbox", "done": False},
}
EVENTS = {
    "ev10": {
        "title": "Planning",
        "start": "2030-04-11T09:00",
        "end": "2030-04-11T10:30",
        "location": "Birch Room",
    },
    "ev11": {"title": "Lunch", "start": "2030-04-11T12:00", "end": "2030-04-11T13:00", "location": "Atrium"},
    "ev15": {
        "title": "Rehearsal",
        "start": "2030-04-11T15:30",
        "end": "2030-04-11T16:45",
        "location": "East Stage",
    },
}

# Indexable snapshots. Their selector must limit which facts enter the conversation.
FILTERED = {
    "default_applications": (
        "kind",
        [
            ("browser web", "Firefox"),
            ("mail email", "KMail"),
            ("pdf application/pdf", "Okular"),
            ("music audio", "Elisa"),
        ],
    ),
    "list_widgets": (
        "filter",
        [
            ("battery", "panel 7, id 12"),
            ("weather", "desktop, id 19"),
            ("clock", "desktop id 23"),
            ("analog clock", "installed org.kde.plasma.analogclock"),
        ],
    ),
    "recent_updates": (
        "package",
        [
            ("Inkscape", "installed 2030-04-08, version 1.4.2"),
            ("PipeWire", "upgraded to 1.4.7"),
            ("oldbrush", "removed in latest update"),
        ],
    ),
}
