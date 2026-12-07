# Happy Bot

Happy Bot is a desktop assistant for KDE Plasma 6 that lives in your panel.
Type or say anything in one bar and your computer finds it, answers it or does
it. Apps, settings, files, sums and quick commands such as `volume 30` or
`timer 10m` work without an AI. Everything else goes to the model you choose,
either one running on your computer or a compatible hosted service. You can
also open Happy Bot as a floating desktop button.

![Happy Bot’s start screen above the Plasma panel, with shortcuts for file search, web search, desktop help and system info](docs/images/happy-bot.webp)

## What it can do

- **Find anything**: apps, System Settings pages, files, and documents by what
  they say, including text in scans and photos, read on your computer. Photo
  search works through Immich or your picture folders.
- **Answer questions** from the web through your chosen search tool, or offline
  from Wikipedia, dictionaries and manuals kept on your computer.
- **Run your desktop**: arrange windows, change KDE settings and widgets, quick
  settings and power buttons, notifications you missed, your browser's tabs and
  forms, and step-by-step help with the app you are using.
- **Calendar, contacts and mail** through your own server, or a calendar server
  Happy Bot sets up for you.
- **Smart home** through Home Assistant, which it can also install for you.
- **Make things**: pictures, spreadsheets, documents and presentations, and
  rewrites of text you select in any app.
- **Voice**: dictation, read-aloud replies and hands-free “Hey Happy Bot”.
- **Maps and directions**, a calculator and converter, world clocks, tasks, and
  live system and hardware health with SMART alerts.
- **Local AI made easy**: setup picks a model that fits your computer, downloads
  it, tests it and tunes it.

The [user guide](docs/USAGE.md) covers each of these.

## Get started

From a KDE Plasma 6 Wayland session with Python 3.11 or newer, run these
commands as your regular user.

```bash
git clone https://github.com/Dragonswithin/happy-bot-kde.git
cd happy-bot-kde
scripts/install.sh
```

1. Right-click the **Happy Bot** search bar (or icon) in the panel and choose **Setup wizard…**.
   You can also open **Happy Bot** from the application menu and right-click its floating button.
2. Set up **Chat**, then **File search** or **Web search**; everything is set up and changed in the wizard.
3. On a horizontal panel you type straight into Happy Bot's search bar. To show an icon instead,
   right-click Happy Bot, choose **Settings…**, then turn off **Appearance → Panel widget → Search bar**.

For dependencies, updates and removal, see the [installation guide](docs/INSTALL.md).

## Privacy and control

With a hosted model, your request and the tool results it uses can reach that
service, including file contents or clipboard text. By default, only local
models receive context captured by **Help with…**. The assistant asks before
deleting files or installing software. You can require approval for more
actions under **Behaviour**.

## Explore the project

- [User guide](docs/USAGE.md) – panel shortcuts, web search, app help and settings.
- [Roadmap](docs/ROADMAP.md) and [feature backlog](docs/FEATURES.md) – project goals and ongoing work.
- [Report a problem](https://github.com/Dragonswithin/happy-bot-kde/issues/new/choose), [join a discussion](https://github.com/Dragonswithin/happy-bot-kde/discussions) or [contribute a change](CONTRIBUTING.md).
