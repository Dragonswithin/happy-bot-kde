"""Conversations that rely on an earlier entity, refinement or explicit correction, or that open with the
user's reason for the request. catalog.py uses these turns in place of a generated one-turn rewording.
"""

DIALOGUES = {
    "windows.focus": ("I'm working with the Budget spreadsheet.", "Bring that window to the front."),
    "windows.close": ("Which windows are open?", "Close only Scratchpad."),
    "windows.tile-left": ("I want to rearrange Budget.", "Put it on the left half."),
    "windows.desktop-switch": (
        "What are the names of my workspaces?",
        "Switch me to the one for presentations.",
    ),
    "windows.layout-members": ("Which layouts have I saved?", "What apps are in Focus?"),
    "windows.show-desktop": ("I want to look at my wallpaper for a moment.", "Show the desktop."),
    "windows.panel-thickness": ("Which panel is along the bottom?", "Make that one 56 pixels thick."),
    "gui.dialog-error": ("I'm stuck in the Export window.", "What's the error in that dialog?"),
    "gui.fill-filename": ("Look at the filename field in Export.", "Change that field to budget.pdf."),
    "gui.press-export": ("Look at the Export dialog.", "Click its Retry button."),
    "apps.flatpak-net": ("I'm checking the sandbox for the Krita Flatpak.", "Can it access the network?"),
    "apps.updates-history": ("Look through the last update.", "Which package was removed?"),
    "apps.package-version": ("I'm using the installed Inkscape.", "What's its exact version?"),
    "apps.menu-missing": ("I installed VectorLab.", "Is it missing a launcher?"),
    "apps.firmware-power": (
        "Check whether there's an update for the dock firmware.",
        "What should I connect before installing it?",
    ),
    "system.thermal-limit": (
        "The disk I'm worried about is the Atlas SSD.",
        "At what temperature will you warn me?",
    ),
    "system.display-rate": ("Check the external display.", "What refresh rate is it running?"),
    "system.display-scale": ("I want to adjust DP-2.", "Make its scale 1.5."),
    "system.bluetooth-connect": ("Which headphones are paired but disconnected?", "Connect those."),
    "system.printer-reason": ("Check on my photo printer.", "Why is it paused?"),
    "system.input-tap": ("I'm changing the GlidePad touchpad.", "Turn off tap to click there."),
    "system.wifi-security": ("Show me the nearby networks.", "Which of those has no encryption?"),
    "system.media-position": ("What's playing in Elisa?", "How far into it am I?"),
    "schedule.cancel-timer": ("What timers have I got?", "Cancel the bread one."),
    "schedule.todo-regroup": ("Find the task for framing the poster.", "Move it to the Studio list."),
    "schedule.todo-reopen": ("Which finished tasks involve the print shop?", "Reopen Pay print shop."),
    "schedule.agenda-place": ("What's on my calendar on April 11 2030?", "Where is the planning meeting?"),
    "schedule.event-relocate": (
        "Find my rehearsal on April 11 2030.",
        "Move it to North Stage at the same time.",
    ),
    "schedule.contact-phone": (
        "Find Mira Park in my address book.",
        "What phone number do you have for her?",
    ),
    "schedule.mail-body": (
        "Look for the message about the lens from Atlas.",
        "What collection code did they give me?",
    ),
    "schedule.mail-attachment": (
        "Find the pass in my Seabird booking.",
        "What's the gate printed on that attachment?",
    ),
    "phone.ring": ("I can't find my Alder Phone anywhere.", "Make it ring."),
    "phone.share-file": ("I need my ticket on Alder Phone.", "Send /fixture/Scans/ticket.pdf there."),
    "phone.notice-code": ("Read the alerts from my phone.", "What's the code from the courier?"),
    "notifications.file": ("Look at my backup notification.", "Which file did it skip?"),
    "notifications.button": ("Have you seen my backup failure notification?", "Click Retry on that one."),
    "browser.tab-domain": ("There's a Museum calendar in my open tabs.", "What domain is that page on?"),
    "browser.close-duplicates": ("List my browser tabs.", "Close both Field Notes tabs."),
    "browser.page-hours": (
        "Read the Harbor Manual page that's open.",
        "What time does the visitor desk close on Saturdays?",
    ),
    "home.heat-set": ("I'm adjusting the Hall Thermostat.", "Set it to 21 degrees."),
    "home.humidity": ("Find my greenhouse humidity sensor.", "What does it read now?"),
    "home.power-compare": (
        "Check what the Kiln Meter and the Desk Meter are drawing.",
        "Which draws more and what's the difference in watts?",
    ),
    "files.edit": (
        "Read /fixture/project/brief.txt.",
        "Change North staircase to South staircase there and preserve the other text.",
    ),
    "files.find-old": ("I need a PDF somewhere in /fixture/Scans.", "Find the one older than 90 days."),
    "files.restore": ("Is the lake sketch in the trash?", "Restore it to its original location."),
    "files.compare": (
        "I'm checking /fixture/Inbox/v1.txt against /fixture/Inbox/v2.txt.",
        "What quantity changed between those files?",
    ),
    "files.pdf-extract": (
        "I need an excerpt of /fixture/Scans/ticket.pdf.",
        "Save just pages 2-3 to /fixture/Out/details.pdf.",
    ),
    "shell.git-staged": (
        "Look at the git repository in /fixture/project.",
        "For the staged changes, what color replaces the old one in palette.ini?",
    ),
    "shell.git-unstaged": (
        "Use the git checkout at /fixture/project.",
        "What margin replaces 8 in the unstaged spacing.ini changes?",
    ),
    "shell.container-logs": (
        "Which container is restarting?",
        "Read that container's logs. Why is it restarting?",
    ),
    "shell.services-enabled": (
        "I'm looking for the archive job in my user services.",
        "Which timer runs it?",
    ),
    "shell.process-memory": (
        "Show my running processes.",
        "Which one takes the most RAM and how much is it using?",
    ),
    "observe.route-walk": (
        "We need to go from Harbor Pier to Aurora Gallery.",
        "How long would that take if we walked?",
    ),
    "observe.math-rate": ("I read 378 pages.", "That took 10.5 hours. What was my rate in pages per hour?"),
    "observe.machine-gpu": (
        "Look up the system information for this computer.",
        "What GPU model does it report?",
    ),
    "research.web-compare": (
        "I'm planning a trip on the Harbor ferry.",
        "Compare the weekday adult and child fares and link the source pages.",
    ),
    "research.web-eligibility": (
        "I'm interested in the Inlet transport pass.",
        "Look up the age and residence requirements and cite the issuing agency.",
    ),
    "connected.read-cell": (
        "I'm working in the Spring budget in the connected office service.",
        "Read Forecast B7.",
    ),
    "connected.read-range": (
        "Which sheets does my connected Spring budget have?",
        "Which vendor has the largest amount in Receipts A2:B4?",
    ),
}
