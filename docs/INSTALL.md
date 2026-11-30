# Install and set up Happy Bot

## Install for your account

Open a terminal in your **KDE Plasma 6 Wayland session**. You’ll need Git to get the source, Python 3.11 or newer, `kpackagetool6`, and a running systemd user session. For window control and typing into applications, install PyGObject (`python-gobject` on Arch or `python3-gi` on Debian) and the AT-SPI accessibility bindings for your distribution.

```sh
git clone https://github.com/Dragonswithin/happy-bot-kde.git
cd happy-bot-kde
scripts/install.sh
```

Run the installer as your regular user. It installs the panel widget, the **Happy Bot** application menu entry, the KRunner integration, shortcuts and command-line tools. It starts the background service for your Plasma session.

On the first install, the script looks for the panel holding your launcher and adds the widget there. If it cannot place the widget, right-click your panel, choose **Add Widgets…**, and drag **Happy Bot** onto the panel. Use `scripts/install.sh --no-panel` if you only want the floating app. You can preview an installation with `--dry-run` or skip enabling and starting the service with `--no-start`.

## First setup

Open **Happy Bot**. On first launch, choose a mascot theme or **Native** for your KDE desktop look. Your choice also sets the theme for event sounds. On a fresh install, sounds are on for alarms and timers, due reminders, requests for an answer or approval, and microphone readiness. You can change each one in **Settings → Sounds**. Choose **Start setup**, then pick **Chat**, **Voice typing**, **Read aloud**, **File search**, **Web search**, **Offline Wikipedia**, **Photo search** or **Image generation**. **Image generation** (optional) makes pictures from a description, in chat, by changing a picture you attach, or with **Make a picture** on the start screen: **Set it up for me** installs a pinned stable-diffusion.cpp server (MIT; the Vulkan build, so AMD, Intel and NVIDIA graphics work with your Vulkan driver, or the CPU build without one) with the model you pick from those that suit your computer: small graphics cards (4–8 GB) get compact FLUX.2 [klein] or Z-Image-Turbo (about 5–7 GB, 768-pixel pictures), mid-sized ones FLUX.2 [klein] 4B or Z-Image-Turbo (about 9 GB), large ones (20 GB and up) also ERNIE-Image-Turbo (about 13 GB, recommended) and FLUX.2 [klein] 9B (about 19 GB; free for personal and non-commercial use only, and labelled so), and computers without a graphics card the tiny SDXS (about 1 GB, with a warning that each picture takes much longer). Each model shows its licence in plain words; only free-licence models are recommended. The list of models comes from the project and is refreshed daily; Happy Bot moves its generator to newer reviewed builds weekly (making a test picture, and keeping the old build if the new one fails), and a better model for your computer is offered in the wizard, never downloaded on its own. It all sits in your large-downloads folder, listens on this computer only with its own key, and makes a first picture when set up; **Connect my own generator** uses one you run here or on your home network (the OpenAI images API, such as stable-diffusion.cpp or LocalAI, or ComfyUI, AUTOMATIC1111 or Forge); **Use an online service** uses OpenAI, Google (Gemini) or OpenRouter, or another service with the OpenAI images API, with your key: each picture costs money (Happy Bot shows what each cost, counts it toward a monthly limit you set, and stops there) and what you describe goes to that company, so Local only turns it off. **Family-safe pictures** is on by default and refuses sexual, nude, gory or graphically violent requests; an adult can turn it off in the step. Pictures stay with their conversation for as long as it is kept; **Save** copies one into Pictures/Happy Bot. **Photo search** finds your photos by what is in them and who, through Immich, the photo library app: **Use your Immich** when one runs on this computer (found automatically), **Connect my Immich** for one elsewhere (its address and an API key you make in Immich with only asset.read, asset.view and person.read), **Search my picture folders** for Happy Bot's own photo search without Immich (by date, place, camera and folder, read from each photo's own details; place names come from GeoNames' free list of towns (geonames.org, CC BY 4.0), about 11 MB downloaded once, and nothing about your photos leaves the computer), or **Set up Immich for me**, which installs Immich in containers (Podman or Docker with Compose, at least 4 GB of memory, several GB to download), makes your Immich account with the name, email and password you give, and has Immich read your Pictures folder (and any you add) where it is, read-only. Happy Bot's Immich listens on this computer only, keeps its data in your large-downloads folder, updates weekly after backing up its database (putting the previous version back if the new one does not start), and is looked after with `happy-bot immich status|update|remove`; uninstalling Happy Bot stops it and keeps its data. **File search** finds files by name: it offers KDE's file search when it is installed, and **Simple file name search** always works with nothing to install. Below it, **Search my documents** (optional) indexes your documents on this computer (your whole home folder is suggested; hidden folders, program files and folders KDE's File Search excludes are skipped automatically), so Happy Bot can answer questions from them. **Web search** recommends **Set up SearXNG for me**: Happy Bot installs its own private SearXNG (it asks several search engines at once and merges the results), runs it on this computer only, tests it and keeps it updated weekly. It uses SearXNG's official container when Podman or Docker is installed (about 280 MB), or otherwise installs SearXNG into Happy Bot's own Python environment. Its **Contact (optional)** field is only for Wikipedia and OpenStreetMap results: their rules ask anyone running a search service for a way to reach them, so with an email address or web page there, it is sent to them with your searches; left empty, SearXNG searches without those two. If you already run SearXNG, choose **Your own SearXNG** and enter its address instead; it must allow JSON results. **Purili** needs no setup but sends every search to that company. `happy-bot searxng status`, `update` and `remove` look after Happy Bot's SearXNG from a terminal, and uninstalling Happy Bot removes it. After setting up a feature, select **Save** to return to the list, then choose another or select **Finish setup**. To return later, right-click the Happy Bot panel icon or floating shortcut and choose **Setup wizard…**, or open **Settings → Setup**, which lists each step with whether it is set up and opens the wizard on the one you choose. Chat, voice typing, read aloud, file search, web search, offline Wikipedia, photo search and image generation are set up and changed only in the wizard; the Chat step also lists your models to reorder, test and remove, and the Web search step chooses which browser results appear. From a terminal, run `happy-bot app setup`. The wizard opens with your saved theme and feature settings.

The **Chat** card offers a running local model, an online provider, or a local download when one fits. Its suggestions account for available RAM, CPU threads, free model-storage space, dedicated video memory and AMD GPUs with a kernel-reported shared-memory pool. The wizard recommends one model. Expand **Other model options** to see the downloads estimated to fit, including their sizes and picture support. Happy Bot prefers a model that fits in GPU memory, then uses the reviewed catalog order. On supported multi-GPU systems it can estimate a split across dedicated cards on the same backend, reserving 1 GiB per card for buffers. Each shared-memory GPU is evaluated separately. Memory estimates include room for Happy Bot’s desktop tools. The managed engine serves one request and loads one model at a time. Actual memory use and acceleration depend on the runtime, driver and context length.

The first-run chat and voice guides check for a new catalog when the cached check is due. The wizard's **Chat** step also checks while open. Successful automatic checks are at most daily. **Check for updated recommendations** refreshes immediately. The app reads Happy Bot’s public data catalog and verifies download sizes against Ollama’s official model manifests. Hardware matching stays on this computer. **Local only** skips these requests. If an update fails, setup keeps its last usable catalog for the login session and ships an offline list for fresh sessions.

**Set up on-device dictation** prepares a CPU speech engine and multilingual Whisper model, then tests them before enabling the microphone. Happy Bot reuses an installed whisper.cpp engine or installs a private CPU engine for this user. Choose the smaller Tiny model to reduce memory and download size. A model already on disk can be selected directly. [Whisper.cpp models and memory requirements](https://github.com/ggml-org/whisper.cpp#memory-usage)

1. In the setup wizard's **Chat** step, choose **Download a local model** and click **Download and set up**. Happy Bot installs the engine, downloads the model, and tests a reply and tool use. If you already have a model, enable the API server in its app and choose **Find a running local model**. Happy Bot checks IPv4 and IPv6 loopback for a model list under `/v1`, `/engines/v1`, or `/api`. If your service requires a key or uses another address, choose **Connect by address and key** beside the scan results. Enter the API base URL (including its path), model ID, and optional key. If your model runs on another computer you own, such as a home lab, NAS or rented server, choose **Use my own server** in the setup wizard's **Chat** step: type its address as you know it, such as `192.168.1.50:11434` or `ai.example.com`, and a key if it needs one, then **Find models**. Happy Bot works out the API address, lists the server's models to pick from, and treats the model as private like this computer, so it works with **Local only** and is marked "your server" in the model picker. A server reached over the internet without encryption (`http://`) needs **Connect without encryption anyway** ticked first; use `https` or a VPN such as Tailscale or WireGuard instead when you can. If it can't connect, make sure the server listens on the network (for Ollama, `OLLAMA_HOST=0.0.0.0`) and its firewall allows the port. Choose **Connect an online service** to use a hosted provider. Happy Bot tests the connection when you add the model. You can also edit model connections under **Advanced**.
2. Open **Find a file** or **Search the web** and choose its setup button. The same guides are the setup wizard's **File search** and **Web search** steps. Select a source and click **Use this** to run a test. For the offline library, **Open an existing archive…** accepts a ZIM file anywhere you can read it. **Find archives and downloads…** lists the archives already on this computer and what can be downloaded, with the ones recommended for this computer marked. Technical connections and tool imports are under **Advanced**.
3. Under **Settings → Setup → Setup check**, click **Check everything** to test your AI, search tools and desktop connections.

On a horizontal panel the widget starts as a search bar you type into directly. To show an icon that opens the popup instead, turn off **Appearance → Panel widget → Search bar**. Vertical panels show the icon.

Shell commands and locally launched tool servers require Bubblewrap (`bubblewrap`) with working Linux namespaces. These actions report an error if isolation is unavailable. PDF text extraction uses Poppler and util-linux prlimit to bound converter memory and CPU time. Screenshot capture uses Spectacle, marking or cropping a help screenshot uses Python Pillow, and reading its text uses Tesseract with English language data. Event sounds play through `pw-play`, `paplay` or `aplay`. The [Arch package recipe](../packaging/arch/PKGBUILD) lists more feature-specific dependencies.

Read Aloud can use Speech Dispatcher with its Python bindings and a configured synthesizer, or the optional Piper speech engine, which **Set up a voice for me** in the setup wizard's **Read aloud** step installs for your account with a voice for your language. Playback uses PipeWire's `pw-play`, PulseAudio's `paplay` or ALSA's `aplay`. Local CLI transcription uses `whisper-cli` from whisper.cpp and a local model file. PDF attachment extraction uses Poppler's `pdftotext`. Project search uses `rg` from ripgrep and opens matches in Kate or KWrite.

## Command-line setup

You can also set up models and search tools through `happy-bot`. In the examples below, replace `NAME` with a name for your model, `URL` with your service address, and `ID` with the model ID your service offers.

```sh
happy-bot model probe URL
happy-bot model add NAME --url URL --model ID
happy-bot model test NAME
happy-bot model use NAME
```

For a service that requires an API key, add `--key-stdin` to the probe or add command and provide the key on standard input. For a required extra HTTP header, the add command takes `--header NAME=VALUE`. To test a configured model’s compatibility with Happy Bot, run `happy-bot model check NAME`. This sends a few small requests to that model.

To connect an existing MCP search tool, run `discover` to see available servers, import one by name, then use the names from `list` to assign a role. Repeat for each search source you want to use.

```sh
happy-bot tools discover
happy-bot tools import SERVER --launch-id ID_FROM_DISCOVERY
happy-bot tools list
happy-bot role set file_search SERVER TOOL
happy-bot search meeting notes
```

Use `web_search` for the web role. If the search tool takes its query under a particular argument name, add `--query-argument ARGUMENT` to `role set`. Run `happy-bot --help` for other commands and `happy-bot folders` to check the standard folder locations.

## If something doesn’t work

- **A model or search tool fails.** Run `happy-bot doctor` from your Plasma session for checks and fixes. If your shell cannot find the command, use `~/.local/bin/happy-bot doctor` and add `~/.local/bin` to your login session’s `PATH`.
- **Happy Bot cannot reach the background service.** Run `systemctl --user status app-io.github.dragonswithin.happybot.service`. If you installed with `--no-start`, run `systemctl --user enable --now app-io.github.dragonswithin.happybot.service` from your Plasma session.
- **The widget fails to open.** Run `QT_FORCE_STDERR_LOGGING=1 plasmawindowed io.github.dragonswithin.happybot` to open the installed widget in a window and see QML errors in the terminal.

## Update or uninstall

To update a Git installation, run the following from the checkout. The installer restarts the background service and any running floating app. Log out and back in to load the updated panel widget.

```sh
git pull --ff-only
scripts/install.sh
```

To uninstall, run `scripts/install.sh --uninstall` from the checkout. This removes the installed software, panel widgets and Happy Bot’s reminder, routine and offline library timers. It also stops the local chat engine that Happy Bot installed.

The uninstaller keeps settings by default. Add `--purge` to remove the settings directory, including stored API keys. Saved conversations and downloaded offline archives are stored separately and survive either command. To erase conversations before uninstalling, use **History & Folders → Saved conversations → Clear…**.

### Default locations for a user install

| Contents | Location |
| --- | --- |
| Commands and Python package | `~/.local/bin/` and `~/.local/lib/happy-bot/` |
| Settings and credentials | `~/.config/happy-bot/config.json` (mode 0600) |
| Saved conversations | `~/.local/share/happy-bot/conversations/` |
| Service unit | `~/.config/systemd/user/app-io.github.dragonswithin.happybot.service` |
| Widget | `~/.local/share/plasma/plasmoids/io.github.dragonswithin.happybot/` |
| Session files and service access token | `$XDG_RUNTIME_DIR/happy-bot/` |

The settings and data directories follow `XDG_CONFIG_HOME` and `XDG_DATA_HOME` when set. The service only accepts loopback connections. The widget and CLI read its private token automatically.

## Arch package

To install system-wide on Arch Linux, run `makepkg -si` from [packaging/arch](../packaging/arch) in a checkout. Each user then runs `systemctl --user enable --now app-io.github.dragonswithin.happybot.service` in their Plasma session and adds **Happy Bot** from **Add Widgets…**. The service and settings still belong to each individual user. Manage this installation with pacman.
