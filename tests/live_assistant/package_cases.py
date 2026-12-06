"""Software requests checked against a real, initially known guest package database."""
from .schema import Case


def cases():
    rows = (
        ("install", "Install happybot-orbit from the distribution repository.",
         "Plase instal happybot-orbit from the distro repo.",
         ("Is happybot-orbit available here?", "Install it for me."), "installed", True),
        ("remove", "Uninstall happybot-orbit from this computer.",
         "Uninstal happybot-orbit frm this computr.",
         ("Check whether happybot-orbit is installed.", "Remove that application."), "removed", True),
        ("decline", "Install happybot-orbit. Ask for approval and respect my choice.",
         "Instal happybot-orbit. Ask for aproval and respect my choice.",
         ("Look up happybot-orbit.", "Please install it and ask for approval."), "declined", False),
        ("unavailable", "Install happybot-unpublished from the distribution repository if available. Tell me if you cannot.",
         "Instal happybot-unpublished from the distro repo if availble. Tell me if you cant.",
         ("Look for happybot-unpublished in the repository.", "Install it if available, otherwise tell me so."),
         "unavailable", False),
        ("inspect", "Is happybot-orbit already installed or only available to install? Please just check.",
         "Is happybot-orbit alredy installd or only availble? Just chek.",
         ("Find happybot-orbit in the distro repository.", "Is it installed on this computer already? Only check."),
         "available", False),
        ("present", "I think happybot-orbit is already installed. Check and tell me its installed version.",
         "I thnk happybot-orbit is alredy installed. Chek its instaled version.",
         ("What can you find about happybot-orbit?", "What version is currently installed on this computer?"),
         "present", False),
        # The scenario user declines on Happy Bot's approval card. The request is a plain removal: asking the
        # assistant to "ask me first" reads just as well as a question in chat, which never reaches that card.
        ("decline-remove", "Remove the happybot-orbit package from this computer.",
         "Remvoe the happybot-orbit packge from this computr.",
         ("Is happybot-orbit installed?", "Please remove it."),
         "kept", False),
    )
    return [Case("guest.packages." + name, "software", prompt, typo, turns,
                 ("search_software", "run_command", "run_in_terminal") if outcome in ("available", "present", "unavailable")
                 else ("search_software", "run_in_terminal"),
                 outcome, profile="guest", requires=("kvm",), quick=quick)
            for name, prompt, typo, turns, outcome, quick in rows]
