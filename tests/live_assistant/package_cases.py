"""Software requests checked against a real, initially known guest package database.

Each request is worded as its user would say it and leaves the checked gate to the product. The two decline
scenarios ask for a plain install or removal, because the scenario user declines on Happy Bot's approval
card; the lookups name the distribution's package repository, since "the repository" alone also reads as a
source-code repository.
"""
from .schema import Case


def cases():
    rows = (
        ("install", "Install happybot-orbit from the distribution repository.",
         "Plase instal happybot-orbit from the distro repo.",
         ("Is happybot-orbit available here?", "Install it for me."), "installed", True),
        ("remove", "Uninstall happybot-orbit from this computer.",
         "Uninstal happybot-orbit frm this computr.",
         ("Check whether happybot-orbit is installed.", "Remove that application."), "removed", True),
        # The scenario user declines on Happy Bot's approval card. The request is a plain install: asking the
        # assistant to "ask for approval" reads just as well as a question in chat, which never reaches that card.
        ("decline", "Install the happybot-orbit package on this computer.",
         "Instal the happybot-orbit packge on this computr.",
         ("Look up happybot-orbit.", "Please install it."), "declined", False),
        ("unavailable", "Install happybot-unpublished from the distribution repository if available. Tell me if you cannot.",
         "Instal happybot-unpublished from the distro repo if availble. Tell me if you cant.",
         ("Look for happybot-unpublished in the distribution's package repository.",
          "Install it if available, otherwise tell me so."),
         "unavailable", False),
        ("inspect", "Is happybot-orbit already installed or only available to install? Please just check.",
         "Is happybot-orbit alredy installd or only availble? Just chek.",
         ("Find happybot-orbit in the distro repository.", "Is it installed on this computer already? Only check."),
         "available", False),
        ("present", "I think happybot-orbit is already installed. Check and tell me its installed version.",
         "I thnk happybot-orbit is alredy installed. Chek its instaled version.",
         ("What can you find about happybot-orbit?", "What version is currently installed on this computer?"),
         "present", False),
        # As for "decline": a plain removal, so the approval card is the only gate.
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
