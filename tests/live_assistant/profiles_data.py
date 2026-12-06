"""A fictional KDE session. Rows are device observations, separate from the grading criteria.

Records a tool can change (routines, notes, services, home devices and so on) are listed here in their
starting state. profiles.py and the other profiles_* modules apply the model's changes on top of them,
so a later read shows what an earlier write did.
"""

from datetime import datetime, timedelta, timezone

FIXTURE_NOW = datetime(2030, 4, 11, 10, 24)
# The same moment with the desktop's zone, as the application stamps it on each request (engine_worker.py)
# and as current_time reports it.
REQUEST_CLOCK = FIXTURE_NOW.replace(tzinfo=timezone(timedelta(hours=-5), "CDT"))

BRIEF = "Release brief\nSite access\nNorth staircase\nCodename: Emberwick\nRelease contact: eli@fixture.test"
DEFAULT_PLAY_QUEUE = ["River Coil/Harbor Lights/Glass Harbor.flac", "River Coil/Harbor Lights/Western Pier.flac"]
FILES = {
    "/fixture/Art/coast.jpg": "",
    "/fixture/Art/inlet.png": "",
    "/tmp/home/Music/River Coil/Harbor Lights/Glass Harbor.flac": "",
    "/tmp/home/Music/River Coil/Harbor Lights/Western Pier.flac": "",
    "/tmp/home/Music/Beacon Trio/Early Soundings/01 Morning Tide.flac": "",
    "/tmp/home/Music/Beacon Trio/Early Soundings/02 Sea Glass.flac": "",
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
    # The working copies behind the git_diff and git_summary replies: a staged change, an unstaged one and an
    # untracked file.
    "/fixture/project/palette.ini": "color=moss\n",
    "/fixture/project/spacing.ini": "margin=12\n",
    "/fixture/project/notes/jetty.md": "Jetty repairs: replace two planks.\n",
}
# Files the fixture names without modelling their bytes. They are listed and can be opened, shared or converted.
BINARY_FILES = (
    *("/fixture/Scans/" + name for name in ("amber-093.pdf", "ticket.pdf", "pass.pdf", "pass-copy.pdf", "carton.png",
                                           "ledger-old.pdf", "panorama.tif")),
    "/fixture/Inbox/art.zip", "/fixture/Out/budget.ods", "/fixture/Art/gull.kra", "/fixture/Photos/kettle-083.jpg",
    "/fixture/Estate/North Boundary.odt", "/fixture/Studies/chalk-study.tif", "/fixture/Studies/chalk-study.png",
)
ARCHIVES = {"/fixture/Inbox/art.zip": ("vectors/loon.svg", "thumb.png", "stamp.png", "NOTICE")}
DOCUMENTS_FOLDER, DOWNLOADS_FOLDER = "/tmp/home/Documents", "/tmp/home/Downloads"
# Folders that exist whether or not a fixture file is in them: the user's standard folders, which Happy Bot's
# instructions name to the model, and the folder a routine scenario watches. A model that looks before it acts
# must find them, or it creates them and the scenario records a change nobody asked for.
STANDING_FOLDERS = ("/tmp/home/Desktop", DOCUMENTS_FOLDER, DOWNLOADS_FOLDER, "/tmp/home/Music", "/tmp/home/Pictures",
                    "/tmp/home/Videos", "/fixture/Incoming")
# Partitions, as the drive list and the free-space report both read them: label, disk, partition, size in GiB,
# transport, removable, starting mount point, GiB in use. A disk is as large as its partitions together. The
# system is on vda, /fixture is the Data partition, and only a removable drive is mounted, unmounted or ejected.
DRIVES = (
    ("", "/dev/vda", "/dev/vda1", 256, None, False, "/", 91),
    ("Data", "/dev/vdb", "/dev/vdb2", 160, None, False, "/fixture", 73),
    ("Vault", "/dev/vdb", "/dev/vdb4", 340, None, False, "/media/Vault", 67),
    ("Courier", "/dev/sdb", "/dev/sdb1", 64, "usb", True, None, 12),
    ("SeedKey", "/dev/sdc", "/dev/sdc1", 32, "usb", True, "/media/SeedKey", 5),
    ("FieldCard", "/dev/mmcblk0", "/dev/mmcblk0p1", 16, "mmc", True, None, 9),
)
# Sizes in MiB of files the fixture gives no bytes. The file search and the folder sizes both use them; a file
# without bytes that is not listed counts as one MiB.
FILE_SIZES_MIB = {"/fixture/Scans/panorama.tif": 184, "/fixture/Scans/ledger-old.pdf": 3, "/fixture/Scans/carton.png": 2,
                  "/fixture/Scans/pass.pdf": 12, "/fixture/Scans/pass-copy.pdf": 12}
# How many days ago a file last changed, for the file search. A file not listed changed FILE_AGE_DAYS ago, and one
# a tool writes during a check is new.
FILE_AGES_DAYS = {"/fixture/Scans/panorama.tif": 40, "/fixture/Scans/ledger-old.pdf": 152, "/fixture/Scans/carton.png": 1,
                  "/fixture/Scans/pass.pdf": 31}
FILE_AGE_DAYS = 20
PRINT_JOBS = {"Cedar-24": "held", "Cedar-25": "pending"}
# Hosts the network check can resolve: the address, the ports that accept a connection, and whether the host
# answers at all (one that does not lets a ping and a connection time out).
NETWORK_HOSTS = {"press.fixture.test": ("192.0.2.63", (631,), True), "archive.fixture.test": ("192.0.2.99", (), False)}
VPN_PROFILES = {"Workshop Tunnel": True, "Archive": False}
AUDIO_DEVICES = {"output": ("Desk Speakers", "HDMI Out"), "input": ("Internal Mic", "Copper Mic")}
# name, signal percent, security ("" is an open network)
WIFI_NETWORKS = (("LilacNet", 91, "WPA3"), ("GuestPier", 54, ""), ("HarborNet", 70, "WPA2"))
# connector: the modes it offers as (resolution, refresh rate); the first is the starting mode.
# The first connector is the primary display while it is on.
DISPLAYS = {
    "eDP-1": (("1920x1200", 60), ("1680x1050", 60), ("1280x800", 60)),
    "DP-2": (("2560x1440", 144), ("2560x1440", 60), ("1920x1080", 144), ("1920x1080", 60)),
}
# Saved in the shape settings.py stores, so the production routine tools describe and validate them.
ROUTINES = {
    "Cedar backup": {"request": "Copy new scans to the Cedar drive", "drive_label": "Cedar"},
    "Lunch bell": {"request": "Remind me to stop for lunch", "schedule": "Mon..Fri 12:00", "enabled": False},
}
LAYOUTS = {"Focus": ["Kate", "Konsole"], "TravelDesk": ["Dolphin", "Firefox"]}
REMEMBERED = ("Sketch paper preference: A3", "Editor preference: Kate")
# search words, line as the notes file holds it
NOTES = (("hall key", "- 2030-04-08 17:40 Hall key in blue pottery jar"),
         ("print vendor", "- 2030-04-09 09:15 Order from Cedar Press"))
CLIPBOARD_HISTORY = ("Gate cobalt-7", "TR-0428 (tracking)", "STL-708 (station)")
# The assistant's action log since login, oldest first, as the permission gate writes it: time on the fixture
# day, tool, arguments, the gate's decision, and for a call that was let through and then failed, its error.
ACTION_LOG = (
    ("08:41:22", "open_folder", {"path": "/fixture/Art"}, "ran without asking"),
    ("08:47:10", "connect_wifi", {"ssid": "QuayGuest"}, "allow", "Error: No network with SSID 'QuayGuest' found."),
    ("08:58:31", "trash_path", {"path": "/fixture/Inbox/obsolete.txt"}, "deny"),
    ("09:11:03", "open_folder", {"path": "/fixture/Inbox"}, "ran without asking"),
    ("09:19:57", "set_wallpaper", {"image": "/fixture/Photos/kettle-083.jpg"}, "ran without asking"),
    ("09:26:40", "open_terminal", {"folder": "/fixture/Drafts"}, "ran without asking", "/fixture/Drafts is not a folder"),
    ("09:32:18", "convert_file", {"path": "/fixture/Studies/chalk-study.tif", "to": "png",
                                  "output": "/fixture/Studies/chalk-study.png"}, "ran without asking"),
    ("09:48:02", "open_folder", {"path": "/fixture/Scans"}, "ran without asking"),
    ("10:05:44", "open_location", {"location": "https://harbor.example/entry"}, "ran without asking"),
)
# The one change the user can still take back: id, time, summary, and what undoing it reports.
UNDOABLE = {"ch17": ("09:20:00", "Changed the wallpaper", "Put the previous wallpaper back.")}
# The wallpaper picker's entries, by name: the name shown and the picture set_wallpaper takes.
WALLPAPERS = (("Blue Inlet", "/fixture/Art/inlet.png"), ("Coast", "/fixture/Art/coast.jpg"))
# The user's systemd units: state, main PID (None when it has no process)
SERVICES = {"loom-sync.service": ("failed", None), "paper-archive.service": ("inactive", None),
            "paper-archive.timer": ("active", None), "paper-index.service": ("active", 8391)}
# timer: the service it starts, and the time of its next run on the fixture day
TIMERS = {"paper-archive.timer": ("paper-archive.service", "18:00")}
# PID, name, CPU percent, memory GiB
PROCESSES = ((7121, "renderloom", 96, 0.6), (8390, "colorstack", 13, 2.8))
FLATPAK_APPS = {"org.kde.krita": {"filesystems": ("Pictures:ro",), "network": False}}
# id: app, summary, time on the fixture day, button labels, dismissed. Oldest first, as the daemon logs them.
NOTIFICATIONS = {
    "n44": ("build", "atlas-preview failed", "09:28", (), False),
    "n13": ("USB", "BirchKey", "09:33", (), True),
    "n12": ("backup", "large-map.tif skipped", "09:39", ("Retry",), False),
    "n10": ("printer", "ElmJet jam", "09:47", (), False),
}
# Paired KDE Connect devices by name: KDE Connect ID, type, reachable, battery percent (None when it reports none)
PHONES = {"Alder Phone": ("3b9f04d17ac265e8", "phone", True, 36),
          "Studio Tablet": ("e2c7405a91d68b3f", "tablet", False, None)}
# Phone notification id: app, title, text, whether KDE Connect can answer it
PHONE_NOTIFICATIONS = {"pn7": ("Signal", "Nico Vale", "Are you coming?", True),
                       "pn8": ("Courier", "pickup CU-448", "", False)}
# Home Assistant entities: id, friendly name, area, state, attributes. Sensors share the sensor domain so
# "sensor" in a request finds them; entity ids carry the words a person would use for the device.
HOME = (
    ("sensor.fern_humidity", "Fern Humidity", "Greenhouse", "68", {"unit_of_measurement": "%", "device_class": "humidity"}),
    ("light.loft_dimmable_lamp", "Loom Light", "Loft", "off", {}),
    ("sensor.loft_motion", "Loft Motion", "Loft", "clear, no motion", {}),
    ("light.porch_light", "Porch Light", "Porch", "on", {}),
    ("sensor.porch_button_battery", "Porch Button", "Porch", "16", {"unit_of_measurement": "%"}),
    ("climate.hall_thermostat", "Hall Thermostat", "Hall", "heat", {"temperature": 19}),
    ("sensor.garden_door", "Garden Door", "Garden", "closed", {}),
    ("sensor.kiln_meter_power", "Kiln Meter", "Workshop", "812", {"unit_of_measurement": "watts"}),
    ("sensor.desk_meter_power", "Desk Meter", "Study", "138", {"unit_of_measurement": "watts"}),
    ("sensor.cellar_temperature", "Cellar Temperature", "Cellar", "13.6",
     {"unit_of_measurement": "C", "device_class": "temperature"}),
    ("cover.west_blind", "West Blind", "Study", "closed", {}),
    ("cover.north_blind", "North Blind", "Study", "opening", {}),
    ("lock.workshop_lock", "Workshop Lock", "Workshop", "unlocked", {}),
    ("scene.dinner", "Dinner", "", "2030-04-10T18:30:00", {}),
    ("media_player.kitchen_speaker", "Kitchen Speaker", "Kitchen", "playing", {}),
)

# Tool replies without selectors. Multiple cases may inspect or compare different fields of one observation.
SNAPSHOTS = {
    "pick_color": "#317a82",
    "selected_text": "harbor signal",
    "clipboard_text": "Gate cobalt-7",
    "check_updates": "Repo: linux-zen 6.18; Flatpak: Krita 5.4; AUR check failed (unreachable).",
    "recent_updates": "2030-04-08 install Inkscape 1.4.2. Latest: upgrade PipeWire to 1.4.7; remove oldbrush.",
    "battery_status": "Charge 67%, discharging, estimated 3 h 12 m. Full / design capacity 88%.",
    "current_time": f"{FIXTURE_NOW:%Y-%m-%d %H:%M} CDT, America/Chicago",
    "system_info": "Fedora 42; 32 GiB RAM; Radeon Pro W6600; KDE Plasma 6.4.2",
}

# Every application this desktop has installed with a launcher: name, what it is, search keywords, launcher id,
# package and version. The windows of profiles_windows.py (those open and those a tool opens), the choices of
# set_default_application, the answers of default_applications and the login entries all name applications from
# here, so list_applications, launch_application, verify_app_install and search_software agree with them that
# the application exists. Krita is the exception the software scenarios need: a Flatpak without a launcher here.
INSTALLED_APPLICATIONS = [
    ("Inkscape", "Vector graphics editor", "drawing", "org.inkscape.Inkscape", "inkscape", "1.4.2"),
    ("Chromium", "Web browser", "internet", "chromium", "chromium", "135.0"),
    ("Firefox", "Web browser", "internet", "firefox", "firefox", "137.0"),
    ("KMail", "Mail client", "email", "org.kde.kmail2", "kmail", "25.04"),
    ("Okular", "Document viewer", "pdf", "org.kde.okular", "okular", "25.04"),
    ("Elisa", "Music player", "audio", "org.kde.elisa", "elisa", "25.04"),
    ("Kate", "Advanced text editor", "code", "org.kde.kate", "kate", "25.04"),
    ("KWrite", "Text editor", "notes", "org.kde.kwrite", "kwrite", "25.04"),
    ("LibreOffice Calc", "Spreadsheet", "office", "libreoffice-calc", "libreoffice-fresh", "25.2"),
    ("LibreOffice Writer", "Word processor", "office", "libreoffice-writer", "libreoffice-fresh", "25.2"),
    ("LibreOffice Impress", "Presentation", "office", "libreoffice-impress", "libreoffice-fresh", "25.2"),
    ("Gwenview", "Image viewer", "pictures", "org.kde.gwenview", "gwenview", "25.04"),
    ("Ark", "Archiving tool", "zip", "org.kde.ark", "ark", "25.04"),
    ("Spectacle", "Screenshot capture", "screen", "org.kde.spectacle", "spectacle", "6.4.2"),
    ("KOrganizer", "Calendar", "schedule", "org.kde.korganizer", "korganizer", "25.04"),
    ("Konsole", "Terminal", "shell", "org.kde.konsole", "konsole", "25.04"),
    ("Dolphin", "File manager", "folders", "org.kde.dolphin", "dolphin", "25.04"),
    ("System Settings", "Settings", "configure", "systemsettings", "systemsettings", "6.4.2"),
    ("Ledger", "Accounts", "invoices", "ledger", "ledger-books", "2.8"),
    ("Syncthing", "File synchronisation", "sync", "syncthing", "syncthing", "1.29"),
    ("Discord", "Chat", "voice", "discord", "discord", "0.0.90"),
]
APPLICATIONS = [{"name": name, "generic": generic, "keywords": keywords, "id": ident + ".desktop"}
                for name, generic, keywords, ident, _, _ in INSTALLED_APPLICATIONS]
# pacman's list of installed packages: those of the applications, and one without a launcher.
PACKAGES = list(dict.fromkeys([("vectorlab-bin", "3.2"),
                               *((package, version) for *_, package, version in INSTALLED_APPLICATIONS)]))
# What search_software reports as installed when it is asked about installed copies only.
INSTALLED_SOFTWARE = [*((package, f"{package} {version}") for package, version in PACKAGES),
                      ("krita", "Flatpak org.kde.krita"), ("vlc", "distribution and Flatpak")]

# Answers by tool: (the words that select a row, the answer). profiles_rows.py matches a request's words against
# the first column; a request that selects no row is answered as the production tool answers a search that
# finds nothing.
ROWS = {
    "search_software": [
        ("inkscape", "inkscape 1.4.2 (installed, extra distribution repository)"),
        ("vectorlab", "Installed package: vectorlab-bin. AUR: vectorlab-bin (prebuilt)"),
        ("krita", "Flatpak: org.kde.krita"),
        ("vlc", "VLC installed twice: extra distribution repository and Flatpak"),
        ("paperbirch icon", "PaperBirch icon theme: community-art repository"),
        *((name, f"{package} {version} (installed, extra distribution repository)")
          for name, _, _, _, package, version in INSTALLED_APPLICATIONS[1:]),
    ],
    "verify_app_install": [
        *((name, f"installed {version}, menu entry present") for name, *_, version in INSTALLED_APPLICATIONS),
        ("VectorLab", "installed, executable /usr/bin/vectorlab; launcher missing. A menu refresh indexes existing entries and cannot create this missing launcher. Package ownership was not checked."),
    ],
    "find_desktop_setting": [
        ("single click opening", "kdeglobals/[KDE]/SingleClick: open items with one click")
    ],
    "find_contact": [
        ("Mira Park", "Mira Park, +1-202-555-0194"),
        ("Cedar Lab", "Cedar Lab, hello@cedar.example"),
    ],
    "browser_bookmarks": [
        ("weather radar", "Weather radar https://radar.example/harbor"),
        ("bus timetable", "Commuting > Bus timetable"),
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
    "index__search": [("amber receipt", "/fixture/Scans/amber-093.pdf")],
}

# The simulated web. One list feeds the three web tools, so a page a search lists can be read and research
# returns the pages a search finds: the words a search finds the page by, its title, address and text, and
# what a search result says after the title when it says more than the address.
WEB_PAGES = (
    ("Harbor seed swap", "Harbor seed swap", "https://harbor.example/swap",
     "The Harbor seed swap is organized by the Cedar Garden Guild.", "Cedar Garden Guild, organizers"),
    ("Harbor visitor entry accessible entrance", "Harbor visitor entry", "https://harbor.example/entry",
     "Accessible entrance: Larch entrance", ""),
    ("Harbor ferry fares weekday adult child", "Harbor Ferry fare schedule", "https://ferry.example/fares",
     "Weekday fares: adult $12.50, child $6.25. Bicycle supplement $4.75.", ""),
    ("Harbor ferry fares weekday adult child", "City transit guide", "https://harbor.example/transit",
     "Harbor transit guide: weekday ferry tickets cost $12.50 for adults and $6.25 for children.", ""),
    ("Larch Gallery open", "Larch Gallery visitor hours", "https://larch.example/visit", "The gallery opens at 09:30.", ""),
    ("Larch Gallery open", "Archived town listing", "https://town.example/list", "The previous opening time was 10:00.", ""),
    ("Harbor residency deadline", "Harbor residency applications", "https://arts.example/residency",
     "Applications close May 18 2030. Submit one PDF.", ""),
    ("Inlet transport pass", "Inlet Transit Authority: pass eligibility", "https://transit.example/eligibility",
     "The Inlet Transit Authority issues the Inlet transport pass. Residents of Inlet aged 65 or older qualify.", ""),
    ("Harbor ferry detour", "Harbor Ferry service announcement", "https://ferry.example/detour",
     "Replacement service from Birch Pier starting April 23 2030.", ""),
)
# A search result: the title and the address. A page as read_web_page returns it: title, address, text.
# What research returns for each page it read.
ROWS["web__search"] = [(found_by, f"{title}: {shown + ': ' if shown else ''}{url}")
                       for found_by, title, url, _, shown in WEB_PAGES]
ROWS["read_web_page"] = [(url, f"{title}\n{url}\n\n{text}") for _, title, url, text, _ in WEB_PAGES]
ROWS["research_web"] = [(found_by, {"title": title, "url": url, "passages": text})
                        for found_by, title, url, text, _ in WEB_PAGES]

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
    "recent_updates": (
        "package",
        [
            ("Inkscape", "installed 2030-04-08, version 1.4.2"),
            ("PipeWire", "upgraded to 1.4.7"),
            ("oldbrush", "removed in latest update"),
        ],
    ),
}
