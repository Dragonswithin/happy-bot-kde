# Happy Bot: Product Goal And Roadmap

This document is the authoritative statement of what this project is for and
the order in which it gets built. It replaces any earlier "chat sidebar with a
pluggable backend" plan. Read it before proposing or starting work.

## Product Goal

A search bar on the Plasma panel, next to the application launcher. The user
types anything and the computer does it or answers it.

Four properties define the product. All are required:

1. **One bar, any request.** The same field finds a file, answers a question
   from the web, changes a setting, arranges windows, or drives another
   application. The user never picks a mode.
2. **Any AI.** The model is a user choice, local or hosted with an API key,
   never a project assumption.
3. **Uses what the user already has.** File and document search goes through
   the user's existing local search/RAG index. Web answers go through the
   web-search tool the user already configured. These arrive as tools the
   assistant connects to (MCP servers), not as code copied into this repo.
4. **One app.** One install command, one first-run setup, one settings page,
   one thing to uninstall. The daemon, tool servers and model connection are
   internal details the user never has to start, wire or debug separately.

A build that only chats, or that works only after hand-editing several
services' configuration, is not "usable" for this project.

The configured chat model interprets free-form requests, chooses tools and writes the answer.
When acceptance testing exposes a failure, inspect the schema, the arguments selected by the model,
the tool result and the resulting state. Improve the tool or correct a faulty test fixture when the
evidence warrants it. Record model mistakes as such. Preserve first attempts and use new wording
to verify that a fix applies beyond the original example. See the [live assistant testing guide](ASSISTANT-TESTS.md) for failure triage, human-input deferrals and resuming a frozen matrix.

How acceptance is judged (the maintainer, 2026-12-06). The gate is a small set of real requests, the
acceptance scenarios below plus everyday ones, about thirty in all, run on the real tools in the throwaway
desktop, five runs each, judged by what actually changed on the machine. A request passes when it works in
at least four of five runs. The large simulated-desktop matrix is no longer a gate: it is a measurement
(`scripts/test_assistant.py measure`) that asks every request several times in its clear wording with the
product's own step allowance and reports how often it works, by request and by tool, worst first. Fix what
ranks worst. The reasons: on that day most failed checks were the tests' fault (a hand-written copy of about
200 tools and graders of wording), one pass took three to four GPU hours, and a model that samples its
replies passes a single run by luck as often as by quality. Status: the measurement exists; the gate is
being built on the guest lane ([ASSISTANT-GUEST.md](ASSISTANT-GUEST.md)). The gate runs on the local model;
when it passes there, it runs once on a hosted one (`claude-opus-5-5`), which sends the synthetic test
requests and Happy Bot's tool descriptions to Anthropic and is billed (the maintainer, 2026-12-06). Any
further hosted pass needs the maintainer's say.

### Acceptance Scenarios

"Usable" means these work typed into the panel bar, on a local model and on a
hosted one, on a machine set up only through the installer and first-run
setup:

- "tax return 2025 pdf" shows matching files from the user's index as they
  type, with no model call; Down then Enter (or a click) opens one. Plain
  Enter always sends the text to the assistant, so the same key never means
  two things.
- "Find the notes where I wrote about the fence quote." (index search through
  the model, results are openable)
- "What happened in the news today about X?" (configured web-search tool,
  answer with links)
- "Put Firefox on the left half and Konsole on the right."
- "Turn the volume down to 30% and enable dark mode."
- "What is using all my disk space in Downloads?" (reads, then answers)
- "Connect to the Wi-Fi network named X." / "Switch to the external monitor only."
- "Rename the screenshots on my desktop by date." (previews, asks, then does it)
- "Summarise what is on my clipboard and put the summary back on it."
- "Click Save in this dialog." / "Type my address into the focused field."
  (through the application's accessibility tree and the desktop input portal)

## What The Earlier Plan Got Wrong

- **Scope.** It planned provider adapters, SSE streaming and a settings dialog,
  and nothing that acts on the system. No agent loop, no tools, no approval.
- **Qt facts.** This machine runs Plasma 6.8.3 on **Qt 6.12.0**, and
  `qt6-websockets` **is installed** (`/usr/lib/qt6/qml/QtWebSockets`). The
  "Qt 5.15, no QtWebSockets" finding came from the wrong `qmake`.
- **QML networking.** `QNetworkAccessManager` is a C++ class and is not
  available in QML. QML has `XMLHttpRequest` and, here, `QtWebSockets`.
- **Dependencies.** `aiohttp` and `httpx` are not installed and are not
  needed for streaming: stdlib `http.server` can stream a response and
  `urllib` can read a streamed one, so the daemon stays on the stdlib server.
  The maintainer has allowed dependencies that are genuinely needed; name each one and
  the reason before adding it.
- **"OpenAI-compatible covers Anthropic etc."** It does not cover every
  provider natively. One adapter is the right start, not the whole answer.
- **Secrets.** API keys must not live in a world-readable settings file or be
  returned by `GET /settings`.

## Verified Environment (2026-11-22)

| Fact | Value |
|---|---|
| Plasma / Qt | 6.8.3 / 6.12.0, Wayland session |
| Python | 3.14; `requests`, `dbus`, `gi`, `pydantic` present; no `aiohttp`/`httpx` |
| Local GPU model | loopback llama.cpp service, OpenAI-compatible, **tool calls supported**, parallel tool calls, 131072 ctx, **text only (no vision)**, one slot |
| Local NPU model | loopback FastFlowLM service, OpenAI-compatible; tool-call support unverified |
| KWin DBus | `queryWindowInfo`, `getWindowInfo`, `/Scripting` `loadScript`, `ScreenShot2` |
| Portals | `RemoteDesktop`, `ScreenCast`, `Screenshot`, `GlobalShortcuts`, `Clipboard` |
| Accessibility | `org.a11y.Bus` present, `at-spi2-core` and `libei` installed |
| Input injectors | `ydotool`, `kdotool`, `wtype`, `xdotool` all absent |
| CLI control tools | `qdbus6`, `busctl`, `wpctl`, `pactl`, `nmcli`, `bluetoothctl`, `kscreen-doctor`, `kwriteconfig6`, `kioclient`, `kstart`, `notify-send`, `wl-copy`, `wl-paste`, `spectacle`, `pkexec` |
| Installed state | Nothing installed: no service unit, no applet package |

Consequences: the local models cannot see screenshots, so control must work
through **structured** interfaces (DBus, KWin scripting, CLI tools,
accessibility tree) first. Screenshot-and-click is an optional later tier for
models that have vision. The GPU model has one slot, so requests queue behind
any other client using it.

## Architecture

```
Panel bar applet (inline text field + results popup) / CLI
        |  loopback HTTP, authenticated, event stream
        v
Daemon (per-user, desktop session; the only long-running process)
  instant search path ──> index tool, no model
  agent loop ── provider layer ──> any model endpoint
      |
  permission gate ── approval request ──> user
      |
  tool registry ──> built-in desktop tools
                └─> MCP client ──> user's index, web search, other servers
```

### Panel Bar

The applet's panel form is a text field, not an icon: it sits in the panel
beside the launcher, takes a global shortcut to focus, and opens a results
popup under itself. One popup shows everything: instant file hits, the
streamed answer, tool activity, approval cards, and openable results (files,
links, apps). A conversation continues in the same popup until dismissed.

Two paths share the bar so it feels fast with a slow local model:

- **Instant path (while typing):** debounced query to the search-index tool
  only. No model. Results are selectable with the keyboard. The popup opens
  for this only once there are hits to show; clicking or focusing the empty
  bar never opens anything.
- **Agent path (Enter):** the full request goes to the agent loop, which may
  call the same index tool, web search, or any action tool.

Keyboard focus for a text field embedded in a Plasma panel is a known sharp
edge on Wayland. Prove it in Phase 0 before building on it; the fallback is a
panel button plus shortcut that opens a focused popup with the field inside.

### One App

- The daemon starts and supervises the MCP servers it uses as child
  processes. The user never runs them.
- One config file under `~/.config/happy-bot`, edited only through the
  settings dialog or CLI. Every value in it, and every option the applet has,
  has a control in the settings dialog: the user never edits a file.
- **First-run setup** in the applet, each step skippable and re-runnable:
  pick a model (loopback endpoints are probed and offered; or paste a URL and
  key), pick the file-search tool and the web-search tool (MCP servers found
  in the user's existing agent configs are offered for import), run a live
  test of each, done.
- On a computer with no AI services, the AI Model page suggests a local chat model
  sized for the CPU or GPU, available memory, and disk space, or a hosted service.
  The wizard shows one recommendation, with an optional list of fitting models across families. Estimates account for compatible multi-GPU systems and shared-memory GPUs. The curated candidates
  live in `src/happy_bot/starter_models.json` on main, allowing installed clients
  to pick up reviewed changes without an app release. The wizard and settings check when the catalog is due. A weekly repository check flags new or updated tool-capable families and changed downloads for review. Publishing the reviewed catalog on main updates existing installs.
  Local only uses offline recommendations. The optional voice setup reuses whisper-cli or installs a private CPU engine and multilingual
  speech model, and opens those options when service discovery fails.
- One installer command installs everything, enables the service, and adds
  nothing the user must finish by hand. One uninstall command reverses it.
- Errors name the fix in the popup ("web search tool is not responding:
  Retry / Open settings"), never a service name or log path.

### Agent Loop

One turn: send conversation + tool schemas to the model; if it returns tool
calls, pass each through the permission gate, run the allowed ones, append the
results, and call the model again; stop on a plain text answer, a step limit,
or user cancel. The loop is provider-neutral and tool-neutral.

### Provider Layer

A provider turns the neutral conversation (messages, tool schemas, tool
results) into one vendor's wire format and back, streaming text deltas and
tool calls.

- First: one **OpenAI-compatible chat-completions provider with tool
  calling**. It covers both local services, Ollama, LM Studio, OpenRouter,
  OpenAI and most hosted gateways through base URL + optional key + model.
- Later: native providers where the compatible route loses features (for
  example Anthropic, Gemini). Check the vendor's current API documentation
  when writing each one; do not write wire formats from memory.
- A model entry may carry extra request headers, and a model can be added
  when the service cannot list its models as long as the model id is given.
  Both were needed for the first hosted service tried.
- Each configured model carries capability flags: `tools`, `vision`,
  `context_window`. A model without `tools` is rejected for agent use with a
  clear message rather than silently degrading to chat.
- Ship no vendor defaults in code. Offer discovered loopback endpoints as
  suggestions in settings; the user picks.

Automatic model selection ranks configured AIs using the existing compatibility
check. It measures the time for a short reply and checks tool calls and their
results. Requests with images use vision models. A long input favors a known
context window large enough for its estimated text and tool schemas. Assistant
requests prefer verified tool support. Text rewrites rank without that preference.
Within a capability group, reply time and configured token rates carry equal
weight. The price comparison assumes four input tokens per output token. A local model defaults to zero token charges, while an unpriced hosted
model has unknown cost unless the user marks it free. The saved manual order
breaks ties and can be restored in AI Model settings. Privacy, spending limits
and explicit per-chat choices still apply.

### Tools

Each tool has a name, a JSON schema, a risk class and a handler. A handler
can return plain text or `ToolResult(model_text, user_text)`. The model can
use the first field for further calls. The optional second field appears in
the chat activity and replays with the conversation. For example, the mail
reader keeps mailbox lookup IDs in the model result and shows the user
which attachments arrived. Existing result cards can accompany either form.

The agent checks consecutive calls with identical tools and arguments during
a user turn. It asks the model to change course before executing a third
identical call. Read-only tools that report live progress can opt into
`allow_repeated_calls` for successful polls. The permission gate and
protection against repeating a completed action still apply.

Two sources feed the registry.

- **Built-in tools** for the desktop itself, in the tiers below.
- **MCP tools** from servers the user connects (stdio first). File/RAG search
  and web search come this way. Two roles are assigned in settings,
  `file_search` and `web_search`, so the instant path and the system prompt
  know which tools to prefer; every other MCP tool is simply available to the
  model. MCP tools carry no trustworthy risk class, so the user marks each
  server read-only or not at import, and non-read-only servers follow the
  `danger` rules. Nothing about a specific index or search engine is
  hard-coded.

Built-in tiers:

1. **Observe** (read-only): active window, window list, clipboard, running
   apps, system info, read file, list directory, read a KDE setting.
2. **Act, structured:** launch app / open file or URL, window move, resize,
   tile, focus, close (KWin scripting), set clipboard, notification, volume
   and media, network, bluetooth, displays, KDE settings, generic session
   DBus call, write/move/trash files, run shell command.
3. **Act, GUI:** read an application's accessibility tree and invoke its
   actions (AT-SPI); synthetic keyboard and pointer input through the
   `RemoteDesktop` portal; screenshot + coordinates only for vision models.
   Built natively: `gi.repository.Atspi` for the tree and actions, and the
   `RemoteDesktop` portal for keyboard input (see Phase 5 findings for why
   not KWin's EIS connection). Accessibility is switched on for the session
   when this tier is first used. There is no pointer input: controls are
   pressed through their accessibility actions, which needs no coordinates.
4. **Privileged:** root actions only through the external broker named in
   `AGENTS.md`. No root helper in this repo.

Tier 2's shell and DBus tools are what make "control anything" true on day
one; the specific tools exist so smaller local models succeed without
composing commands.

### Permission Gate

Every tool call is classified before it runs:

- `read`: no state change.
- `change`: everything else that is not `danger`. This includes shell
  commands, DBus calls, synthetic input, creating, writing and moving files,
  settings, windows, network and devices.
- `danger` requires one-time approval for these effects and for calls whose effects cannot be established:
  - **Deletion:** removing or trashing files or directories, overwriting an
    existing file with different content, dropping or wiping data, removing
    packages.
  - **OS-level changes that could crash the system or stop it booting:**
    bootloader, kernel, initramfs, partitions and filesystems, `/boot`,
    `/etc/fstab`, system units and drivers, system package changes, raw
    device writes, anything run as root.
  - **Several files renamed or moved at once** (the maintainer, 2026-12-06, so
    "Rename the screenshots on my desktop by date" previews, asks, then does
    it): `rename_paths` with two or more items (the card lists the old and new
    names), the second and later `move_path` calls of one request, and a shell
    `mv` with several sources or a wildcard, inside a loop, run by `find -exec`
    or `xargs`, or a renaming program such as `rename`.

Skynet mode (the maintainer, 2026-12-06; like Claude Code's bypass-permissions
mode): a switch on the Advanced page, behind a confirmation, under which every
call in the user's own chats runs without asking and no approval card appears
(`skynet_mode`, `permissions.effective_policy`). The chosen policy is kept for
when it is off, every call is still written to the action log, the chat window
shows a warning with the mode's emblem on every page, and programs borrowing
Happy Bot's tools keep the chosen policy.

Default policy: `read` and `change` run without asking and are shown in the
transcript as they happen. `danger` asks first: the applet shows exactly what
will run and the user allows once or denies; it is never offered "allow for
session". A denial is returned to the model as the tool result. The gate
lives in the daemon, never in the UI, so the CLI and applet share it.

The default policy runs shell commands directly unless they delete something
or make an OS-level change; a shell command recognised as only reading (`grep`,
`cat`, `find` without `-delete` or `-exec`, `sed` without `-i`, `systemctl
status`, `kreadconfig6`, output sent to `/dev/null`) is `read`, so even the
"changes" policy does not ask about it (2026-11-29, the maintainer, after a
panel move asked about eleven reads; an uncommitted rule that sent every
unrecognised shell command to `danger` was replaced). That recognition is an
allowlist (`shell_reads.py`): a program none of whose options writes or starts
anything, or the reading forms of one that has such options, on a line whose
shell syntax it can follow. An option, a `sed` or `awk` script or a shell
construct it does not know makes the command a `change` (2026-12-06, after
`sed -n '1e date'`, `git diff --output=FILE`, `sort --compress-program=sh` and
others that write a file or start a program were found among the reads). An uncertain D-Bus
method needs one-time approval. Every model call to a writable MCP server needs the same approval.
Instant search requires an explicitly read-only search tool. Background and
external callers decline actions that need a decision they cannot collect.
The user can also ask to approve every change or every action.

### Daemon API And Security

Model, voice, and HTTP tool clients bind requests to the configured service
origin. A local service must resolve to loopback on the connection that carries
the data. Local only disables web search, hosted model connections, remote
MCP discovery, and internet lookups in setup. Offline stdio tool servers run in
an isolated network namespace. A public-page fetch checks every resolved
address and connects directly, preserving the original TLS hostname on each hop.

Changing a service origin or a local tool’s command, arguments, or environment
clears inherited credentials. Discovery shows the source and launch command
before the user chooses a program to start.
The public reader bounds downloaded bytes and extracted PDF text. Both MCP transports cap responses.
File tools protect Happy Bot's private storage. Shell commands and launched
tool servers use Bubblewrap to hide that storage. A new text file is opened
exclusively. An overwrite requires the same file assessed before approval and
an exclusive Linux write lease. A busy or unsupported file is left alone.
Routine watch folders are validated before settings are saved or units written.

The daemon will execute actions, so the current open surface must close
**before** the first tool lands:

- Remove `Access-Control-Allow-Origin: *`. Reject any request carrying an
  `Origin` header and any `Host` that is not the loopback address and port.
- Require a per-session bearer token stored `0600` under
  `$XDG_RUNTIME_DIR/happy-bot`. Other local users can reach loopback.
- Keep the bind loopback-only.
- API keys and other secrets (tool-server environment values, model request
  headers) live in the one settings file, `0600`, under
  `~/.config/happy-bot`. They are never in Plasma applet config, never
  returned by an endpoint (clients see `null` and send `null` back to keep
  the stored value), and never logged. KWallet was the original first choice
  and was dropped: a wallet may be locked or absent when the daemon starts,
  it would add a second place settings live, and a fresh account has none.
- Read tools run without asking, and what they return goes to the model. With
  a hosted model that means clipboard text and file contents leave the
  computer. The settings page must say so plainly for any model whose address
  is not loopback (Phase 6).
- An audit trail of executed tool calls stays in the runtime directory
  (transient), per `AGENTS.md`.

Event stream for one turn: `text_delta`, `tool_call`, `approval_required`,
`tool_result`, `done`, `error`. Approvals and cancel are separate requests.
Use SSE over the existing stdlib server; in QML read it incrementally with
`XMLHttpRequest` (`readyState === LOADING`), with `QtWebSockets` as the
fallback if a short spike shows partial `responseText` is unreliable.

### Source Layout

The daemon is 399 lines and about to grow several owners. Split by
responsibility, each file under about 500 lines with a real header:

```
src/happy_bot/
    daemon_http.py      request routing, auth, event stream
    agent_loop.py       turn execution, step limit, cancel
    conversation.py     neutral message / tool-call types
    ask_stream.py       one streamed turn for POST /ask
    conversations.py    in-memory conversation histories
    kwin_bridge.py      runs snippets inside KWin, returns their result
    accessibility.py    reads and operates other apps' interfaces (AT-SPI)
    input_portal.py     keyboard input through the RemoteDesktop portal
    glib_loop.py        the one GLib main loop the DBus features share
    permissions.py      approval policy, the gate, pending approvals, action log
    shell_risk.py       decides whether a shell command is a danger action
    shell_reads.py      tells which shell commands only read; the programs'
                        reading forms are in shell_read_*.py
    model_discovery.py  finds model services running on this computer
    providers/          base contract, openai_compatible
    tools/              registry, catalog, observe, windows, gui, apps,
                        system, files, shell, mcp_bridge
    daemon_routes.py    what the core endpoints do; feature areas in
                        search_, quick_, model_, tool_server_,
                        conversation_ and speech_routes.py
    mcp_client.py       stdio MCP sessions, child-process supervision
    mcp_discovery.py    finds tool servers in other programs' configs
    tool_roles.py       file_search / web_search role mapping and proposals
    search_choices.py   what can do file or web search here, for "Set up"
    search_setup.py     uses one choice: adds it, assigns the job, tests it
    file_index_server.py  built-in MCP server over KDE's index or plocate
    instant_search.py   no-model query path to the file_search tool
    desktop_actions.py  actions on the desktop, starting with opening things
    settings.py         config file, secret lookup
    desktop_context.py  existing KWin / Klipper / Spectacle capture
tests/
```

`scripts/install.sh` currently copies two single files; it must install the
package (for example under `~/.local/lib/happy-bot`) with thin
launchers in `~/.local/bin`.

## Phases

Each phase has a check that demonstrates it working. The findings record which
checks have passed and which still need a person or a particular setup.

**Phase 0: Baseline and bar spike.** Run the installer, confirm the daemon,
CLI context commands and `plasmawindowed` applet work as they are. Remove the
dead `ai.example.com` default and the `/open-full-ui` path (daemon, CLI
and applet). Spike a text field as the applet's panel form: typing, focus by
shortcut, popup under the bar.
*Exit:* `happy-bot status` and `context` succeed; a text field in the
real panel accepts typing and opens a popup, or the fallback is chosen and
recorded here.

**Phase 1: Secure daemon and package split.** Token auth, Origin/Host checks,
no CORS wildcard, package layout, installer update, unit tests for auth.
Split only what exists today (`daemon_http.py`, `desktop_context.py`); do not
create empty placeholder modules for later phases. The applet needs a way to
obtain the token: QML `XMLHttpRequest` refuses local files unless
`QML_XHR_ALLOW_FILE_READ` is set, so settle the mechanism with a short spike
first (candidate: the `org.kde.plasma.plasma5support` executable data source
running a `happy-bot token` subcommand).
*Exit:* an unauthenticated or browser-origin request is refused; the applet
still reaches `/health` with the token; tests pass.

**Phase 2: MCP client and instant search.** Stdio MCP client with supervised
child processes, settings for servers and the `file_search` / `web_search`
roles, instant path, bar shows live file hits and opens them.
*Exit:* typing in the bar lists files from the user's index with no model
configured; killing the index server does not break search (it is restarted
on the next query, and a server that cannot start is reported with its error).

**Phase 3: Provider and agent loop.** OpenAI-compatible provider with
streaming and tool calls, secret storage, agent loop, tier 1 tools plus MCP
tools, streamed answer in the popup. Test the loop against a fake provider.
Run the throwaway GUI-control spike now (one Qt and one GTK app's AT-SPI
tree; one key through a `RemoteDesktop` portal session; a trial of the
candidate MCP servers) to verify that a text-only model can operate real applications.
*Exit:* the three search/news acceptance scenarios pass on the local GPU
model and on one hosted model; spike findings are recorded here.

**Phase 4: Permission gate and structured actions.** Risk classes, approval
cards in the popup and CLI, tier 2 tools.
*Exit:* the window, volume, disk, Wi-Fi/monitor, rename and clipboard
scenarios pass from the bar.

**Phase 5: GUI control.** Tier 3, built natively.
*Exit:* pressing Save in a dialog and entering text in a field work in a Qt
and a GTK app on a text-only local model.

**Phase 6: One-go install and setup.** First-run setup, settings page
(models, keys, tool servers and roles, approval policy, folders),
single install and uninstall commands, error messages with fixes. Test on a
fresh user account with no prior configuration.
*Installation check:* on a fresh account, one install command plus first-run
setup reaches a passing acceptance run with no file edited by hand. The
fresh-account test is still open (see Phase 6 findings).

**Phase 7: Effortless setup, then the half-done backlog** (placed by the
maintainer on 2026-11-23, in this order).

1. Setup an 8-year-old can do: one press sets up file search and web
   search, picking from what the computer already has and verified
   suggestions; one press asks Plasma's permission for typing into other
   apps; every self-check fix names the button that fixes it.
2. Answer cards and Markdown (§1): richer cards in answers (weather,
   definition, conversion, file lists) and a Copy button per code block.
3. A model per task (§15): a fast model for small actions and a strong one
   for long tasks, chosen automatically.
4. Install and update polish (§8): official sources first with a real
   install verified, and system update with reboot detection.
5. Packaging, translations and accessibility (§19): publish the AUR
   package, ship translation catalogues, and review the UI for screen
   readers, contrast and keyboard use.

*Exit:* on a fresh account with only a model chosen, an 8-year-old's path
works: Set up next to Files, Set up next to Web, Allow typing, each one press
with no typing except an API key the user chooses to use; then each later
item passes its own check recorded under Phase 7 findings.

**Phase 8: Search speed-ups** (placed by the maintainer on 2026-11-25, from
the ideas chosen that day in `docs/FEATURES.md`). The panel bar finds,
launches and now does, still with no AI: recent items as chips on the empty
bar, instant commands, emoji and special characters, and actions on an
application or file result.
*Exit:* in the real panel, a person sees the empty bar's chips and opens
one from the keyboard, runs "volume 30" and "timer 10m" with Enter, copies
a character found with "emoji heart", and uses an application's Start at
login and a file's Send to phone from their right-click menus.
Status: built, exit check not yet passed (see Phase 8 findings).

**Phase 9: Fix selected text** (placed by the maintainer on 2026-11-25,
next on the list chosen that day). Select text in any application, press
the "Rewrite selected text" shortcut, choose Fix grammar, Shorter, Translate or
Explain (or type an instruction), and Replace puts the result in place of
the selection.
*Exit:* in a real application (a text editor and a browser field), a person
fixes, shortens and translates a selection and replaces it from Happy Bot,
the application's Undo brings the old text back, and the clipboard holds
what it held before.
Status: built, exit check not yet passed (see Phase 9 findings).

**Phase 10: Offline Wikipedia** (requested by the maintainer on
2026-11-25: "a clearly supported thing in Happy Bot that the setup should
help you set up and keep updated if users turn it on"). A Wikipedia finder
in "Search the web" (its own heading, before the web's pages), articles
shown inside Happy Bot, the AI able to
look things up offline, setup that finds archives already on the computer
or downloads one of Kiwix’s sizes. A one-time check shows newer editions and their download sizes. Monthly checks notify by default when enabled. Automatically downloading new editions requires a separate opt-in.
*Exit:* on the maintainer's account, Set up finds the existing archive and
the finder opens articles and follows their links; on a fresh account
with only a model chosen, Set up downloads the introductions-only archive,
the finder works, and the monthly timer can be enabled and disabled independently of a one-time update.
Status: built, exit check not yet passed (see Phase 10 findings).

**Phase 10, widened: the offline library** (the maintainer, 2026-11-29: replace
the wizard's Offline Wikipedia step with "more of a general option that lists
everything ... for the users to pick the ones they want", each with "a
description of what it is", and "a recommended set based on the user's
system"). The step is now Offline library. It lists about seventy of Kiwix's
archives in groups, each with what it is and its size, and any number can be
ticked and downloaded in turn. The ones that suit this computer are marked,
with the reason, and one explicit download action starts them: Wikipedia and a dictionary
for everyone, a Linux question-and-answer site, the distribution's own wiki,
and documentation for the programming tools installed, as far as they fit in
the free space. The web finder searches every archive in use, the AI is told
which there are, and one monthly check covers them all.
*Exit:* on the maintainer's account the step recommends the ArchWiki and not
Ask Ubuntu or the Gentoo Wiki; "Download recommended"
fetches the recommended set and
each archive's pages appear in "Search the web" with its name; a page from a
second archive opens and follows its links.
Status: built, exit check not yet passed (see the Phase 10 findings for
2026-11-29).

**Phase 11: Start screen and System info** (requested by the maintainer on
2026-11-25). The screen Happy Bot opens on is the "start screen"; its
buttons are chosen and ordered in the settings, and an optional System info
button opens Live activity and System overview cards. Disk activity shows
throughput. System overview includes Hardware, which shows physical drives
and mounted storage capacity alongside system components, plus separate
Operating system and Uptime cards. Processor and Memory each have a live graph and
open a program list sortable by CPU, memory, or user. Memory details also
show VRAM and GPU usage of shared system RAM when the driver reports them.
Network details have upload and download graphs, and Uptime shows what
the previous boot’s system journal recorded about its ending.
*Exit:* a person switches System info on and reorders the buttons on the
Appearance page and sees the start screen follow in the panel popup and the
floating Happy Bot; System info shows live load, memory, graphics, network
and disks, and stopping one of their own programs asks first and works.
Status: built, exit check not yet passed (see Phase 11 findings).

**Phase 12: Mascot nudges and floating shortcut size.** When a discharging
battery is low, system or home storage is nearly full, updates are waiting,
or a restart is pending, the robot holds a little gold note. Opening Happy
Bot shows what needs attention. A suggested action starts a normal assistant
request and follows the user's approval settings. The daemon remembers a
dismissal for both surfaces until the condition clears or the daemon restarts.

The floating shortcut has its own size control under Appearance. At 100%
it uses the desktop theme's usual size. The range is 50% to 200%.
With **Dock to screen edge** on, a small tab marks its position on the
nearest left or right edge, or on the top or bottom edge when it is dragged
close to one (since 2026-11-30). Hover reveals the shortcut. Clicking it opens
the assistant, and dragging it changes the edge or its place along it. Dragging the open
assistant by an empty area saves its position separately for the panel and
floating shortcut.

*Desktop checks:* open a nudge, try its suggested action, then dismiss it and
check both surfaces. Change the shortcut size, drag it to the edge of the
screen and reopen it. The shortcut should stay reachable and the popup should
open at its configured dimensions.

**Web finder.** Opening Search the web shows pinned and frequently visited
sites and recent searches before typing. A site can be pinned or hidden
from this page. The file finder, web finder, Help and System info use the
same configured popup dimensions as their content changes. The panel's instant
search uses the same result list, surface and mascot palette as Find a file.
Recent files and visited pages can be removed individually from search
suggestions. A later open or visit can make the entry recent again.

The next web finder work, a readable result preview that preserves the
search position, questions answered from the selected page with links to
the supporting passage, and a comparison of two selected pages with a
source beside each difference, is Phase 15.

### KDE Assistant feature parity

This checklist follows the [KDE Assistant feature list](https://github.com/hadealahmad/KDE-Assisstant#features).
It records what Happy Bot already has and schedules the remaining workflows.
Religion-specific features are outside Happy Bot’s scope.
The existing panel search, popup, and floating shortcut are the entry points.

| Feature | Happy Bot baseline | Remaining work |
| --- | --- | --- |
| Multiple providers and model discovery | Configurable local and hosted models, OpenAI-compatible endpoints, per-chat model choice, and model discovery. | Tested configured local and hosted models. See the [compatibility results](COMPATIBILITY.md) for coverage and setup gaps. |
| Persistent memory | Behaviour → Remembered facts and chat share one editable local list. Each request applies the current list according to Application context privacy. | Built in Phase 13. |
| Task manager | Tasks screen and chat share the existing Markdown checklist. Both support groups, priorities, dates, recurrence, subtasks, and task reminders. | Built in Phase 13. |
| Voice typing | Microphone input with a configurable transcription endpoint and optional key, local whisper.cpp CLI, or live Whisper D-Bus service. | See [speech input checks](COMPATIBILITY.md). |
| Spoken replies | Manual Read aloud and Stop on replies, with Speech Dispatcher and Piper voice selection, Piper downloads and settings preview. | Built in Phase 14. |
| Text, image, and PDF attachments | Chat accepts drops and a multi-file picker, previews each file, supports removal, and restores failed requests. | Built in Phase 14. |
| Web and local code search | Configured web search returns clickable sources. Project text search returns clickable file and line matches. | Built in Phase 14. See the [search checks](COMPATIBILITY.md). |
| Approved shell execution | Existing approval cards, streamed command output, and Stop. | Covered. Keep checking approval, cancellation, and output in normal workflows. |
| Live context tracker | The chat meter shows per-request usage, configured capacity, a labeled estimate or provider count, and a near-limit warning. | Built in Phase 13. |
| Pin chat above windows | Pin window beside Close keeps the panel or floating popup visible while another app has keyboard focus. | Built in Phase 13. |
| Mobile web access | Desktop-local app with authenticated loopback service. | Out of scope for the public project. Any future mobile companion is a separate closed-source project at the maintainer's discretion. |
| Local persistence | Conversation files and settings persist locally, with history retention controls. | Phase 13 covers task and memory persistence, expiry rules, and restart checks. Keep the existing conversation and settings formats where they meet the workflow. |
| Markdown export | Settings → History & Folders exports one conversation or all conversations into a local Markdown file. | Built in Phase 13. |

**Phase 13: Everyday assistant features.** Build the task manager on the
existing reminders and notes, then add the memory editor, live context use,
chat pinning, and Markdown export. Keep remembered facts editable and apply
model privacy settings before including them in context.

*Exit:* make a recurring task manually and through chat, add a subtask,
restart Happy Bot and verify due dates and completion survive. Save and
forget a preference and check that the next eligible request sees the change.
Verify context use, pin the popup while using another window, and export one
conversation or all conversations from Settings with code blocks and messages intact.

**Phase 14: Models, voice, files, and search.** Build the provider and search
compatibility checks around the existing adapters. Add spoken replies,
complete the attachment workflows, and make local code search available
from the assistant. Keep all provider and search endpoints user-selected.

*Exit:* connect a local and a hosted model, discover and switch models,
transcribe and read a reply aloud, submit a text file, image, and PDF,
search a local project, and get linked web results from configured providers.
The documented compatibility list records the outcome for each provider.

**Phase 15: Reading the web inside Happy Bot** (placed by the maintainer on
2026-11-29, the web finder's named next work). From Search the web: a readable
preview of a result that keeps the search's place, so going back returns to
the same results and scroll position; questions answered from the page being
read, each answer linking to the passage that supports it; and comparing two
selected pages, with the source beside each difference.
*Exit:* in the real popup, a person previews a result and returns to the same
place in the results, asks a question about the page and follows the answer's
link to its passage, and compares two pages with every difference showing its
source. NPU support (planned the same day, see the findings) waits for a later
phase.
*Design* (the maintainer's choices, 2026-11-29):
- Clicking or pressing Enter on a web result previews it in Happy Bot; the
  preview's header and the result's menu offer "Open in browser". Back
  returns to the same results at the same scroll position.
- The preview is a reader view only: the daemon fetches the page (public
  addresses only, as `read_web_page` does; under Local only there are no web
  results to preview) and keeps its main text, headings, links and pictures,
  drawn in the user's theme with no site scripts, ads or cookie banners. The
  text is cut into numbered passages. Pages the reader cannot show (web apps,
  logins, videos) say so and offer the browser.
- "Ask about this page" and "Compare with…" (a result's menu, then a second
  result) start a normal conversation with the model the user chats with,
  like `read_web_page` today, saved in history. Answers cite passages as
  [1], [2]; a citation reopens the preview scrolled to that passage,
  highlighted. A comparison is a table whose rows cite each page's passage.
- Work to do: better main-text extraction (the current extractor keeps menus
  and footers) with the standard library, the reader route and passage
  numbering, the preview view and its place-keeping Back, citation links in
  answers, and the two entry points.

**Phase 16: Knowing the desktop** (placed and built by the maintainer's
choice on 2026-11-29, after Happy Bot asked for sudo to add a weather widget
that KDE already ships, and then failed). Happy Bot uses what the desktop has
before installing anything, can change the desktop's long tail of settings
without guessing key names, and runs an approved administrator command where
sudo works.
- Widgets: `list_widgets`, `add_widget`, `configure_widget` and
  `remove_widget` through Plasma's scripting (`tools/widgets.py`). The
  weather widget's location is looked up through KDE's own weather providers
  (`weather_stations.py`); with no clear match, or under Local only, its
  settings open for the user to choose.
- Settings: `find_desktop_setting` and `change_desktop_setting` read KDE's
  own setting schemas (`kde_schemas.py`, `share/config.kcfg`) and KWin's
  effects, check each value, write it so Plasma applies it at once and read
  it back; `open_settings_page` opens the right System Settings page for the
  rest. `set_display_mode` changes scale, resolution and rotation, and
  `set_theme` the global theme.
- Administrator commands: shell commands run in a sandbox that hides Happy
  Bot's private files but keeps the desktop's buses, display and sound; an
  approved sudo or pkexec command runs in the visible terminal outside it.
  New instructions tell the model to check what the computer already has,
  prefer per-user installs and commands that ask for permission
  themselves, and never unpack a distribution's packages by hand.
- `scripts/check_requests.py` sends everyday requests to a chosen model
  with Happy Bot's real instructions and tools and checks its first choice.
*Exit:* asked from the bar, "add a weather widget with local weather to my
desktop" adds KDE's widget showing the user's town with no approval asked;
an approved `sudo` command in the terminal asks for the password and runs;
and `scripts/check_requests.py --run` passes with the user's default model.

**Phase 17: Office apps** (placed and built by the maintainer's choice on
2026-11-29, after asking whether Happy Bot could make a spreadsheet that
charts a town's temperatures). A setup wizard step, Office apps, lists the
office suites Happy Bot knows and which are installed: the Craft suite
(WordCraft, GridCraft, DeckCraft), LibreOffice, Collabora Office,
ONLYOFFICE, Nextcloud Office Desktop (Euro-Office, November 2026), Calligra
and WPS Office. The user chooses one suite for everything. With none
installed it recommends the Craft suite (the maintainer's choice) and
installs a suite for the user only, in a terminal they watch: Craft from
each app's own Flatpak bundle, the others from Flathub; Nextcloud Office
Desktop, packaged only as DEB and RPM, links to its download page.
- `create_spreadsheet` (with a chart), `create_document` (from Markdown),
  `create_presentation` (slides may show a picture: a file, or a photo
  `search_photos` found, by its id) and `open_office_file`. With the Craft suite Happy
  Bot makes files with the apps' own command lines, headless
  (`office_craft.py`); for every other suite it writes .xlsx, .docx and
  .pptx itself with the standard library (`office_files.py`,
  `office_slides.py`) and opens them in the chosen suite.
- Nothing the Craft apps can do is lost behind the shortcuts (the
  maintainer's choice, 2026-11-30): choosing the Craft suite also adds the
  apps' own MCP servers (`<app>-cli mcp`, 65 tools reaching over 770 app
  commands) as on-demand tool servers. Any tool server can be on demand
  (`on_demand`): its tools are not sent with every request; two fixed tools,
  `list_app_tools` and `use_app_tool`, list and call them by name, so the
  start of every request stays the same and a local engine keeps reusing
  it. A server can also run calls without asking (`approve_each_call`
  false; the Craft servers): only saving or exporting over an existing file
  then asks.
- Past weather (for the temperature example) was declined for now.
*Exit:* in the wizard a person chooses an installed suite, or installs the
recommended one from an empty start; asked from the bar for "a spreadsheet
with a chart of my spending", Happy Bot makes it and it opens in the chosen
suite with the chart.

**Phases 18–25: a fully fledged assistant** (placed by the maintainer on
2026-11-30, after a capability review against what mainstream assistants
do). Happy Bot was strong on the desktop, the system and trust, and thin on
the user's day (calendar, contacts, email) and on hands-free use. All eight
were chosen; the order below is a recommendation, each phase building on
the ones before it. Each begins with its own plan and the maintainer's
decisions, like Phases 16 and 17. All eight are built (2026-11-30); the
maintainer's own exit checks for Phases 19 to 25 are pending, as his
testing is deferred.

**Phase 18: Exact maths, units and currency.** The bar already computes
arithmetic, units (qalc), dates and time zones with no model
(`quick_answers.py`), but the AI cannot use it and does sums in its head.
Give the AI that engine as a tool, and add currency conversion from a
public daily rates source (never under Local only).
*Exit:* asked "what is 17.5% of 2,340, in euros", the answer comes from the
tool, matches the bar, and names the rates' date.
*Built 2026-11-30* (the maintainer's choices: qalc's own rate updater, a
refresh only when a currency question finds the rates over a day old, and
everything qalc does): `calculate` (`tools/calculate.py`) tries the bar's
exact answers first, then qalc with fixed settings, reporting how qalc read
the expression and failing on its errors; `exchange_rates.py` keeps the
rates and their date; money shows two decimals in answers and in the bar,
with the rates' date.

**Phase 19: Calendar, contacts and email.** A setup wizard step like Office
apps: find what the user already uses (KDE's own Akonadi apps, Thunderbird,
Nextcloud, CalDAV, CardDAV and IMAP accounts) and connect it. Then today's
agenda and new events, looking up a person, and reading, searching and
summarising mail with drafted replies. Sending mail and inviting people
always ask first.
*Exit:* "what's on tomorrow", "lunch with Sam Thursday at noon" (it appears
in the user's calendar), "Sam's phone number" and "summarise my unread mail"
work from the bar on the maintainer's accounts.
*Decisions* (the maintainer, 2026-11-30): self-hosted services and open
standards only. Part of Happy Bot's point is getting away from hosted and
subscription services, so no Google or Microsoft sign-in is built (Gmail and
Outlook over OAuth would need Happy Bot registered with them; possible
later, not planned). Happy Bot speaks CalDAV (calendar), CardDAV (contacts)
and IMAP/SMTP (mail) itself with the standard library, for Nextcloud,
Radicale, Baïkal, SOGo and the user's own mail server, with an app password;
the standards are built first. Mail may be read, searched and summarised,
replies drafted for the user to see, and a message is sent only after the
user approves that exact message. Live checks run against the maintainer's
Nextcloud (cloud.hardeggland.com); the maintainer does not use calendar,
contacts or mail on the computer, so the design follows the best fit for
Happy Bot's users rather than one person's setup.
*Built 2026-11-30 (standards stage):* the setup wizard's Calendar & mail step
(`PimSetup.qml`, `pim_routes.py`: the server's address, user name and an
app password; calendars and address books found through `.well-known`;
mail settings published by the domain, else the usual names);
`dav_client.py` (CalDAV/CardDAV, recurring events expanded by the server,
changes only when unchanged since read), `mail_client.py` (IMAP/SMTP over
TLS, never marking mail read, drafts kept in their thread),
`pim_formats.py` (iCalendar, vCard); tools `agenda`, `add_event`,
`change_event`, `delete_event` (not repeating events), `find_contact`,
`list_mail`, `read_mail`, `draft_mail` and `send_mail` (the approval shows
the exact message). Every AI the user chooses may use them (the maintainer's
choice). Calendar and contacts were checked live on the maintainer's
Nextcloud; mail against fake servers only (no mail server to test with).
*Decisions, second stage* (made under the maintainer's 2026-11-30 goal, in
line with his earlier choices; open to change): Radicale is installed from
PyPI with uv into Happy Bot's private feature environment (a reviewed,
pinned package: Radicale publishes no official container), not as a
container or a system package needing a password. It runs as a user service
with the daemon, like Happy Bot's SearXNG. It listens on 127.0.0.1 only, with
a random password, until the user shares it. Sharing uses HTTPS with a
self-signed certificate made on this computer and a password the user types
for their devices; Happy Bot itself trusts exactly that certificate.
Firewall rules are never changed. Removing the server keeps the calendars
and contacts, and setting it up again brings them back.
*Built 2026-11-30 (second stage):* `radicale_setup.py` (install, config,
the htpasswd file with a SHA-512 hash, the service, the first calendar and
address book made by Radicale at the first login, sharing, removal), the
`/pim/radicale/*` routes with a background job (`pim_routes.py`), the
Calendar & mail step's panel (`RadicaleSetup.qml`), `DavClient`'s pinned
certificate (`pim.dav.certificate`), `happy-bot radicale status|remove`
(used by the uninstaller). Checked live: a real install and service on
127.0.0.1, an event added and read, a wrong password refused, and the HTTPS
mode with and without the pinned certificate (kept on 127.0.0.1 during the
check), then removed.

**Phase 20: Desktop notifications.** Read the desktop's notification
history (Plasma keeps it), summarise "what did I miss?", and act on one
(open it, reply where the app offers a reply). Phone notifications already
come through KDE Connect.
*Exit:* after an hour away, "what did I miss?" lists and groups that hour's
notifications, and one can be opened from the answer.
*Decisions* (the maintainer, 2026-11-30): built before Phase 19's Radicale
stage. Plasma keeps its history only inside plasmashell and shares a
notification with other programs only as it arrives (to a registered
watcher, as KDE Connect uses), so Happy Bot keeps its own record, until
logout, in the runtime directory (never on disk). Every AI the user chooses
may read it; apps and services hidden from Plasma's history, transient and
low-priority notifications are never kept. A desktop notification can be
opened or its buttons pressed; Plasma lets no other program use a desktop
app's inline reply, so replies are for phone notifications, through KDE
Connect, and always ask first.
*Built 2026-11-30:* `notification_watcher.py` (registers with Plasma's
notification server again whenever plasmashell restarts, takes calls only
from it, follows the screen locker), `notification_log.py` (the record:
Plasma's history rules from `plasmanotifyrc`, replaced notifications
updated in place, at most 400 entries over 48 hours, 0600), tools
`recent_notifications` (default: since the screen last locked, if that
ended within two hours; otherwise the last hour) and `open_notification`
(the default action or a named button; a button labelled like Delete,
Decline or Send is `danger`; a notification that has gone opens its app),
in a new `notifications` tool group the user can switch off; and in
`tools/phone.py`, phone notifications with their ids and
`reply_to_phone_notification` (`danger`). The watcher, listing and a button
press were checked live on Plasma 6.8.

**Phase 21: More triggers and a daily briefing.** Routines already start on
a schedule, a new file, a drive, joining a network and low battery. Add
headphones or a Bluetooth device connecting, a monitor or dock, switching to
battery power and logging in, and offer a ready-made morning briefing
(weather, the day's calendar, reminders, waiting updates, missed
notifications) as a routine the user can switch on and edit.
*Exit:* connecting the maintainer's headphones runs a routine, and the
morning briefing arrives at the chosen time with that day's calendar.
*Decisions* (made under the maintainer's 2026-11-30 goal, in line with his
earlier choices; open to change): the new triggers are heard by the daemon
(BlueZ and UPower on the system bus, udev for monitors), not polled every two
minutes like networks and a low battery, so a routine starts within seconds.
A Bluetooth device is matched by part of its name; wired headphones are not
detected. A dock counts through the monitors it connects. "At login" runs
once per session (a runtime marker), never on a Happy Bot restart. A routine
runs at most once a minute for the same event. Event routines run like
timed ones (`happy-bot ask --background --notify`), so nothing needing
approval is done. The briefing asks for the user's town, because the weather
service needs a place and Happy Bot does not guess one from the network; it
covers the last 12 hours of notifications, so an unlocked night still
counts. It is added enabled at 07:30, and its time and wording are the
user's to edit.
*Built 2026-11-30:* `routine_events.py` (matching, the BlueZ, UPower and
display listeners, the EDID monitor name, login once per session), the
routine fields `on_device`, `on_battery_power`, `on_display` and `at_login`
(`routines.py`, `tools/routine_tools.py`, the Routines page), the morning
briefing (`routines.py` `MORNING_BRIEFING`, `GET /routines/briefing` in
`routine_routes.py`, "Add the morning briefing"). Checked live: the
listeners subscribe on this computer's system bus, the display monitor reads
the connected monitor's name, and the briefing's request, sent through the
daemon, used the weather, agenda, reminders, to-dos, updates and
notifications tools. The maintainer's exit checks (his headphones, the
briefing arriving at its time) are pending.

**Phase 22: Browser control.** List, switch and close the browser's tabs,
read the page the user is on (for "summarise this page"), and fill a form
with a preview before anything is typed, through Plasma Browser
Integration where it reaches, or a small browser extension.
*Exit:* "summarise the page I'm on" and "close my YouTube tabs" work in the
maintainer's browser; filling a form shows the preview and waits.
*Decisions* (made under the maintainer's 2026-11-30 goal; open to change):
the browser's own accessibility interface (AT-SPI, which Happy Bot already
uses to operate applications) does all four jobs in Firefox and Chromium-based
browsers, so no extension is built. A Happy Bot extension would need signing
through Mozilla's or Google's store with the maintainer's developer account,
and Plasma Browser Integration (installed in his Firefox and Chromium) can
list and switch tabs but cannot close them, read a page or fill a form.
Tabs are matched by title; closing more than one is asked for explicitly
(`all_matching`); a closed tab comes back with the browser's
reopen-closed-tab. The page is read as the user sees it (logged in), as
private app content under the user's `app_context` setting. Firefox ignores
text set through the accessibility interface in a page's fields, so filling
focuses each field and types (the input portal, after the user's one-time
consent). The approval card is the preview. Passwords are never filled and
Send is never pressed. For the same reason `ui_set_text` refuses a field
that is part of a page in a browser window and names `fill_form`, so a
model cannot report a form as filled when the browser ignored the text, or
fill one without the approval (added 2026-12-06 after the local model did
exactly that in the live matrix).
*Built 2026-11-30:* `tools/browser.py` (`browser_tabs`, `switch_tab`,
`close_tabs`, `read_page`, `fill_form`, a new `browser` tool group) and
`_atspi_web.py` (the showing page's text and address, its fields, focusing
one). Checked live in throwaway Firefox and Chromium profiles: tabs listed,
switched and closed, the page's text and address read, and fields found and
focused. Typing into a field waits for the maintainer's typing consent, so
it was tested with a fake portal. The maintainer's exit checks are pending.

**Phase 23: Home Assistant.** A setup step that connects the user's Home
Assistant (its address and a token, or its own MCP server). Lights,
switches, climate, scenes and sensors from the bar; unlocking doors and
anything security-related always asks first.
*Exit:* "turn off the living room lights" and "what's the temperature
upstairs" work on the maintainer's Home Assistant.
*Decisions* (made under the maintainer's 2026-11-30 goal; open to change):
Happy Bot's own tools over Home Assistant's REST API with a long-lived
token, so every action's risk is known: locking or unlocking, alarm panels,
garage doors, gates and doors, and more than ten devices at once ask first;
everything else runs like any `change`. Home Assistant's own MCP server is an
optional extra in the same step, added on demand with every call approved,
since Happy Bot cannot judge its tools. Devices are found by area and name
in the user's words. Its own server, so it stays reachable under Local only,
and any AI the user chooses may use it, as for the calendar. Plain http is
refused across the internet.
*Built 2026-11-30:* `home_assistant.py` (settings, REST client, areas through
the template API, finding devices, what counts as security), `tools/home.py`
(`home_devices`, `home_state`, `home_control`, a `home` tool group),
`home_routes.py` and the wizard step `HomeSetup.qml`. Tested against a fake
Home Assistant (states, areas, services, a wrong token). The maintainer has
no Home Assistant (confirmed 2026-11-30), so the exit check stays pending
until he has one.
*Added 2026-11-30 (the maintainer's choice): "Set up Home Assistant on this
computer"* for users with none, in the same step (`homeassistant_setup.py`):
the official container (the `stable` tag, digest recorded) as a user service
on the host network, so it finds devices, with its web page on 127.0.0.1
only. Happy Bot creates the owner with the user's login name and a password
the user types (to sign in and add devices; not stored), finishes
onboarding and gets a long-lived token over the websocket API. A home kept
from an earlier setup is signed in to with that password instead. No
automatic updates (`happy-bot homeassistant update`), since an update can
change how a home behaves. Removing keeps the home unless the user ticks
delete, which also removes the 2 GB image. Home Assistant 2026.11 takes
`configuration.yaml`'s web settings only once, as a trial that reverts to
every network address unless confirmed within five minutes. A live test
found this: a kept home restarted later listened on the whole network until
it was stopped. So setup confirms "this computer only" over the websocket
API (`keep_local`, which also repairs a home that already reverted), refuses
to finish and stops Home Assistant if it cannot, and then removes the
now-ignored lines from the file. A home kept after removal comes back on its
own port (Home Assistant stores it), and its earlier Happy Bot token is
replaced, not duplicated. Checked live: setup (127.0.0.1 only, still so after
a restart and past the five-minute window), removal keeping the home, a
wrong password refused and Home Assistant stopped, the right one
reconnecting with the old token revoked, and deletion of everything
including the image.

**Phase 24: Maps and directions.** Find places, directions and travel
times from OpenStreetMap services (only the places asked about are sent;
nothing under Local only), shown as a card that opens the route in the
user's map app or site.
*Exit:* "how long to drive to Portland" answers with a time and a card that
opens the route.
*Decisions* (made under the maintainer's 2026-11-30 goal; open to change):
Nominatim finds places, and the FOSSGIS routing service that
openstreetmap.org itself uses gives the route; neither needs an account or
key. Requests name Happy Bot and are spaced a second apart, per Nominatim's
usage policy. There is no "where am I" lookup: the start is a place the user
names, or where they told Happy Bot they live (a remembered fact);
otherwise the tool asks. The card opens the route on openstreetmap.org in
the browser, which works on every desktop, rather than a map app that may
not be installed. Times are without traffic, and the answer says so.
*Built 2026-11-30:* `tools/maps.py` (`find_place`, `directions` with
`route_card`) and `RouteCard.qml` in the chat. Checked live: Seattle to
Portland, 279 km (173 mi), about 3 h 25 min, and Pike Place Market found.

**Phase 25: Hands-free voice.** A wake word and a back-and-forth spoken
conversation, built on the speech pieces already set up (voice typing and
read aloud), with the microphone light and a clear way to stop listening.
Local wake-word detection only; nothing is sent until the wake word is heard.
*Exit:* across the room, the maintainer says the wake word, asks two
questions in a row and hears both answers, with no key pressed.
*Decisions* (the maintainer allowed small CPU or NPU models for this phase
only, 2026-11-30; the rest made under his goal and open to change): the wake
word is "Hey Happy Bot", heard by Vosk's small English model (41 MB, CPU,
Apache 2.0) given only that phrase and "anything else", so nothing else said
becomes text. openWakeWord was passed over because its ready-made models are
fixed phrases such as "Hey Jarvis". Vosk and its model are downloaded only
when the user switches hands-free on, and the listener runs only while it is
on; the desktop's own microphone indicator is the light. The request is
heard by the voice typing already set up and answered by the read aloud
already set up (no new speech model; on the maintainer's computer, whisper.cpp
with the base model, and Piper). After an answer it listens once more
without the wake phrase, up to ten turns. "Stop", silence, the microphone
button or switching it off ends it. Actions that need approval are declined,
since nobody is at the screen, and the spoken answer says so. Vosk's Python
package imports helpers whose `srt` dependency has no wheel, so only Vosk
and `cffi` are installed and the worker stands in for the unused helpers.
*Built 2026-11-30:* `wake_word.py` (install, model check, the listener),
`wake_worker.py` (Vosk with the phrase grammar), `hands_free.py` (the
conversation), `hands_free_routes.py` and the switch in the Voice typing
step (`HandsFreeSetup.qml`). Checked live: the real install (into a
temporary folder, so nothing was put on the maintainer's computer before he
switches it on), and the installed listener woke on a spoken "Hey Happy Bot"
and not on "Happy birthday, Bob" or "Hey, what is the weather?". The
conversation loop was tested with the microphone, the assistant and the
speech faked. The maintainer's exit check is pending.

**Phase 26: Finish the half-done features** (placed by the maintainer on
2026-11-30). The backlog's half-done items (`docs/FEATURES.md`, marked ◐).
Reading them showed most were built and only waited for a person to use them
in the real panel; two needed code. *Built 2026-11-30:* email attachments
(`mail_client.compose`, `draft_mail`/`send_mail` `attachments`; the approval
lists each file with its full path and size, a draft with files asks first
since they leave the computer, at most 20 MB together), completing "share a
file as an email attachment"; and "fill a form from saved details", which
the browser tools and remembered facts already covered (checked with the
local model). Still waiting for a person in the real panel: the
zero-typing start, instant commands, result actions, emoji, Replace after a
text fix, the start screen's System info, the mascot's nudge note, the
floating shortcut's size, Wi-Fi and display switching on real hardware, a
recommended offline library set downloaded through the wizard, the install
from a fresh Plasma login, and a screen reader on Happy Bot's own UI.
Publishing (AUR, KDE Store) and translations stay deferred.
*Next:* the maintainer chose (2026-11-30) to have Happy Bot drive those
checks itself in the real panel with screenshots. That needs the desktop's
one-time "allow remote control" permission (`POST /typing/allow`), which he
approves at the computer; the first request on 2026-11-30 went unanswered
while he was away. *Checked 2026-11-30* (approved over a remote desktop
stream; the popup driven by a virtual pointer and keyboard, with
screenshots): the zero-typing start, instant commands, result actions,
emoji, Fix grammar then Replace in KWrite, System info, the nudge note and
the floating shortcut's size all work. Four fixes came of it: "Ask about
this" from "Find a file" filled the finder's own search field instead of the
chat field; two recent chips with the same name now show their folder;
System info's long card names and values fit their cards; and a replacement
keeps the newline and indent around the selection, which had joined a
selected line to the next. Still waiting for the maintainer at the
computer: joining a Wi-Fi network and display switching (the only display
carries the remote stream; turning Wi-Fi on and off from the panel was
checked, with the maintainer's go-ahead, while on ethernet), the install from a fresh login, and a screen
reader (the popup's controls do carry names for one). The offline library
was then checked with four small recommended archives (35 MB, the
maintainer's choice over the 64 GB full set): downloaded through the wizard
and found by "Search the web". That brought three more fixes: progress shows
beside "Download selected" and the "Downloading…" note goes when it ends,
small archives show in MB rather than "0.1 GB", and library snippets lose
Markdown heading marks and man pages' COLOPHON boilerplate. Two portal
fixes came last. The daemon's unit is now
`app-io.github.dragonswithin.happybot.service` (`runtime_paths.DAEMON_UNIT`;
`install.sh` moves the old `happy-bot-daemon.service` and Happy Bot's own
services over), so the desktop's permission dialog and "Remote Control
Started" notice name Happy Bot instead of "an unidentifiable application"
(the maintainer's choice, 2026-11-30). And a consent request left unanswered
for two minutes is now withdrawn, closing its dialog, where it used to stay
open with nothing waiting for the answer. A second round of checks the same
day (the finder, its calculator, instant commands) dropped garbled previews
of PDFs whose bytes an index stored as text, and led to the maintainer's
reshaping of the app's finder: maths, characters and instant commands left
"Find a file" for a new start-screen "Calculate" page and, for commands, the
start screen itself (Enter runs one at once, after a line saying so); photos
show there only when the text asks for them. The panel bar keeps everything,
as the launcher does (`quick_results.SCOPES`).

**Phase 27: Touch-friendly Happy Bot** (placed by the maintainer on
2026-12-01: "review everything with that in mind and let's build a roadmap
around making all of this touch friendly"). Every surface, the panel bar,
floating shortcut, popup, Home and its pages, chat, the conversation list,
the wizard and settings, must work with a finger and the on-screen
keyboard alone, while mouse and keyboard use stays as it is.

*Review (2026-12-01, all 131 QML files read for touch; no touch device
used).* Happy Bot is built for a mouse: nothing tells touch from mouse, and
the only
touch-aware pieces are press-and-hold for Home's edit mode
(`StartTiles.qml`, `AssistantWelcome.qml`), tap-to-open System info cards,
`ContextMeter`'s tap tooltip, the panel's `PointHandler`, number boxes that
ignore the wheel, and reordering by buttons rather than dragging. The
problems, worst first:
- Blockers. (a) Menus open only on a right-click: the floating shortcut's
  (Settings, Setup wizard, Tasks, Quit: the app's only on-screen Quit;
  `FloatingButton.qml`), the panel icon's and panel bar's
  (`CompactRepresentation.qml`, `PanelBar.qml`), file, app and web results'
  (`FileResults.qml`), Home's site tiles (`WebStartPage.qml`), recent chips
  (`RecentChips.qml`) and photos (`PhotosCard.qml`). (b) Moving the window
  fights scrolling: in the floating and positioned windows a window-move
  area (`PopupDragArea.qml`, `preventStealing`) lies under every scrolling
  page (`PopupScrollView.qml`) and under the view itself, so a swipe that
  starts on empty space moves the window instead of scrolling; file rows
  start a drag-out on any swipe (`FileResults.qml` `DragHandler`); moving a
  tile in edit mode starts on press with no threshold. (c) The docked
  shortcut's tab is 8 px wide at the screen edge, where Plasma's edge
  swipes also start (`FloatingButton.qml` `tabWidth`). (d) "Fix selected
  text" starts only from a keyboard shortcut (`SelectionFixCard.qml`), and
  the shortcut setting needs a physical keyboard to record
  (`ConfigAppearance.qml` `KeySequenceItem`).
- Hover-only. The conversation list's Pin and Delete show only on hover or
  on the open chat (`ConversationDrawer.qml`); the floating shortcut stays
  at its faded idle opacity; a picture's description, a photo's date and
  place, a search error's detail, a recent file's folder, a tool's
  description in tool-server settings, a cut-off model name and a project
  match's path show only in hover tooltips.
- Icon-only buttons named only by tooltip, the worst being the power row
  (Lock and Sleep act at once, side by side with no gap; `PowerButtons.qml`),
  the Help screenshot's toolbar when narrow (`HelpPreview.qml`), Pin, the
  drawer handle, Tasks' Add subtask/Edit/Delete, and the model list's
  up/down/settings/delete packed together (`SetupModels.qml`).
- Small targets (below `gridUnit * 2`): the panel bar's mic and logo
  (about 24 px), title-row buttons (`gridUnit * 1.5`), the drawer handle
  (`gridUnit` wide), Home's tile resize grip (about `gridUnit * 1.4` with
  its margin), Pin/Delete (32 px, no gap), ToolButtons in settings (about
  30 px), Plasma SpinBox steppers (`gridUnit` wide, many taps for 5–3600
  ranges), the task checkbox (text-less), password reveal icons, web-source
  links, sliders' handles.
- The on-screen keyboard. Every open, Back and several tile actions focus
  the field (`ResultsPopup.qml`, `FloatingButton.qml`, `ResultsView.qml`
  `focusInput`), so the keyboard rises and covers Home; the windows are
  layer-shell surfaces KWin does not move out of its way, and with the
  field at the bottom it sits under the keyboard. Typing-heavy inputs:
  Tasks' due date as `YYYY-MM-DD` and reminder as `HH:MM`, long drop-downs
  with no filter (voices, speaker packs, languages; the popup shows about
  six rows), API keys with no reveal or explicit Save (`SetupVoice.qml`,
  `RoleChooser.qml`), fields that save only when focus leaves
  (`PairsEditor.qml`).
- Mouse wording and gestures: "Press Enter", "Click to ask", "Click the
  part…", "Scroll to zoom", "hover over the tab", "right-click the panel";
  rows that say "Enter does this now" cannot be tapped
  (`StartMatchPanel.qml`, `FileResults.qml`); the Help screenshot zooms at a
  point only with the wheel (no pinch); nested scroll areas trap a finger
  (`SetupBehavior.qml`'s instructions box, `OnlineModelChooser.qml`'s list,
  `StartMatchPanel.qml`, `AttachmentTray.qml`); a vertical swipe starting on
  a Quick settings slider may change the volume.
- To check on a device: every page's `Flickable` sets
  `acceptedButtons: Qt.NoButton`, which should block only mouse dragging;
  whether tooltips stick after a tap; whether the floating window's
  focus-loss closing survives the Wayland on-screen keyboard.

*Verified environment (2026-12-01).* This computer has no touch screen;
plasma-keyboard 6.8.3 and qt6-virtualkeyboard are installed but the
on-screen keyboard is off (`kwinrc` `VirtualKeyboardEnabled=false`) and
KWin's tablet mode is off (`TabletMode=off`; it can be forced on).

*One mode for both* (the maintainer, 2026-12-01: "I would like it to be all
one mode not a mouse and a touch mode. One mode should work for both").
There is no touch mode, setting or tablet-mode switch: every surface has one
layout and one set of controls, sized and labelled for a finger, which a
mouse uses just as well. Every action has a visible way in that needs
neither hover, a right button nor a keyboard; right-click, hover and
shortcuts stay as extra ways in. Where one gesture has to mean different
things (a drag on empty space moves the window with a mouse but must scroll
under a finger), the kind of pointer making that gesture decides, never a
mode.

Built in this order; mouse and keyboard use keeps working at each step, and
its tests stay:

1. *Shared sizes and the touch checks.* One minimum target size and spacing
   (at least `gridUnit * 2`, a gap between neighbours) in
   `ThemedControls.qml` for icon buttons, SpinBox steppers, sliders,
   checkboxes and reveal buttons, so every surface inherits it. QML tests
   drive touch with `TestCase.touchEvent` alongside the mouse tests; a test
   walks each page's controls for the minimum size; a live check forces
   KWin's tablet mode and turns on plasma-keyboard.
   *Exit:* the shared controls meet the size; the walking test passes on
   Home, a chat, the conversation list and the Quick settings, Tasks and
   System info pages.
2. *Every action reachable.* Each item with a right-click menu (the
   floating shortcut, panel icon, panel bar, result rows, site tiles, recent
   chips, photos) also opens it by press-and-hold, and rows with room get a
   visible ⋯ button. The conversation list shows Pin and Delete on every
   row. "Fix selected text" gets a Home button that uses the text selected
   in the other app. The shortcut setting offers a few ready shortcuts
   beside the recorder. The docked tab gets a finger-wide area (the drawn
   tab stays thin, and a tap opens Happy Bot).
   *Exit:* with taps alone, every menu entry, chat action and setting is
   reachable; a QML test per surface opens its menu by press-and-hold and
   by right-click.
   *Built 2026-12-01 (steps 1 and 2).* `Look.touchTarget` (two grid
   units, 36 px at the default font) is the minimum for every shared control
   in `ThemedControls.qml` (buttons, tool buttons, menu items, rows, text
   fields, SpinBox steppers, radio buttons, switches, sliders) and
   `SetupCheckBox.qml`; the title row's buttons, the field's buttons and the
   drawer handle (drawn thin, pressed a fingertip wide) were the last
   offenders. `tests/tst_TouchTargets.qml` walks Home, a chat, the
   conversation list, the calendar, Quick settings, Tasks, System info and
   Make a picture with `tests/touchTargets.js` and fails on anything
   smaller. Press-and-hold opens the floating shortcut's, panel icon's,
   panel bar logo's, result rows', site tiles', recent chips' and photos'
   menus (a held press is not also a click), and result rows have a ⋯
   "More actions" button. The conversation list shows Pin and Delete on
   every saved row, and Delete now asks in the row ("Delete" or "Keep"),
   since a tap is easy to make by mistake. Home can have a "Fix selected
   text" button (`ui_settings.START_BUTTONS` "fix"), which reads the
   selection afresh (`GET /selection?fresh=1`) while the app the user was
   in is still the active window. The shortcut setting offers Meta+H,
   Meta+Shift+Space and Ctrl+Alt+H beside the recorder (one already taken
   by Plasma does nothing). The docked tab rests as a fingertip-sized
   surface with the thin tab drawn at its edge; a tap opens Happy Bot (no
   separate reveal step) and a held press opens the menu. The shortcut's
   idle fading stays: it is the user's own setting (Appearance), and a tap
   works whatever it is. Checked with simulated touch
   (`tests/tst_PressAndHold.qml` and the result, site, photo and dock
   tests); not yet on a touch screen.
3. *Scrolling wins over moving.* The window-move area under the pages
   takes mouse and touchpad drags only, and the title row moves the window
   for every pointer. File rows drag out with a mouse (a finger's hold
   opens their menu instead); a tile moves only past the drag distance. Nested
   scroll areas hand the gesture on at their ends or grow instead; Quick
   settings' sliders need a sideways start.
   *Exit:* a simulated touch swipe on empty space, a file row and an
   edit-mode tile scrolls the page; the same mouse drag still moves the
   window, drags the file and moves the tile.
   *Built 2026-12-01.* `PopupDragArea.qml` lets a press made by a touch
   screen through to the page (`source` synthesized), and the title row's
   own area (`anyPointer`) moves the window for any pointer; without the
   change a simulated swipe moved the window and the page stayed put
   (`tests/tst_TouchScroll.qml`). File rows' drag-out takes mouse and
   touchpad only (`FileResults.qml` `acceptedDevices`; a finger's hold
   already opens the row's menu, so there is no finger drag-out). A Home
   tile in edit mode moves past the drag distance with a mouse, or after a
   held press with a finger, so a swipe scrolls Home (`tests/tst_StartTiles.qml`).
   Behaviour's "Your instructions" box grows with its text instead of
   scrolling inside the page. Measured, no change needed: a vertical swipe
   starting on a Quick settings slider scrolls the page and leaves the
   value. Left as they are: the model list in the online-service chooser
   (a long filtered list; the page scrolls from outside it) and the Home
   match panel (it scrolls only when taller than the room it has).
4. *Sizes and visible labels everywhere.* The panel bar's buttons, title
   row, drawer handle, tile resize grip, power row (names under the icons,
   a gap between Lock and Sleep), task checkbox (the task's text toggles
   it), model list buttons and web-source links meet the size. What only
   hover tooltips held is shown: picture descriptions, photo captions,
   search error details, a recent file's folder, tool descriptions, full
   model names (wrapped), the Help toolbar's names. Wording fits both
   ("Select" or "Tap or click", "Right-click or press and hold", "Pinch or
   scroll to zoom"); "Enter does this now" rows can be tapped or clicked.
   *Exit:* no interactive item under the minimum size on any page; Native
   and a non-default mascot both checked (`tests/test_theme_coverage.py`).
   *Built 2026-12-01.* The panel bar's logo and microphone are pressed
   across `Look.touchTarget`; Home's tile resize grip is caught across it;
   the power row names each button under its icon with a gap between them;
   a tap on a task's words completes it; Tasks' icon buttons are named;
   web-source links, the "Ask Happy Bot" row and recent web searches are a
   fingertip tall. Shown instead of hover tooltips: a picture's
   description, a photo's date and place, a search service's error, a
   recent item's folder (first in its menu), each tool server tool's
   description, full suggested model names (wrapped), the Help toolbar's
   names (always written; the row wraps), a project match's path and the
   "Also change sounds" hint. Wording: "Tap or click", "Press the
   microphone", "right-click (or press and hold)", "Scroll or use + and −
   to zoom" until pinch (step 6). The Home lines "Enter searches the web
   for …" and "Enter does this now: …" end in a "Search" or "Do it" button
   that does what Enter does. `tests/tst_TouchTargets.qml` now also walks
   Home's edit mode, "Find a file" with results, the empty "Search the
   web" and the Fix selected text page. Left: the chat model picker's
   "Automatic" explanation stays a tooltip (the word says enough), and the
   settings pages and wizard are not yet walked by the test.
5. *The on-screen keyboard.* Check first whether Plasma raises its keyboard
   only for a field focused by touch; if so, the field keeps taking focus
   on open for typing at once, and if not, a field focused on its own does
   not raise it. When the keyboard is up, the window keeps its field above
   it (`Qt.inputMethod.keyboardRectangle`). Typing-heavy inputs get pickers
   that suit both: date and time pickers with Today/Tomorrow for tasks, a
   filter field in long drop-downs, presets beside SpinBoxes, reveal and
   Save for API keys, an explicit Save where a field saved only on focus
   loss.
   *Exit:* with plasma-keyboard on, opening Happy Bot by touch does not
   cover Home, the field stays visible above the keyboard, and a task with
   a due date and reminder is made without typing a date.
   *Built 2026-12-01, partly.* KWin's default shows the on-screen keyboard
   only when the text field was activated after a touch or pen event
   (KWin merge request 8592 and bugs 458998 and 467302; its D-Bus
   `willShowOnActive` was false for a mouse-focused field here), so typing
   at once stays for a mouse. After a finger's press, Happy Bot no longer
   puts the focus in the field on its own (`ResultsView.qml` `fingerInput`,
   set by passive pointer handlers and by the press that opened the panel
   popup or the floating window); a tap on the field brings the keyboard.
   Tasks' due date and reminder have one-press choices (Today, Tomorrow, In
   a week, No date; 9:00, 12:00, 18:00, No reminder). Every drop-down is a
   fingertip tall and shows about ten options, and one with more than 15
   starts with a "Find…" field that scrolls to the first match (Enter picks
   it). Behaviour's long number ranges have presets. The voice service's
   API key has a reveal button and "Save key"; a wizard secret has Show;
   a stored pair's new value has Save. Tests: `tests/tst_TouchTargets.qml`
   (finger vs mouse focus, a dated task without typing),
   `tests/tst_TouchTyping.qml`, `tests/tst_BehaviourPage.qml`,
   `tests/tst_SpeechSetup.qml`. Not done: keeping the field above the
   keyboard. A Wayland client is not told where the keyboard is, and the
   live check could not run: switching plasma-keyboard on in `kwinrc` and
   asking KWin to reconfigure did not start it (`available` stayed false;
   KWin loads the input method at login or from its settings page), so the
   settings were put back. Needs the maintainer to turn the virtual
   keyboard on in System Settings and log in again, then open Happy Bot by
   touch (or `forceActivate` over D-Bus) with the field at the bottom.
6. *Gestures.* Pinch to zoom on the Help screenshot, beside the wheel.
   Swipe gestures beyond that (a swipe for Back, an edge swipe for the
   conversation list) only if the maintainer chooses them after using steps
   1–5.
   *Exit:* pinch zooms at the fingers' midpoint.
   *Built 2026-12-01.* A `PinchHandler` on the Help screenshot
   (`HelpScreenshotView.qml`) zooms about the fingers' midpoint through the
   same `zoomAt` as the wheel. The press area under it no longer holds its
   press (`preventStealing`; nothing around the preview scrolls), so a
   finger's press can become a pinch, and the small pan the first finger
   made before the second arrived is undone; a pinch is never taken for a
   point or a crop. `tests/tst_HelpPreview.qml` pinches with two simulated
   fingers and checks the pixel under them stays put. The Help hints say
   "Pinch, scroll or use + and −". No swipe gestures were added (the
   maintainer chose pinch only).

*Live check, 2026-12-01 (virtual touchscreen).* None of the maintainer's
devices has a touch screen, so a uinput multitouch device
(`scripts/virtual_touch.py`: python-evdev, the user being in the `input`
group; KWin's tablet mode left off) drove
the running floating Happy Bot with real touch events, each checked with
a screenshot, and was removed after every gesture. Working: a tap on the
docked tab opens Happy Bot without focusing the field; Home's tiles,
Back and the conversation list's handle answer taps; Quick settings'
power row is named; the title row moves the window by finger; a finger's
swipe scrolls a chat and leaves the window still; Pin and Delete show on
every row. Found and fixed: a tap left its tool tip on screen, since Qt
counts the touch as a hover that stays (`AssistantToolTip.qml` waits
while the last press was a finger's); the floating shortcut's held-press
menu came up empty, since QtWayland opens a popup window only after a
mouse button or key press, so a held finger now opens Happy Bot and shows
the menu inside it (`floatingTouchMenu`, and `panelTouchMenu` for the
panel icon and bar, which could not be tried live: the panel here has no
Happy Bot widget); a held press that opened Happy Bot now counts as a
finger's (no keyboard); and, not touch's own, a chat opened with the
conversation list showing pushed its title row's buttons out of the
window, because the title could take half the window rather than half the
chat (`viewHeading`). Noted, not changed: a press on a slider's track
jumps it there, as with a mouse; and the drawer handle's wider area made
a binding loop, fixed by setting its width outright. Still open: the field
above the on-screen keyboard (needs plasma-keyboard started at login).
*Icons and room, 2026-12-01* (the maintainer, after the bigger controls:
the conversations handle's arrow looked small and off-centre, the input
box's buttons spilled out of it, and edit mode's × and grip covered the
cards' labels; "we can't make the controls smaller, the window will need
to be a little bigger"). The handle is a full fingertip-sized tab showing
the conversations icon over an arrow; the field's send and microphone
icons match the attach icon; the field is never narrower than its buttons
and some text (`AssistantField.qml` `minimumWidth`); Home's cards are at
square and at least big enough for the icon with a fingertip-sized ×
beside it and the grip under the label (`StartTiles.qml`
`smallestCell`), and the window's width is the width setting or what
four such cards need, whichever is more (`ResultsView.qml` `setWidth`).
Checked live with `scripts/virtual_touch.py`.

*Phase exit:* on a real touch screen (none of the maintainer's devices
has one, so the virtual touchscreen above stands in for it), the panel bar, floating shortcut, Home and every page
opened from it, a chat, the conversation list, the wizard's steps and
settings are each used with a finger and the on-screen keyboard alone,
then with a mouse and keyboard, in Native and a mascot theme.

**Later.** Native providers, broker-backed privileged actions, packaging
(AUR, KDE Store), non-stdio MCP transports. The full feature backlog and
the maintainer's priorities are in `docs/FEATURES.md`. Work is scheduled
when it is placed in a phase here. Image and voice input, first deferred
on 2026-11-23, were built
on 2026-11-25 once the maintainer gave the GPU service a vision projector
and the NPU service Whisper (see the findings below and the backlog's "Image
And Voice Input"). Phase 14 added on-demand spoken replies.

**Deferred: benchmark first-run chat recommendations.** On the Framework Desktop
with Radeon 8060S graphics, compare Qwen4-35B-A3B, Qwen3 4B, and Qwen3.8 27B
through Happy Bot's normal chat path. Give each model the same everyday questions
and tool tasks. Across repeated trials, record time to first visible text with
the model unloaded and already loaded, plus how often each task succeeds.
Record model tags, Ollama version, available graphics memory, and SSD offload
settings so the comparison can be repeated. Use the results to review the
wizard default for this hardware. Repeat on other hardware before extending
the recommendation to it.

**Rust rewrite for Linux and Windows — scheduled 2026-12-08, in progress in ken/happy-bot.** The maintainer
decided on 2026-12-07 that Happy Bot should never have been built in Python:
the whole project is to be written in Rust and run on Linux, other
distributions first, then Windows. macOS and other Apple platforms are not
targets. It
replaces the Python daemon, CLI and tools and the QML/Plasma interface.

The rewrite architecture covers:

- The Linux rewrite supports native Wayland only. Prioritize Plasma and
  GNOME, use Sway to catch KDE assumptions, and check COSMIC and Hyprland
  separately. Share one search window. Test the panel or launcher, global
  shortcuts and window control on each desktop, with a direct app launch
  when an integration is unavailable. See `docs/WAYLAND.md` in ken/happy-bot.
- In the rewrite's search field, Enter opens the selected match, initially
  the first result. A miss offers Ask. Only an explicit Ask can send text
  to a model. This supersedes the original plain-Enter scenario for the port.
- Preserve [CPU notification behavior](USAGE.md#cpu-temperature-alerts) when
  porting hardware monitoring. Keep channel limits, control and die values,
  sustained advisories and custom settings distinct. Use synthetic sensors
  to test heavy load and real alarm flags independently.
- Floating shortcut recovery (KDE fix, 2026-12-12). In Stage 5 of the Rust
  port, keep the shortcut independent of any hidden host window. After a
  display disconnects, restore one clickable shortcut on a usable display
  without restarting the app. Test both docked and free placement after
  repeated reconnects. See `tests/tst_FloatingDock.qml` and the Rust
  project's `docs/ARCHITECTURE.md`.
- One platform layer for everything that differs between systems today:
  window control (KWin, AT-SPI), desktop settings, notifications, the
  clipboard, file search (Baloo), package management (pacman, apt, dnf,
  zypper, Flatpak, winget), background services (systemd user units) and
  phone links (KDE Connect).
- Keeping what the user has already: settings, saved conversations, the
  document index and the downloaded models move over without a new setup.
- Feature parity with the Python build, checked against the acceptance
  scenarios above and the live assistant matrix (`docs/ASSISTANT-TESTS.md`).

## Phase Findings

**Phase 0 (passed 2026-11-22).**

- An inline text field works in a horizontal Plasma 6.8 panel on Wayland.
  The maintainer confirmed at the desktop: one click focuses it, typing lands in it, and
  Enter opens the results popup above the bar. The fallback was not needed
  as the default.
- The mechanism: the applet sets `Plasmoid.status` to
  `AcceptingInputStatus` before forcing focus into the field, and clears it
  when the field loses focus. The results popup is a `PlasmaCore.Dialog` of
  type `Tooltip` with `Qt.WindowDoesNotAcceptFocus`, so the field keeps
  focus while the popup is open and its buttons still take clicks.
- The fallback exists anyway as the applet's `inputInPopup` setting and is
  what vertical panels use: icon in the panel, focused popup with the field
  inside. It loads without errors but has not been exercised by a person.
  (Later inverted: the icon became the default and the field the
  `inputInPanel` option; see "After Phase 6" below.)
- Not yet verified by a person: focusing the bar with the applet's
  activation shortcut. Check it in Phase 6.
- QML load errors do not reach the terminal. Read them from
  `journalctl --user` for `plasmawindowed` or `plasmashell`.
- `PlasmaExtras.Popup` and `Plasmoid.containmentModes` do not exist; the
  first Phase 0 attempt used them and the applet never loaded.
- `scripts/install.sh` does not restart a daemon that is already running, so
  an upgrade keeps serving old code. Fix in Phase 1.

**Phase 1 (passed 2026-11-22).**

- Exit check, run against the installed daemon: no token returns 401; a
  valid token with an `Origin` header returns 403; a valid token returns
  200; the applet in the real panel reaches `/health` and recovers by
  itself within one poll after the daemon restarts with a new token.
- The applet reads the token by running `cat` through the
  `org.kde.plasma.plasma5support` "executable" data source. It works.
- `QtCore.StandardPaths.writableLocation()` returns a `file://` URL in QML,
  not a path. Strip the scheme before using it in a command.
- A running plasmashell keeps the applet QML it loaded. After an upgrade the
  panel needs `systemctl --user restart plasma-plasmashell.service` or a new
  login; `plasmawindowed` always loads the installed version.
- Do not set a panel's `AppletOrder` through plasmashell scripting. It left
  the widget outside the layout, drawn over other widgets. Add the widget
  with `addWidget` and let the user place it.
- The maintainer's panel requirements, now implemented as applet settings: the bar
  width and results size are configurable; the panel can show a button
  instead of the bar; clicking or focusing the bar never opens the popup.

**Phase 2 (passed 2026-11-22).**

- Exit check: with no model configured, the maintainer typed in the panel bar, saw
  matching files from his index, and opened one with Down and Enter. From
  the CLI the same search takes about 0.3 s. Killing the index server
  process was followed by a successful search: the daemon restarted it. The
  failure paths (crash during a call, a server that cannot start, a tool
  that reports an error) are covered by tests and return `tool_failed`.
  The roadmap's exit wording was changed to match: silent recovery is
  better than showing an error for a server that restarts fine.
- The MCP client is standard library only: newline-delimited JSON-RPC over
  the child's pipes. It works unchanged against both of the maintainer's servers.
- Both servers were set up through `happy-bot tools import` and
  `role set`, with no file edited by hand. Role proposals picked the right
  tool on each (`machine_context_search`, `web_search`).
- The maintainer's index is lexical for whole-machine search (full text over paths,
  extracted text, OCR, media tags). Its semantic ranking is only available
  per repository through `project_context_pack`, which needs a repository
  root and so cannot back the search bar. The agent can call it in Phase 3.
  Instant results therefore match words, not meaning.
- A search tool's first call after the daemon starts is slower because the
  server is started on demand.
- The maintainer chose live results while typing (two or more characters, 200 ms
  pause). Clicking or focusing the empty bar still opens nothing.
- Search tools return different shapes, so hits are extracted tolerantly
  (structured content, JSON text, then paths and links in plain text). Only
  objects with a location under a common key count, which keeps a tool's
  bookkeeping paths (index database, scan roots) out of the results.

**Phase 3 (passed 2026-11-22).**

- Exit check, run from the CLI on both models with the real index and web
  search tools:

  | Scenario | Local GPU model | Hosted model |
  |---|---|---|
  | Focused window and clipboard | passed, 6.6 s | passed, 2.7 s |
  | Find the roadmap document | passed, 5.8 s | passed, 2.3 s |
  | Today's news with links | passed, 19 s | passed, 5.2 s |

  The maintainer confirmed in the panel that answers stream in, tool lines appear, and
  the popup closes on Esc, the close button and any click outside.
- The hosted model was Anthropic's OpenAI-compatible endpoint. Its chat
  endpoint works with the plain bearer key, streaming and tools. Its model
  list does not (it needs a vendor header), which is why adding a model no
  longer depends on listing.
- QML `XMLHttpRequest` does deliver a streamed response incrementally at
  `readyState` LOADING (19 partial updates in a 1.3 s reply). No WebSocket
  is needed.
- `org.kde.KWin.queryWindowInfo`, which the original scaffold used for the
  active window, is an interactive click-to-pick call and hangs. Window state
  now comes from `kwin_bridge`, which loads a one-off KWin script that calls
  back over DBus. First call about 80 ms, then a few ms.
- New dependency: **PyGObject** (`gi`), for `Gio` DBus in `kwin_bridge`. It
  is the only way found to receive a result from a KWin script without
  owning a helper binary. It is imported lazily; without it the window tools
  report why and everything else works. Phase 5 needs it too (AT-SPI).
- The local model emits hidden reasoning before every answer and needs room
  for it, so requests set no output-token cap.
- Only `read` tools are offered to the model until the permission gate
  exists. Tools of a server the user did not mark read-only are withheld,
  except the ones assigned to a role.
- GUI-control spike (throwaway, nothing kept):
  - Setting `org.a11y.Status.IsEnabled` to true on the session bus made
    already-running Qt apps (Konsole, KWrite, plasmashell) and Firefox expose
    their accessibility trees at once, with `Press`/`click` actions on menus
    and buttons, readable through `gi.repository.Atspi` in about 10 ms per
    app. Before that, only helper processes were visible. GTK apps were not
    tested because none with a window was running. The flag was restored.
  - `org.kde.KWin.EIS.RemoteDesktop.connectToEIS` returned an input
    connection to an ordinary session process with no consent dialog, and
    `libei` is installed. Synthetic keyboard and pointer input can therefore
    be done natively; no key was actually sent.
  - The candidate MCP servers were not installed. With both native paths
    proven, bundling a third-party server would add a Rust or `uv` runtime to
    a project that must install in one go. Phase 5 builds tier 3 natively.

**Phase 4 (passed 2026-11-22).**

- Exit check on the local model, from the CLI with throwaway windows and
  files: two windows tiled left and right (16 s); volume set to 30% and dark
  mode recognised as already on (6 s); largest items in Downloads (8 s);
  three files renamed by modification date (21 s); clipboard summarised and
  written back (7 s); "external monitor only" correctly reported one
  display; a deletion request paused for approval, was declined, the file
  stayed, and the action log recorded it. The maintainer confirmed from the bar that
  the approval card's Allow moves the file to the trash and that a window
  request runs without asking.
- Not verified for real: connecting to Wi-Fi (this machine is wired and its
  Wi-Fi radio is off) and switching between two displays (one is connected).
  Both tools exist and their argument handling is tested.
- Risk is decided per call, not per tool. `run_command` uses `shell_risk`;
  file tools are `danger` only when a call passes `overwrite: true` onto an
  existing file, targets a system path, or trashes something. Making
  overwrite an explicit argument keeps the classifier and the handler in
  agreement: the handler never replaces anything the call did not ask to.
- An approval is only requested for a call that can succeed. The first
  panel test asked the maintainer to approve trashing a path that did not exist (the
  model guessed the folder), which looked like Allow doing nothing. Tools now
  have a `precheck` that runs before the gate.
- The model is told where the user's standard folders are. They follow the
  system's XDG user-dirs (what KDE's Locations page sets) and can be
  overridden with the assistant's `folders` setting; the maintainer asked for both.
- KWin applies window geometry after a script returns, so window tools
  report the geometry they requested rather than reading it back.
- Models pass window ids without their braces; ids match either way.
- The CLI declines approvals when it has no terminal, so a script cannot
  approve a dangerous action.
- The maintainer removed the Clipboard and Window quick buttons from the popup.
- There are about 45 built-in tools. The local model handles the full list;
  first-token latency was not measurably worse than with ten.

**Phase 5 (passed 2026-11-22).**

- Exit check on the text-only local model:
  - Qt: in a throwaway KWrite window the model pressed New File, entered
    text, opened Save As, filled in the path in the Save dialog and pressed
    Save. The file existed with the right content (68 s, 12 tool calls).
  - GTK: it entered text in a `zenity` (GTK 4) dialog and pressed OK; the
    dialog returned exactly that text (7.5 s).
  - The maintainer confirmed from the bar that "type hello into this window" typed into
    the editor he had been using.
- Keyboard input uses the `RemoteDesktop` portal's `NotifyKeyboardKeysym`,
  not KWin's EIS connection. The portal takes key symbols over DBus, so it
  needs no `libei` binding and no keyboard-layout mapping, and it asks the
  user once. The maintainer saw and approved the desktop's consent dialog; the restore
  token is saved so it should not reappear. Whether it stays silent after a
  new login has not been checked.
- Pressing a control that opens a modal dialog makes the AT-SPI call time
  out, because the application does not reply until the dialog closes. That
  is reported as "sent; the application is busy" rather than as a failure.
- Window titles change while an application is used ("Welcome", "Untitled",
  "Save File"), so addressing windows by title failed mid-task. GUI tools
  now return the stable window id and `ui_press` reports windows of the
  application that opened, closed or were retitled. Dialogs count as
  windows for this.
- "This window" from the bar is the topmost ordinary window, because while
  the user types the active window is the panel.
- A turn may now make 40 model requests (was 12); a multi-step GUI task
  needs a snapshot, an action and a check per step.
- Unnamed fields take their name from the label that points at them
  (`LABELLED_BY`) or their description.
- GUI risk is best-effort and says so: a press is `danger` when the
  control's label is destructive; Enter and typed commands in a terminal are
  checked like shell commands. Typing into a browser window is `danger` when
  the keyboard focus is in a field of the web page, or when that cannot be
  read, so text reaches a web form only after approval, as with `fill_form`
  (the maintainer, 2026-12-06). A password field on a page is never typed
  into. Pasting with a key press is not covered.
- Not built: pointer input and screenshot-and-click for vision models. No
  acceptance scenario needs them and neither local model has vision.
- Applications that publish no accessibility tree cannot be operated; the
  tool says so.

**Phase 6 (built 2026-11-22).**

- Testing setup from a fresh Plasma login remains on the installation test list.
- Checks completed on the maintainer's account:
  - Empty configuration: a second daemon started with an empty config and
    runtime directory reported nothing set up. Using only the calls the
    settings page makes (`/models/discover`, `/settings`, `/models/test`,
    `/tools/scan`, `/tools/import`) it reached a working setup with no file
    edited by hand: local model found and tested, file search and web search
    adopted from the scan.
  - From that setup, on the local model and on the hosted model: instant
    search, focused window and clipboard, finding a document, renaming files
    by date, tiling two windows, disk usage, a deletion that waited for
    approval and was declined, and filling in and confirming a GTK dialog.
    All passed. News was run on both models in Phase 3.
  - The maintainer confirmed the bar's right-click menu opens the settings dialog and
    the Assistant page shows the model, search tools, approvals and folders.
- Installer, checked 2026-11-23 against an empty throwaway home directory
  with `systemctl` and `qdbus6` replaced by recorders (so the real session
  was not touched): a first install placed the package, launchers and unit,
  enabled and restarted the daemon, asked Plasma to add the bar once, and
  warned that `~/.local/bin` was not on `PATH`; the installed command ran
  from that home without the checkout. A second run upgraded in place and
  did not add the bar again. `--uninstall` disabled the daemon, removed the
  bar from panels and every installed file, and kept the settings;
  `--purge` removed those too and left the home empty.
- Not verified by anyone: the installer on a real account that has never
  had the assistant (that the bar actually lands in the panel and the daemon
  starts at login), the portal consent staying granted after a new login,
  the applet's activation shortcut, connecting to Wi-Fi, switching between
  two displays, and the whole settings page flow driven by hand from a blank
  state.
- The `qmllint` on this machine's `PATH` is the Qt 5 one. It cannot parse
  these files, and Qt tools log to the journal unless
  `QT_FORCE_STDERR_LOGGING=1` is set, so earlier "lint passed" results for
  the applet meant nothing. Use `/usr/lib/qt6/bin/qmllint`. It found an id
  shadowing a property and a role named `state` clashing with `Item.state`.
- The settings pages can be loaded outside Plasma to catch load errors:
  `QT_FORCE_STDERR_LOGGING=1 QT_QPA_PLATFORM=offscreen qml6 ConfigSetup.qml`.
  `i18n` and `Plasmoid` are undefined there, which is expected noise.
- A text field in a panel takes right-clicks for itself, so Plasma's widget
  menu never appeared. The applet has its own right-click menu.
- A model service's `/v1/models` can be a catalogue: the NPU service lists
  50 models and has one loaded. Discovery asks the Ollama-style `/api/ps`
  where it exists and shows loaded models first, the rest on request.
- Probing every local listening port hits non-HTTP services (an SSH port
  answered with its banner). Probes treat any protocol error as "not a
  model service", and a failing endpoint now returns a JSON error instead of
  dropping the connection.
- A cost of the chosen approval policy, seen once: asked only to find a
  document, the local model created an empty folder first (`make_directory`
  is a change, so it ran unprompted) and then said so. Nothing was lost, and
  the action log recorded it. `happy-bot policy changes` prevents
  this class of surprise at the price of more prompts.

**After Phase 6: look and behaviour changes (2026-11-23, from the maintainer's use).**

- The panel shows only the assistant's icon; typing happens in a popup
  above it (Meta+Space or a click). Typing inside the panel made Plasma draw
  its own blue panel focus indicator, which a widget cannot switch off.
  The maintainer then asked for the panel search bar back as an option, the
  indicator accepted by whoever picks it: "Show in panel: Search bar" (the
  applet's `inputInPanel` and `barWidth` settings) restores the Phase 0
  field (`PanelBar.qml`), and the popup then only shows results, as a
  tooltip-type window that never takes focus. The icon stays the default
  and vertical panels always use it. It loads without QML errors in
  `plasmawindowed`; not yet tried by a person in a real panel. At the
  maintainer's request the logo at the bar's left end is a button of its
  own: a click opens the popup on the current conversation and the saved
  ones with nothing typed, and a second click closes it.
- File matches and the conversation take turns in the popup instead of
  sharing it; saved conversations are listed in a sidebar and kept for
  `history_days` (default 30) in `$XDG_DATA_HOME/happy-bot`.
- The popup sizes to its content from exact column heights. Sizing it from a
  ListView's estimated `contentHeight` made the window resize itself in a
  loop (it "jumped up and down").
- The maintainer asked it to install Ladybird and could not tell whether anything was
  happening. It was building from the AUR with a 10-minute limit and a final
  `sudo` step it could not answer, and it retried after being stopped.
  Now: running steps report progress every second, Stop kills the command,
  long requests end with a notification, commands that need a password are
  refused in the background and go to `run_in_terminal` instead, and
  installing system software is classed as `danger` (it was only removals).
- A second Ladybird attempt went wrong differently: `run_in_terminal`
  returned as soon as the window opened, so the model polled `ps` (18 times
  in 70 s), judged installs waiting for the maintainer's password "stuck", and killed
  them twice. `run_in_terminal` now waits for the command (run under
  `script` so prompts still work, with a status file for the exit code),
  reports "Waiting for you in the terminal window" as progress, and returns
  the exit status and output. Stop leaves the terminal running. The maintainer kept the
  approval rule as is: with tools running one at a time, nothing can kill
  the install while it runs.
- The maintainer's standing preference, then in the system prompt (since 2026-11-23 in
  his editable instructions): install from a pre-built package
  (repositories, `-bin`, Flatpak) before building from source, and never
  kill a program started for him unless asked.
- A third attempt installed Ladybird, but from an unofficial nightly
  (github.com/harilvfs) via `curl … | bash`, which ran without approval and
  used sudo to add `/etc/ssl/ladybird-ca-bundle.crt`. Official options
  existed: AUR `ladybird-bin` (it searched with `pacman -Ss`, which cannot
  see the AUR) and the project's Flatpak (it asked Flathub instead of the
  `ladybird` remote). Now a downloaded script run in one step is `danger`
  and the approval names its source, and the model must use official
  sources in order and ask before any third-party build. The maintainer had the
  nightly removed.
- The fourth attempt installed the official Flatpak correctly but it did not
  show in the launcher: the Plasma shell had been started without the
  Flatpak folders in `XDG_DATA_DIRS`. The maintainer's point: the assistant must finish
  installs itself. New tools `verify_app_install` (is the entry in a folder
  the running shell searches, and in the menu cache built for that list?)
  and `refresh_app_menu` (rebuild the cache; if the shell lacks the folder,
  update the session environment and restart the shell just after the
  request, since restarting mid-request would end it). The model may report
  an install as done only after verification.
- "Update my system" ran `pacman -Syu` and `yay -Su` twice: after the
  first pass the local model started the task again, then wrongly said no
  reboot was needed after a kernel upgrade. The terminal log had been read
  in Python text mode, which turns progress-bar carriage returns into
  newlines, so the model got 4000 characters of progress-bar redraws with
  the package list cut off (and systemd's OSC 3008 markers carrying the
  host and machine id). Now `tools/terminal_text.py` collapses redraws and
  strips escape sequences, results keep their start and end, a non-zero
  exit is a failed step, a terminal result says when a reboot is needed,
  and an approval-needing step that already succeeded in the same request
  is not run again.
- Verified with a real Konsole (a harmless command; nothing installed).
  Not verified: a real install, and whether the local model describes a
  declined action accurately (in one test it claimed to have opened the
  terminal after the user declined).

**Photo search through Immich (2026-11-29, the maintainer: Happy Bot could not find the photos of his
dog, which Immich keeps; "add it as a proper supported tool like the wiki and websearch and read aloud
in the setup wizard", and "Happy Bot should help users setup Immich if they don't have it").**

- Happy Bot asks Immich rather than understanding pictures itself: Immich's Smart Search for what is
  in a photo, its people for who (photo_library.py). Find a file shows a Photos group; the chat has a
  `search_photos` tool offered only to private AIs (the maintainer's choice), drawn as a card of
  thumbnails. A click opens Immich; the menu also opens the file when Immich keeps it here.
- The wizard's Photo search step connects an Immich found on this computer or elsewhere (least
  permissions: asset.read, asset.view, person.read) or sets one up (immich_setup.py): the official
  compose file pinned at a tested release, the user's account (they choose the sign-in), their
  picture folders read in place, weekly updates with a database backup (the maintainer's choice).
- Not tried against a real Immich in this pass: the maintainer runs one, and installing a second would
  run its picture model here; tests use a fake Immich.

**Happy Bot's own photo search (2026-11-29, the maintainer: "build our own simple version in case
someone doesn't want immich"; chose photo details only, with an offline place list).**

- The wizard's third way, **Search my picture folders**: no other app and no picture model. Each
  file's own details are read with the standard library (photo_details.py: EXIF dates, GPS and
  camera in JPEG, HEIC/AVIF, PNG, WebP, TIFF-based raw, RAF and CR3; video creation time and
  position, Apple's keys included), kept in a private SQLite index that is read again when the
  daemon starts, when the settings change and every 6 hours (photo_index.py).
- Places: the nearest town within 30 km from GeoNames' towns over 1,000 people (CC BY 4.0, about
  11 MB downloaded once; refused under Local only, when photos are still found by everything
  else). Queries understand years, months, seasons and "last month"-style dates (photo_query.py).
- It cannot find "dog": what a picture shows and who is in it stay Immich's. The chat tool says so
  to the model, so it does not promise what the index cannot see.

**Making pictures (2026-11-29, the maintainer: "Happy Bot needs a way to generate images. This
would be an optional thing users can setup in the wizard").** Built the same day (the maintainer:
"Build it now"); see the build notes at the end of this entry.

- A new optional wizard step, Image generation, offering best first: **Set it up for me** (local:
  a pinned stable-diffusion.cpp `sd-server`, Vulkan build so AMD, Intel and NVIDIA graphics all
  work, loopback only, a user unit like the local chat engine, in the large-downloads folder),
  **Connect my own generator** (an image server here or on the home network: stable-diffusion.cpp,
  LocalAI or anything with the OpenAI images API, plus ComfyUI and AUTOMATIC1111/Forge through
  their own APIs) and **Online services** (OpenAI, Google's Gemini image models, OpenRouter, or any
  service with the OpenAI images API, with the user's key). Ollama is no help here: its image
  generation never shipped on Linux and was withdrawn in August 2026.
- The local model is the user's pick, with sizes, speed and abilities shown: FLUX.2 [klein] 4B
  (Black Forest Labs, Apache 2.0, makes and edits pictures; recommended) or Z-Image-Turbo (makes
  pictures only; its licence to be confirmed before it is offered).
- Where: in chat (an image tool; the AI writes the prompt, the picture appears as a card with Save,
  Copy, Open and Set as wallpaper), editing an attached picture in chat (where the model or
  service can edit), and a "Make a picture" start-screen button with a prompt box, size and style,
  without the AI.
- Costs: online pictures count toward the existing spending cap, each shows what it cost, and one
  that would go over the cap stops and says so.
- Content: family-safe on by default for the local generator (the chat model, or a simple word
  check without one, refuses explicit or graphic requests), and a switch in the step turns it off
  for adults; online services keep their own rules.
- Testing: the maintainer allowed a real test on his computer: install the pinned server and a
  model into Happy Bot's large-downloads folder and make a few pictures on the Radeon 8060S, left
  for him to keep or remove from the wizard.
- Checked before building: stable-diffusion.cpp has no versioned releases, so a build per commit is
  pinned (`master-1154-3d0df00`, Vulkan zip with its SHA-256); `sd-server` speaks the OpenAI images
  API and takes a key file; each model file's size and SHA-256 come from Hugging Face; FLUX.2 [klein]
  4B, Z-Image-Turbo, their text encoders and VAEs are Apache 2.0. Online: OpenAI's `gpt-image-1` is
  shut down (default `gpt-image-2` at medium quality, about $0.05; its `usage` prices a picture
  exactly), Google's Imagen is shut down (Gemini image models through `generateContent`,
  `usageMetadata` priced exactly), OpenRouter has an Images API whose `usage.cost` is the cost.
- Build notes: pictures are kept privately with their conversation (`history_days`) and copied to
  Pictures/Happy Bot on Save; the start screen gets "Make a picture" while picture making is on;
  ComfyUI uses a standard Stable Diffusion graph, so other model families need their own graphs there.
- Built the same day (2026-11-29, the maintainer asked whether two models are enough, and about smaller
  and larger computers, new models and updates; "Build it now"):
  - A published picture-model list like the chat starters' (`starter_models.json`, refreshed daily,
    checked against upstream weekly by a script): the pinned stable-diffusion.cpp build, and per
    model its files and checksums, licence, abilities (make, edit, text in pictures), memory need
    and the sizes it is offered for. The wizard shows what fits this computer, best marked.
  - Sizes, all four: small 4–8 GB cards (FLUX.2 klein in a Q4 download with parts in main memory,
    768 pixels), middle 8–16 GB (today's choices), large 24 GB and up (a bigger, higher-quality
    model), and no graphics card (offered with a clear warning that a picture takes minutes).
  - Licences: free-licence models (Apache 2.0, MIT) and personal-use ones are both offered; each
    shows its licence terms, and only a free-licence model is marked recommended.
  - Updates: the installed generator updates itself weekly from the published list, with a test
    picture and the old build put back if it fails; new or better models only appear as
    suggestions in the wizard, so nothing large downloads without the user choosing it.
  - Verified from each model's own repository and stable-diffusion.cpp's docs and recipes (2026-11-29):
    listed are SDXS-512 (no graphics card; OpenRAIL++), compact FLUX.2 [klein] 4B and Z-Image-Turbo
    (small; Apache 2.0), FLUX.2 [klein] 4B and Z-Image-Turbo (mid-sized; Apache 2.0),
    ERNIE-Image-Turbo (large, recommended; Apache 2.0) and FLUX.2 [klein] 9B (large; FLUX
    Non-Commercial: personal use, pictures free to use). Left out: Qwen-Image 2.1 (research or
    evaluation only, narrower than personal use), FLUX.3 Image Klein (its licence text is gated and
    product use needs a commercial licence; garbled output on AMD Vulkan above 768 pixels, sd.cpp
    #2192), MiniMax H3-Image (its licence excludes the EU, UK, South Korea and USA),
    Qwen-Image-Edit-2511 and HiDream-O1 (free, but they need start-up options the unit does not set
    yet: `--model-args`, a vision projector, `--extra-sample-args`). The generator is pinned at
    `master-1156-7cf6887`.
  - Revision 2 (the same day): FLUX.2 [klein] 4B is recommended for large cards too, instead of
    ERNIE-Image-Turbo. Asked for "Big Sur", ERNIE drew a bear (it took the name literally) and added
    lettering despite being told not to, in 143 s; klein 4B drew the Big Sur coast in 16 to 23 s with no
    lettering. Make a picture now has the user's own AI write a short request out as a full
    description first (pictures.py `describe`), keeps each visit as a picture session listed under
    Conversations (picture_sessions.py), and lets the user delete a picture.
  - Picture settings with recommended defaults, adjustable in the wizard like a chat model's
    (the maintainer, the same day): quality (standard, or higher: twice the steps locally, OpenAI's
    high, 2K from Google and OpenRouter), keeping stray text out (on), detailed descriptions in chat
    (on), the monthly limit, and "Use recommended settings". Measured first on the maintainer's
    computer: 4, 6 and 8 steps of FLUX.2 [klein] 4B on one seed looked almost the same, so standard
    stays recommended; adding "with no text, letters, watermark or signature anywhere" removed the
    made-up lettering a "children's book illustration" prompt caused, so it is on by default.
  - Revision 3 (2026-12-01): the generator is pinned at `master-1171-f93d45b`, flagged by the weekly
    check. Happy Bot's own updater (picture_updates.py) moved the maintainer's install to it from
    `master-1156-7cf6887` and its test picture passed; the models are unchanged.

**Putting the NPU to work (2026-11-29, the maintainer: "Many systems mine included come with an NPU
now that Happy Bot should put to work"; chose AMD and Intel together, voice typing and meaning-index
embeddings first).** Planned, not yet placed in a phase (Phase 15 went to reading the web);
nothing built yet.

- Detection: every mainline NPU driver registers in the kernel's accel subsystem
  (`/dev/accel/accelN`, driver at `/sys/class/accel/accelN/device/driver`), so one check finds them all
  and the PCI ID names the generation. Only a recognised NPU with a working runtime is offered.
- Tier 1, supported: **AMD XDNA 2** (`amdxdna`; PCI `1022:17f0` Strix Point, Strix Halo and Krackan,
  and `17f2`, `17f3`, `1b0b`, `1b0c` that the driver also claims) through FastFlowLM, which runs
  Whisper and EmbeddingGemma (and chat models) on the NPU, on Linux since March 2026 (kernel 7.0+);
  **Intel NPU** (`intel_vpu` and Intel's user-space Level Zero driver; PCI `8086:7d1d` Meteor Lake,
  `ad1d` Arrow Lake, `643e` Lunar Lake, `b03e` Panther Lake, and `d71d`, `fd3e`) through OpenVINO
  GenAI (Apache-2.0: Whisper, Qwen3-Embedding-0.6B, chat models). Both behind one setup step.
- Tier 2, recognised and explained, not run: AMD XDNA 1 (`1022:1502`, Ryzen 7040/8040: a driver but
  no Linux runtime) and Qualcomm Hexagon on Snapdragon X2 (Linux developer preview, FastRPC driver
  still going upstream, no runtime).
- Out of scope for now: Rockchip RK3588 (`rocket`, TFLite vision only through Mesa Teflon), Hailo-10H
  (out-of-tree driver), Apple Neural Engine (no Linux driver), Arm Ethos-U and NXP (embedded),
  Qualcomm Cloud AI 100 (`qaic`, data centre).
- First uses: voice typing (Whisper on the NPU) and the meaning index's embeddings; chat models
  later. The NPU frees the graphics card and uses less power but is slower for larger models.
- Open before building: FastFlowLM's licence terms for its NPU kernels (whether Happy Bot may install
  it or only point to it); the Intel route away from Ubuntu; the meaning index's current Model2Vec
  vectors differ from an NPU embedding model's, so switching re-indexes. The maintainer's machine
  has an XDNA 2 NPU; running a runtime on it for real needs his go-ahead (no local inference
  without it); the Intel side can only be tested with stand-ins here.

**Setup only in the wizard (2026-11-28, the maintainer: "we have too much overlap with
what is in settings and what is in the setup wizard I prefer things to only be in the
setup wizard").**

- Chat models, voice typing, read aloud, file search, web search and offline Wikipedia
  are set up and managed only in the setup wizard (FirstRunSetup.qml). Settings' AI
  Model and Search & Tools pages are gone, and so is the Large downloads section of
  History & Folders.
- What only Settings had moved into the wizard, added to its steps without changing
  what they already showed: "Your models" (reorder, automatic ranking, Test, Remove)
  on the Chat step, Browser results and "Turn off" on the Web search step, and "Turn
  off" on the File search step.
- Settings' first page is now Setup (ConfigSetup.qml, SetupOverview.qml): each step
  with whether it is set up, opening the wizard on that step (`setup:<step>`, also
  `happy-bot app setup --step`), and the setup check.

**Settings dialog covers everything (2026-11-23, the maintainer: "the end user should
not need to configure anything in a file").**

- The dialog has five pages: AI Model, Search & Tools, Behaviour, History &
  Folders, and Search Bar (plus Plasma's Keyboard Shortcuts). Before this,
  model headers, context window and vision, tool-server environment values,
  commands, on/off and allowed tools, hand-picked role tools, connecting a
  server by hand, `history_days` and three of the six folders could be set
  only through the CLI or the file.
- New daemon settings, section `agent`: the user's own instructions (added
  to the system prompt), steps per request, the command time limit, the
  finish-notification delay, the terminal, and built-in action groups the
  user switches off. A switched-off group is left out of the tool list
  altogether, and the model is told so, rather than relying on it to obey.
- New applet settings: live results on or off, minimum characters, pause
  and result count.
- Left as environment variables, because no user needs them: the daemon's
  host and port, the CLI's daemon address, and the root broker path and
  group (the broker is only reported, not used, until broker-backed actions
  are built).
- The maintainer's standing preferences (official and pre-built install sources first,
  ask before third-party sources, never stop a program started for him) were
  hard-coded in the system prompt, so the new Instructions field showed
  nothing. They moved into `agent.instructions`: new users start from a
  distribution-neutral suggested text (`settings.SUGGESTED_INSTRUCTIONS`,
  "Restore suggested" on the page), and the maintainer's own Arch wording (pacman, then
  the AUR through yay preferring `-bin`, then the project's Flatpak remote)
  was written to his settings. The system prompt keeps only what the tools
  need to work (run installs in the terminal, verify an install).
- Verified: unit and endpoint tests; `qmllint`; every page loaded with
  `qml6` offscreen; every editor's save path exercised against a fake
  settings store. Not verified by a person in the real dialog.

**Backlog built (2026-11-23, the maintainer: "add and test all the pending features").**

The maintainer's four priorities came first, then the rest of `docs/FEATURES.md`, whose
status marks say what is built (●), partial (◐) and deferred (⏸, with the
reason). Where things live:

- Undo and trust: `undo_journal.py` and `tools/undo.py` (undo_change,
  recent_activity, tool_usage); the per-turn `actions` and `usage` on the
  `done` event (`agent_loop.py`), shown as "Not done: …" and model/token
  lines in the popup; `redaction.py` for hosted models; `agent.confirm_plans`.
- Media and phone: `session_dbus.py`, `tools/media.py` (MPRIS, sound
  devices, per-app volume, microphone, music by name, playlists),
  `tools/phone.py` (KDE Connect; SMS is `danger`, see below).
- Reminders and routines: `user_timers.py`, `tools/reminders.py`,
  `routines.py` (setting, prompt lines, unit sync), `tools/routine_tools.py`,
  the Routines & Reminders settings page, `ask --dry-run --notify`.
- Bar: `quick_answers.py`, `quick_results.py` (`/quick`), prefixes and
  recall (`barInput.js`), right-click file actions, drag and drop,
  `krunner_bridge.py` with `krunner/happy-bot.desktop`, and the
  global-shortcut entry `desktop/happy-bot-shortcuts.desktop`.
- More tools: `power.py`, `appearance.py`, `devices.py`, `defaults.py`,
  `documents.py`, `screen.py`, `workspace.py`, `software.py`,
  `developer.py`, `finding.py`, `notes.py`, `memory.py`, `plugins.py`.
- Platform: `mcp_http.py` (HTTP tool servers), `mcp_serve.py` (lend the
  built-in tools to other AI programs), `self_check.py` (`doctor`, "Check
  everything"), `personal_data.py` (`export`/`import`), `spend.py` (prices,
  monthly cap), local fallback model, `evaluation.py` (`eval`),
  `packaging/arch/PKGBUILD`, `plasmoid/…/Messages.sh`.

Checked live on the maintainer's desktop: quick results and KRunner matches over DBus;
a reminder that fired on time; a folder-watching routine that ran the local
model and notified; create-then-undo through the local model; `doctor` all
healthy; `eval` 8 of 8 on the local GPU model; media, phone, devices,
appearance, power, software and finding read tools; the package build. Not
checked by a person: every new settings control and popup change in the real
panel, ringing the phone, sending SMS, Bluetooth pairing, the global
shortcuts (KDE registers the entry at the next login), drag and drop.

Findings:

- A safety rule had to be added after a live check went wrong: a large
  data disk on the test machine is USB-attached and mounted under `/srv`, so it looked
  "removable", and checking the drive tool started a real unmount (it timed
  out at the password prompt; nothing was unmounted). Drives mounted outside
  the desktop's media folders are now refused, and mutating tools are no
  longer tried live against real devices.
- The test suite wrote into the maintainer's real undo journal and spending record,
  because tools record under `$XDG_RUNTIME_DIR` and `$XDG_DATA_HOME`.
  `tests/isolation.py` now gives every test process private folders; the
  stray entries were removed.
- Sending a text message (`send_sms`) and deleting saved routines, layouts or
  remembered facts are classed `danger`. SMS goes beyond the maintainer's two-part
  definition: a message to another person cannot be taken back.
- A second round built weather (`tools/weather.py`, Open-Meteo), mice,
  touchpads and key repeat (`appearance.py`), pinned conversations, routines
  that run when a drive is plugged in (a service the drive's device unit
  wants), finding a window by what it shows (`workspace.py`), opening
  folders and terminals (`apps.py`), a digest of turns dropped from long
  conversations (`conversation.trim_history`), media downloads with the
  user's yt-dlp, and an Open button on the "finished" notification. A
  third round added routines that run on joining a network or when the
  battery runs low (`routine_conditions.py`, checked every two minutes by a
  timer, firing once when the condition becomes true).
  `desktop_actions.open_assistant_popup` opens the popup by invoking the
  applet's "activate widget" shortcut action through KGlobalAccel; the maintainer saw
  the popup open when it was tried. The maintainer also confirmed the popup's settings
  gear works.
- Neither configured model takes images or audio; OCR (`text_from_image`) is
  the image route for now. Image and voice input, and a local model to test
  them, are deferred by the maintainer to a later phase.

**Phase 7 (started 2026-11-23).**

- One-press search setup: "Set up" next to Files and Web lists choices best
  first (`search_choices.py`) and "Use this" adds the tool, gives it the job
  and runs a test search, undoing everything if the test fails
  (`search_setup.py`). Choices: servers already set up for other AI
  programs that pass a test search; KDE's file index and the plocate
  database through `happy-bot file-index-serve` (`file_index_server.py`);
  for the web, a SearXNG found on this computer, DuckDuckGo (no key), Brave
  and Tavily (keys). The suggested packages were checked on npm and PyPI and
  started once to read their tool names; their versions are pinned.
- Findings from trying it against a throwaway daemon with empty settings:
  the wording guess offered an offline-encyclopedia server (openzim) for
  file search because its description mentions documents, so a found server
  must now return at least one path that exists on this computer. A port
  that speaks SSH broke the SearXNG probe until HTTP protocol errors were
  caught. plocate's database does not cover `/home` on this machine (a
  separate btrfs subvolume), so the file-names choice is offered only when
  the database reaches the user's home.
- Verified on that daemon: DuckDuckGo and the maintainer's own file index
  were set up with one press each and the bar's file search returned real
  files; a missing API key was refused before anything changed; a wrong
  SearXNG address failed its test and left the previous web search in
  place; KDE's file index was set up through the installed command. Not
  verified: switching KDE's file index on from the button (it was left off
  on the maintainer's account), and the settings page driven by a person.
- Typing permission: the Behaviour page shows whether typing into other
  apps is allowed and an "Allow…" button that shows Plasma's question now
  (`POST /typing/allow`). Not yet pressed by a person. Triggered once from
  the daemon on the maintainer's account: Plasma's portal received the
  request and nobody answered within the two minutes, so it stays unset.
- Answer cards: answers are drawn by `AnswerBody.qml`, which splits the
  Markdown (`answerParts.js`, tested in Node by `tests/test_answer_parts.py`)
  into text, code blocks (each with its language and its own Copy button)
  and lists of two or more file paths (rows with the file type's icon or a
  picture's thumbnail, opened with a click). A tool can now attach a card to
  a successful result (`Tool.card`, sent as `card` on `tool_result`); the
  weather tool reads its own text back into one, drawn by `WeatherCard.qml`
  under the step. Both were rendered offscreen with the KDE theme and
  looked right; neither has been seen in the real popup yet.
- A model per task, as the maintainer chose ("start quick, hand over"):
  with `agent.quick_model` set, every request starts on that model with at
  most `QUICK_MODEL_STEPS` (4) model requests. If it fails at any point or
  uses them all, the chosen model continues the same history (which holds
  the quick model's steps and results) after a notice, and the final `done`
  reports both models' actions. The quick model is skipped when it would
  break "local only" or the spending cap. Verified against a throwaway
  daemon: an unreachable quick model handed a request to the local GPU
  model, which answered, and the notice was recorded. Not verified: a real
  quick model running out of steps (covered by a scripted test).
- Updates: `check_updates` (read) reports what is waiting from the
  distribution (`checkupdates`), the AUR (`yay -Qua`) and Flatpak, warns
  when the kernel is among them, names any source it could not check
  instead of calling it up to date, and gives the single update command for
  `run_in_terminal`, after which the shell tool's existing restart check
  applies. On the maintainer's computer it reported nothing waiting, which
  matched the three commands run by hand. Installing an app from official
  sources was then verified with a real install the maintainer asked for:
  "install the KDE colour chooser" searched every source, ran
  `sudo pacman -S` in a terminal after approval, waited for the
  maintainer's password and confirmed the launcher entry; pacman's log and
  the desktop file agree. A real system update has not been run yet
  (nothing was waiting).
- Translations: `scripts/translations.sh` makes the template from every
  `i18n`/`i18np` call (all 329 distinct source strings checked present),
  merges `po/<lang>.po` files and compiles them into a staged copy of the
  applet; the installer and the Arch package install that copy, so compiled
  files never enter the checkout. A throwaway German file went through the
  real installer into the installed applet and was removed again. No
  translation exists; which languages to offer is the maintainer's call.
- Accessibility: result rows, saved conversations and the "Ask the
  assistant" row now have screen-reader names, and the Menu key or
  Shift+F10 opens the selected match's actions (before, only a right-click
  did). Not yet tried with Orca.
- Publishing the AUR package and the KDE Store entry is a public action on
  the maintainer's accounts and waits for him.
- AI Model page, after the maintainer found it confusing (2026-11-24): it now
  asks two questions, "Ask first" (`active_model`) and "If it fails, ask"
  (`agent.fallback_model`, local models only), and adds an AI three ways:
  found on this computer (each with "Ask first" or "Use if it fails"),
  "Online service…" (`model_presets.py`: twelve services, each with its key
  page, directions and suggested models, checked against the services' own
  documentation) or "By hand…". Every addition goes through
  `POST /models/use` (`model_setup.py`), which tests the model and removes
  it again if it does not answer. Checking the services showed that
  DeepSeek, Kimi and Gemini refuse a follow-up request unless the
  assistant's reasoning or tool-call signatures come back unchanged; the
  provider now keeps them as `echo` and sends them back only to the same
  address. Claude keys not scoped to a workspace need an extra header, so
  the Claude directions say to pick a workspace. Verified on a throwaway
  daemon: the NPU model set to answer first and the GPU model as backup
  (both answered and used tools), a refused OpenRouter key left nothing
  behind, and a missing key was asked for. The maintainer's own settings
  were set the same way (NPU first, GPU if it fails, no quicker model).
  Not verified: any online service with a real key.
- Still too confusing for the maintainer, so the page became one ordered
  list (`model_order`) with each AI's settings under it. The order replaces
  the main, backup and quicker-model settings: requests go down the list,
  a model that fails hands the request to the next, and one marked
  `hand_over_long` passes long requests on. Spending limits are per model
  (`monthly_cap`); a model over its limit is skipped. The maintainer
  allowed online models anywhere in the order (2026-11-24): the user places
  them, and the page marks them online; "local only" still skips them.
  Settings from before are converted on load (quick model first with
  `hand_over_long`, then the active one, then the fallback; the old total
  cap becomes each priced model's limit); the maintainer's converted to
  NPU first, GPU second. Verified on a throwaway daemon: with an
  unreachable model first and the GPU model second, the GPU model answered
  after a notice.
- Per-chat AI picker, at the maintainer's request: `ModelPicker.qml` sits
  beside the popup's field (in the header when the panel bar is used) and
  appears only with two or more AIs. "Automatic" follows `model_order`;
  picking one sends `model` with each request of the chat, the daemon keeps
  it on the conversation (`Conversation.model`) and returns it with the
  chat, and `/health` lists the AIs (name, online) for the picker. Plasma's
  own combo box made binding loops on its implicit size in the popup, which
  resizes to its content, so the picker uses the standard one at a fixed
  width. Loads without errors in `plasmawindowed`; not yet used by a person.
- OpenAI's newest models refused tools on `/chat/completions` when the
  maintainer added one ("Function tools with reasoning_effort are not
  supported for gpt-6-luna in /v1/chat/completions"). A second provider
  kind, `openai_responses` (`providers/openai_responses.py`), speaks OpenAI's
  Responses API from its documentation: flat tool definitions, the history
  as input items, `store: false`, and each response's output items
  (reasoning with its `encrypted_content`, messages, function calls) replayed
  unchanged through `echo`, which OpenAI requires with the tool results that
  follow. The OpenAI preset uses it; everything else stays on chat
  completions. Tested against recorded-style events; not yet with a real key.
- Prompt caching for Claude (the maintainer, 2026-12-07): Anthropic's OpenAI-compatible layer does not
  support caching, so each request re-read the whole prefix at the input price. A third kind,
  `anthropic` (`providers/anthropic_messages.py`), speaks the Messages API with the standard library:
  cache breakpoints on the last tool and the system text plus automatic caching for the conversation,
  adaptive thinking with `prefix_mismatch_behavior: "drop_block"` (Happy Bot edits some earlier turns),
  the reply's blocks replayed verbatim through `echo` while they match the message, and the cache
  counts carried in `TurnEnd` to spend.py. The Claude preset uses it.
- Floating button and hotkey, at the maintainer's request:
  `FloatingButton.qml` is a LayerShellQt surface on the top layer (above
  windows, below full screen, never focused), so the application in use
  stays active. Its position is the layer-shell margins from the screen's
  top left, saved as `floatingX`/`floatingY`; a test showed margins set
  after the window appears take effect only with a new frame, so each move
  redraws, and that QML must assign them as a plain `{left, top, ...}`
  object (`Qt.rect` gives wrong values). The hotkey is the widget's global
  shortcut, now also on the Search Bar page. Both call
  `openForApplication`: `GET /context/app` names the window in use (the
  topmost ordinary window, so the popup itself is never it; the name comes
  from its desktop entry), the popup shows "Helping with: …", and each
  request carries it as `about_window`, which `ask_stream` turns into a
  note at the start of the model's copy only. Seen working: the button
  appearing in place from the widget (checked by its colour in a
  screenshot). Not yet tried by a person: clicking, dragging, the hotkey.
- The maintainer found the button only handed over to the panel bar, which
  users may not show. The floating window now opens into Happy Bot itself:
  it grows from the button toward the middle of the screen and holds the
  same `ResultsView.qml` as the popup (field on the side nearest the
  button, then matches or the conversation), takes the keyboard only while
  open (layer-shell "on demand") and closes on a click elsewhere, Escape or
  its close button. While it is open it is main.qml's `surface` for the
  keyboard handlers. With the button on, the hotkey opens it too. A test
  copy started open showed the field and AI picker in place.
- The floating button's right-click first opened the widget's own menu,
  whose "Remove from panel" removes the whole widget, floating button
  included; the maintainer's widget was removed that way (2026-11-23,
  23:41) and was put back with its search bar, mascot and floating button
  switched on. The floating button now has its own menu (settings, new
  conversation, hide the floating button) without that entry.
- The maintainer then asked for Happy Bot to be an app of its own that also
  has a Plasma widget, so it is in the application list and works floating
  or from the panel. `happy-bot-app` runs the widget in Plasma's
  `plasmawindowed --statusnotifier`, which gives it the "application" form
  factor; there it hides plasmawindowed's window and is only the floating
  Happy Bot (the panel widget no longer has a floating button, so there is
  never a second one). The menu entry `io.github.dragonswithin.happybot.desktop`
  runs the launcher; a second launch reaches the running app through the
  daemon (`happy-bot app show` → `POST /app/show`, which the app waits for
  on `GET /app/wait`), because its tray entry is not registered while its
  window is hidden. Starting it now or at login is on the Search Bar page
  (`POST /app`, `app_control.py`). KWin counts the floating window as an
  ordinary window, so the "window in use" lookup skips Happy Bot's and
  Plasma's own. Verified: the app starts with its window hidden and the
  button in place; "show" opened it (720×324, focused) and a second one
  closed it; the window in use stayed Konsole while it was open; an
  install restarts a running app on the new version.
- Settings belong to the app (the maintainer, 2026-11-24): the panel
  widget's own settings are only what concerns it (icon or search bar, the
  bar's width, the daemon's address). Happy Bot's look and feel moved from
  each copy's Plasma settings into the daemon's `ui` settings
  (`ui_settings.py`, `POST /ui`, read with `/health`), so the panel widget
  and the app match, including the mascot. The dialog's page list depends
  on the copy (`config.qml`): the app shows Appearance and the five daemon
  pages, the panel only Panel. The dialog opens on the first page even when
  it is hidden, so that page is one entry that is Appearance or Panel. In
  the panel, "Configure Happy Bot…" opens the app's settings, starting the
  app if needed (`POST /app/show` with "settings"; the wait's answer
  carries the action and its age so a just-started app still acts on it).
  Each copy handed over its old values once ("imported"): the maintainer's
  robot mascot came from the panel and the floating position from the app.
  The hotkey stays the app copy's own desktop shortcut. Verified: both
  copies show the robot; each settings dialog showed the right pages.
  A change made in one copy reaches the other within the 12-second status
  check.
- The maintainer found two X buttons when opening the floating Happy Bot:
  the "Helping with" line's (which only stopped sharing the application)
  and, only once something showed below the field, the header's. Clicking
  the first did not close Happy Bot. The application awareness is now
  invisible, as the maintainer asked: no "Helping with" line, and the note
  to the model is worded as background that it ignores when the user asks
  about something else. The floating Happy Bot always shows its header
  (`ResultsView.alwaysShowHeader`), so its one close button is always there.
- Asked to put the wallpaper back to a slideshow of a folder, the model
  (Qwen 3.6 on the NPU) found no tool for it: set_wallpaper took one
  picture only. It wrote invented keys into kdeglobals, quit plasmashell
  and started it again from a shell command, so the new shell lived inside
  Happy Bot's own service, and twice said it was done without checking; the
  wallpaper never changed. set_wallpaper now takes a folder for a slideshow
  (through Plasma's desktop scripting, at once, no restart) and reads the
  result back before reporting it; quitting, killing or hand-starting the
  desktop shell or KWin is now `danger`, its reason naming
  `systemctl --user restart plasma-plasmashell.service`; and the
  instructions say a change is done only once seen to take.
- The maintainer found file results popping up over a reply typed into an
  open conversation, and over "Search the web". Typing no longer searches
  at all (the `instant_*` settings are retired and dropped from stored
  settings); only "Find a file" on the welcome screen opens a file finder
  (`AssistantSession.findingFiles`) with matches as the user types; a click
  (or Down and Enter) opens one, Enter alone asks the assistant to find it. The labelled
  "Close chat" button replaces the bare "+" that already went back to the
  welcome screen, and "Desktop help" names the application in use ("Help
  with Kate", from `/context/app`, now with the icon from its desktop
  entry), so the application awareness is visible where it is offered.
- The maintainer could not find how to get the panel search bar back: it
  was behind a second right-click entry, "Panel widget settings…", beside
  "Configure Happy Bot…", and the Appearance and Panel pages each had an
  "Advanced" daemon address that said not to use it. Happy Bot now has one
  settings dialog: the app's Appearance page sets the panel widget's icon
  or search bar and the bar's width through the Plasma shell
  (`panel_widget.py`, `/panel`), the second menu entry is gone, the
  widget's own Plasma page only points to the app's settings, and the
  address has no field (it stays a hand-edited setting).
- Asked what the context-aware help really did: it only told the model the
  application's name and window title. The maintainer chose a privacy
  setting (`agent.app_context`: off, AIs on this computer only, any AI;
  default local) and richer context: version info with every request from
  an application, and for a chat started with "Help with …" the selection,
  the window's controls and its open file (`app_snapshot.py`). The note and
  private tool results (`Tool.private`: ui_snapshot, ui_get_text,
  selected_text) are kept apart in the history (`Message.context`,
  `Message.private`) and each model's copy is built by
  `app_context.for_model`, which also closes a gap found on the way: tool
  results read by a local model reached a later online one unredacted.
  Konsole publishes no accessibility interface, so its controls cannot be
  read; Dolphin's could (101 controls, a note of about 5,000 characters).
  Screenshots for picture-capable models wait on image support in the
  providers: the `vision` model setting is stored but nothing sends images.
- Screenshots followed: both providers send pictures (`Message.images`,
  `providers.base.image_data_url`), and the maintainer marked the online
  AIs as seeing pictures. The capture first ran when Happy Bot opened; the
  maintainer refused that ("users would get very upset if it took pictures
  at launch"), so it happens only after "Help with …" is clicked
  (`POST /context/screenshot`): KWin makes the application active, Spectacle
  captures that window once KWin reports it active, and the popup or
  floating view stays open (`holdOpen`) and takes focus back. The panel
  widget also noted no application ("Desktop help" always); it now notes
  the topmost window as the floating button does.
- The maintainer asked Gemini for help with Konsole and saw several failed
  tool calls ("arguments were not valid JSON ... Extra data"). Captured
  live: Gemini's OpenAI-compatible stream sends each tool call whole, with
  its own `id` and no `index`; the provider filed every fragment without an
  index under 0, gluing parallel calls into one (`{}{"query":...}`) and
  losing the rest. `openai_compatible._tool_call_slot` keeps calls apart by
  id when there is no index (and when an index is reused with a new id);
  checked against Gemini afterwards: two calls, both valid.
- So that other services' differences are caught before users meet them,
  `model_check.py` checks each configured AI through the real provider
  code: a streamed answer, one tool call with nested arguments, two calls
  at once, its own tool call and result sent back (echo), a conversation
  another AI started (hand-over), and a picture for `vision` models
  (`POST /models/check`, `happy-bot model check [NAME|--all]`, the AI Model
  page's Test). With the provider fix reverted it fails Gemini's parallel
  calls; with it, all five configured AIs (NPU, GPU, Claude, Gemini, GPT)
  passed every check on 2026-11-24, the online three naming the test
  picture's colour.
- Two follow-ups the maintainer chose: adding an AI now runs the full
  check (`model_setup.use`; one that does not answer is not kept, a problem
  is named in the message), and the test suite replays real services'
  recorded replies (`tests/test_recorded_replies.py`, recorded by
  `scripts/record_model_replies.py` for FastFlowLM, llama.cpp, Anthropic,
  Gemini and OpenAI's Responses API on 2026-11-24). Recordings are synthetic
  requests' replies only, scanned for keys and personal details before they
  are saved; the maintainer chose to keep them in the repository, an
  exception to "no command output in the repo". With the Gemini fix
  reverted, the replay fails on Gemini's parallel calls.

**From the maintainer's use (2026-11-25).**

- Search, after three rounds of the maintainer's use: the panel's search
  bar is a launcher-style search. As the user types, applications, settings
  pages, answers, saved chats and files show right above the bar
  (`PanelResults.qml`, a Plasma dialog that never takes the keyboard, so
  typing stays in the bar), under headings with applications first
  (`Look.groupHits`); Enter opens the top one, waiting for results if typed
  before them, and the AI is asked only from the "Ask Happy Bot about …"
  row. Typing "minecraft" had given an AI conversation instead of the
  installed Prism Launcher. The popup and the floating Happy Bot are the
  assistant again (typing there is a request); "Find a file" searches the
  same way as the bar. Open windows were dropped from results as odd. The
  bar clears after a result is opened, a request asked, or a click away.
- Browser bookmarks and recently visited websites can join those results,
  each switched on under Appearance → Search (`browsers.py`: Firefox and
  Chromium families, native and Flatpak, from private copies of their
  databases, kept in memory and never sent anywhere).
- Software: the search marks what is already installed (the model had
  offered to install Prism Launcher, which was installed), and with Shelly
  present the model installs through `shelly install` in a terminal, which
  `shell_risk` treats like `pacman -S`.
- Pictures: whether a model on this computer takes images is asked of its
  service when it is added (`model_discovery.sees_pictures`: llama.cpp's
  model list, or an Ollama-style `/api/show`); the GPU model passed the full
  check, naming the test picture. The NPU model also reports vision, but its
  runbook keeps picture work on the GPU, so it is left unmarked.
- Voice (`voice.py`): a microphone in the bar, the popup and the floating
  Happy Bot, and a "Talk to Happy Bot" shortcut. PipeWire records until a
  pause; only audio with speech is sent (Whisper "hears" "you" in silence),
  loudness-normalized 16 kHz mono with the language set, as the
  maintainer's Whisper needs; the text goes to the AI at once. The
  maintainer's first try with a weak microphone worked but missed words;
  judging that waits for a better microphone.
- Answer buttons (`tools/choices.py`): the AI can ask one short question
  with answer buttons or offer next steps to click; the turn ends there
  (`Tool.ends_turn`). Offered only to Happy Bot's own window. Live on the GPU
  model, "minecraft" offered "Open Prism Launcher" and two installs; a plain
  question got none. Thinking was left as it is: the GPU model's template
  only switches it on or off.
- The mascot gets live readings once a second (`system_sensors.py`: the CPU
  sensor with its own limit, PSI memory stalls, the default route's byte
  counters, reset on interface change, counter reset and resume). Checked
  live: a real download raised the download pose, a microphone capture
  during it took over, and the download pose came back after it.
- Fixes from use: the Behaviour page's two sets of choices acted as one
  (radio buttons sharing a parent; now `ButtonGroup`s); long instructions
  drew over the buttons (a fixed-height `ScrollView`); scrolling a settings
  page over a number box changed it (the popup width went from 30 to 22;
  number boxes now ignore the wheel); the floating view showed only its
  field when opening downward (anchors switched at run time; now placed by
  `y`); the finished-request notification can be switched off and shows the
  mascot when that is chosen.

**Phase 8 (built 2026-11-25).**

- Instant commands (`quick_commands.py`) are recognised from a fixed set of
  phrasings and come first in the results ("Do it now"); the result carries
  only the typed words, which the daemon parses again before running the
  built-in tool, so a request can do no more than typing. Words that are
  commands only when read loosely ("play", "sleep") are left out because
  Enter runs them at once. Checked live: "volume N" at the current volume
  ran `set_volume` for real and wrote the action log. A command that ran
  shows its title in Plasma's on-screen display (`org.kde.osdService`);
  one that fails opens the popup with the error.
- Characters (`characters.py`): emoji come from Plasma's own emoji picker
  dictionaries (`/usr/share/plasma/emoji/<language>.dict`, plasma-desktop),
  which turned out to be Qt's `qCompress` of a little-endian `QDataStream`;
  all 3,943 English entries parse exactly. Symbols come from Python's
  Unicode names over the blocks people type symbols from. Whole-word
  matches rank above prefixes ("pi character" gives π, not "pick"), and
  "right" counts as whole in "rightwards".
- Recent items (`usage_history.py`, `quick_results.recent`) read KDE's
  activity manager database read-only, the record the launcher's own
  Recent lists use. On the maintainer's account it holds applications, files,
  System Settings pages and, from Chromium, web pages; web pages are shown
  only with recent websites switched on. Files under `/tmp`, `/run` and the
  runtime folder are skipped, as is Happy Bot's own launcher. The chips are
  the same hits as rows (`RecentChips.qml`), so Down/Up and Enter work on
  them; nothing starts selected, so Enter on the empty bar still opens the
  popup, and Up from the field still recalls earlier requests.
- Application actions (`app_actions.py`): the package is found from the
  launcher file (Flatpak export folder, else `pacman -Qqo`, AUR when
  foreign). Update and Uninstall open a terminal with the user's package
  manager (Shelly's `update`/`remove` when installed), where the user
  confirms; without Shelly a distribution package's Update is the whole
  `sudo pacman -Syu`, because Arch does not support updating one package
  alone. Start at login writes the autostart entry, or `Hidden=true` over a
  system one. Each is written to the action log.
- After using it, the maintainer asked for the same chips in the popup's
  "Find a file", then for "Search the web" to work like it: a web finder
  (`AssistantSession.finder` "web") shows recent websites as chips, then
  matching bookmarks and visited websites and, after a 600 ms pause and
  from three characters, pages from the user's web search tool
  (`GET /search/web`, `instant_search.search_web`, under "On the web" with
  address and snippet); Enter opens one, the Ask row asks the AI to search.
  The maintainer's SearXNG answers in "Title:/Description:/URL:" blocks,
  which gave bare addresses until `extract_hits` learned to read such
  `Key: value` records; checked live, 0.7 to 1.5 s per search.
- Rendered offscreen with the KDE theme (rows with glyphs, chips with a
  selection) and checked against a throwaway daemon (commands, characters,
  application info, refusals). Not yet seen in the real panel: installing
  the widget replaces the running one, which waits for the maintainer.

**Phase 9 (built 2026-11-25).**

- The shortcut (`desktop/happy-bot-shortcuts.desktop`, "Fix selected text",
  `happy-bot app fix`) reaches the app as a "fix" show request; the daemon
  notes the selection and its window at that moment (`selection_fix`),
  before the app opens, and the app shows them in `SelectionFixCard.qml`.
  Checked live: a primary selection set by hand was noted with its window,
  and a Kwi window was recognised as a terminal, where Replace is refused.
- The rewrite (`text_rewrite.py`) asks the first AI in the user's order
  that the `app_context` privacy setting lets see text from applications,
  once, without tools. On the maintainer's GPU model it took 15 s, nearly
  all hidden thinking; asking a local service to skip thinking
  (`chat_template_kwargs`, `create_provider(no_thinking=True)`, retried
  without on HTTP 400) made it 0.3 to 0.5 s with the same results.
  Conversations still think.
- Prompt findings, from live tries: under the rewriting instructions
  Explain rewrote the text, so it has its own; asked to say when a text was
  already in the user's language, the model called Spanish English, so
  Translate now names the language on its first line and the code compares
  it (English text, German, Spanish and two-line French all came out
  right). A typed instruction ("translate into French") is used as is.
- Replace pastes rather than types (`selection_fix.replace`): the clipboard
  is kept, the result put on it, the window brought forward, Ctrl+V pressed
  through the typing portal, and the old clipboard put back a second
  later. Happy Bot closes first so the application takes the paste. Not
  yet tried in a real application.

**Phase 10 (built 2026-11-25).**

- The maintainer's computer already kept English Wikipedia (maxi, 119 GB)
  for another AI program's openzim reader, updated by a monthly system
  timer of their own. Setup finds such folders through the readers other
  AI programs were given (`wikipedia_library.find_folders`), besides Happy
  Bot's own folder, Kiwix desktop's and Downloads/Documents, and leaves a
  folder alone when another updater's lock file is there.
- Reader: openzim-mcp (PyPI, pinned at 3.5.2 after starting it against the
  real archive; an installed `openzim-mcp` is used as is), read-only, lending
  the AI three of its eight tools. Its title search is fast (0.2 to 0.5 s)
  but its prefix suggestions ranked "PYTH" and "PYTHIA" over Python, so the
  finder uses the exact title plus full-text search (0.5 to 1.8 s).
- Articles: the reader's own text conversion turned the infobox into a heap
  of table cells, so the article's HTML is fetched raw (0.1 s) and cleaned by
  `wikipedia_reader.ArticleCleaner` (Python's `html.parser`, no new
  dependency). Matching classes by substring emptied the page (its body
  class contains "toc"); whole class names fixed it. Qt draws `_italic_` as
  underline, so italics use `*`. Links keep the article path, which the
  archive stores unencoded ("Windsor,_Ontario"), so paths are decoded.
- Downloads (`wikipedia_catalog`) follow the maintainer's own updater:
  Kiwix's listing, a resumable `.partial` file, SHA-256 from Kiwix, an
  atomic rename, older builds removed; tested with a fake Kiwix, not with
  a real multi-gigabyte download. The monthly user timer runs `happy-bot
  wikipedia update`, which needs no daemon.
- Checked live against a throwaway daemon with the maintainer's settings:
  setup found /srv/services/zim and kept updating off, the finder and
  articles worked, the self-check reported it, and turning it off kept
  the archive.
- First built as a fourth button on the start screen, which turned its one
  row of square buttons into a taller 2×2 grid of wide ones. The maintainer
  wanted it under "Search the web", not as a button: the start screen is
  back as it was. A Web | Wikipedia switch in the web finder came next; the
  maintainer preferred no switch, so the web finder now searches the
  offline Wikipedia too and lists its articles under their own heading
  before the web's pages, as file search groups its results
  (`AssistantSession.wikiHits`, `Look.hitGroups`). A Wikipedia problem
  hides only its own heading.
- Articles: the maintainer found the text view a hard-to-read block without
  pictures and chose the real page inside Happy Bot. ArticleWebView.qml
  shows the archive's own page in a QtWebEngine view, loaded from a separate
  loopback server (`wikipedia_pages`: a secret path, a Host check, a
  policy allowing nothing from outside it, so reading never contacts the
  internet); the daemon's own API still refuses browsers. A throwaway
  widget showed QtWebEngine works inside plasmawindowed; inside plasmashell
  it is loaded through a Loader that falls back to the text view. The first
  render missed pictures and style sheets: openzim-mcp rate-limits reads
  (about 10 a second) and a page asks for 60 or more at once, so Happy Bot's
  reader raises its limit (`wikipedia_setup.READER_ENV`) and a refused read
  waits and retries. Wide tables made the page scroll sideways; a small
  added style sheet keeps it to the view's width. Rendered in plasmawindowed:
  the Detroit page with its infobox and every picture.
- Opening a chat in the sidebar during a search showed it behind the search;
  it now leaves the search first.
- In a normal chat the local model had the Wikipedia tools but searched the
  web and read the same article from wikipedia.org. The system prompt now
  says, when the reader's question tool is lent to the AI, to look facts up
  in the offline Wikipedia first and use the web for news and what it lacks
  (`agent_loop.system_prompt`, `wikipedia_tool`). Checked live on the GPU
  model: "When was the Eiffel Tower built?" took one offline lookup and no
  web search; "latest KDE Plasma news this week" still searched the web.
- Readers set up before the read limit was raised get it when the daemon
  starts (`wikipedia_setup.upgraded_settings`); the maintainer's did.

**Phase 10, the offline library (built 2026-11-29).**

- The modules named in the findings above were renamed when the feature
  widened: `wikipedia_library`, `wikipedia_setup`, `wikipedia_reader`,
  `wikipedia_pages` and `wikipedia_routes` are `offline_library`,
  `offline_setup`, `offline_reader`, `offline_pages` and `offline_routes`;
  `wikipedia_catalog` is `kiwix_catalog`; WikipediaSetup.qml is
  OfflineLibrarySetup.qml; `AssistantSession.wikiHits` is `libraryHits`; the
  endpoints are under `/library`; and the settings group is `library`, with
  `folders` and `books` in place of one `folder` and one `book` (a saved
  `wikipedia` group is converted when it is read,
  `offline_library.from_wikipedia`). New owners: `offline_catalog` (what is
  offered and why), `offline_downloads` (the queue) and `offline_updates`
  (checks and the monthly job).
- What is offered is a chosen list, not Kiwix's whole catalogue (1,318 English
  entries on 2026-11-29): 74 offers in nine groups, each book checked against
  Kiwix's listings and each description against Kiwix's own title and summary.
  Sizes and build dates are read from the listing pages each time, fifteen of
  them, fetched together and kept for fifteen minutes (3.8 s the first time).
- Video and scanned-book collections (TED 85 GB, Khan Academy 168 GB,
  CrashCourse 23 GB, Survivor Library 205 GB) were first left out, because
  openzim-mcp hands an entry over whole, base64 in one reply, and refuses
  anything over 25 MB (its `content_offset` does not apply to binary reads).
  The maintainer asked for them to be listed and viewable. A ZIM archive stores
  such files uncompressed, so `zim_entries` finds an entry's bytes in the
  archive file itself (the header, a binary search of the path pointer list,
  the cluster's offsets; the standard library only) and the page server sends
  them from the file, honouring `Range`. Compared byte for byte with the reader
  on four of Kiwix's archives: 70 files identical (videos, PDFs, pictures,
  fonts), none different, and a lookup in the 119 GB Wikipedia took about a
  millisecond. Everything the archive stores as it is now comes this way,
  pictures included, which also takes most of a page's requests off the
  reader; pages, style sheets and scripts are compressed and still come
  through it.
- Seen in the real ArticleWebView.qml, drawn offscreen against the real page
  server: a TED talk (a 9.9 MB WebM) played, and seeking to 2:00 worked; a PDF
  book opened in the view's own PDF reader once `pdfViewerEnabled` was set and
  the reader's internal frame was allowed; a document library's front page
  listed its books, whose links ask for a new window and now open in the view,
  with Back returning to the list.
- Kiwix builds CrashCourse, Khan Academy and the document libraries without a
  search index, so the finder cannot find their pages by content. Typing an
  archive's name ("ted", "khan", "arch") lists its front page first
  (`zim_entries.main_page`), and they are browsed from there.
- Recommendations come from the computer: `ID` and `ID_LIKE` in
  `/etc/os-release` for the distribution's wiki, and programs on `PATH` for
  documentation. Python and Bash are on almost every Linux system, so
  documentation is recommended only where Git is installed too. Recommended
  offers are taken in the list's order while they fit in 40% of the free space;
  Wikipedia comes without pictures when that fits and as introductions when it
  does not. On the maintainer's computer (CachyOS, Wikipedia already in use):
  Wiktionary, the ArchWiki, Unix & Linux, the manual pages and sixteen
  documentation sets, 15 GB in all, and not the Gentoo or Alpine wikis or Ask
  Ubuntu. An archive already on the computer is not recommended again in
  another edition.
- openzim-mcp 3.5.2 takes several folders. With more than one archive its
  question tool asks for the file to be named, so the system prompt lists the
  archives in use with their files. Its search fans out across archives in one
  call and answers per archive (0.8 to 1.4 s over the 119 GB Wikipedia and the
  ArchWiki together); the finder takes matches from each archive in turn. The
  ArchWiki archive holds every translation, and five of its first six matches
  for "pacman" were translations, so those titles are left out and each archive
  is asked for twelve matches.
- A page's address on the loopback page server names its archive
  (`/<token>/<book>/<entry>`), so a page's relative links stay in its own
  archive.
- Checked live on the maintainer's computer: the saved `wikipedia` settings
  loaded as a library, the monthly timer was replaced by
  `happy-bot-library-update`, and search, the page and the text view answered
  from the installed daemon. A second archive (the ArchWiki, 37 MB, fetched by
  hand and checked against Kiwix's checksum) was read beside Wikipedia through
  the real reader with settings held in memory. The wizard page was drawn
  offscreen with the real offers in a mascot theme and in Native. Not yet done:
  a download started from the wizard by a person, the page used on the real
  desktop, and any of the four large video and book collections themselves
  (the video and PDF checks used a 40 MB TED topic and a 20 MB document
  library). The web view's handling of links and PDFs has no automated test:
  it needs a web engine and a page server, and was checked by hand as above.

**Phase 11 (built 2026-11-25).**

- The maintainer chose the name "Start screen", a live overview with the
  programs (not full System Monitor parity), buttons that can be switched
  on and off and reordered, and one row of smaller squares for four or more.
  The setting is `ui.start_screen` (`ui_settings`, default the three
  buttons before, so System info is opt-in), edited since 2026-11-30 in
  the start screen's own edit mode (StartTiles.qml, which also sets
  `ui.start_screen_places` and `ui.start_greeting`). The start screen uses
  three columns, four once there are four or more buttons, so fewer buttons
  leave room rather than stretching wide.
- System info (`system_monitor`, `system_routes`, SystemInfoView.qml):
  the graphs reuse the mascot's once-a-second sensor readings, kept for five
  minutes in memory (`History`, fed from `daemon_http.serve`), so they cost
  no extra sampling. Graphics come from sysfs (AMD/Intel) or `nvidia-smi`;
  the maintainer's Radeon 8060S is an APU whose shared memory (GTT) is
  shown beside its own. Programs are read from `/proc`, their CPU share
  measured between looks. A program's owner is read from its status file's
  `Uid:` line: the file's owner is root for KWin (it has extra
  capabilities). Stop asks first, then sends SIGTERM to the user's own
  programs only, never the shell, KWin or Happy Bot's daemon, and is
  logged.
- Rendered offscreen with this computer's real readings; not yet used by
  a person.

**Phase 12.** The floating mascot and the generated panel and tray icons
use the same gold-note artwork. The Qt rendering tests cover the pose with
animation disabled, its priority alongside recording and network activity,
and returning to the resting face after a nudge clears. The daemon checks
battery, disk and restart indicators once a minute. Every 15 minutes it
reads available pacman, apt or dnf update metadata from local caches.
**Settings → Notifications** lets the user disable individual checks or turn off all helpful nudges.

Each of the ten robots and the Native theme has its own set of short sounds for opening the
assistant, an error, long task completion, an alarm, a reminder, a request
for attention, microphone ready, recording finished, background job completion
and a newly active nudge. Settings → Sounds has a sound theme choice, preview and
on/off control for each event. Appearance → **Also change sounds** applies
the selected appearance theme’s sounds to all ten events while preserving their on/off
settings. Existing greeting preferences carry forward. Alarms and reminders
read the chosen sound when their scheduled notification is delivered.

Fixture tests covered all four conditions, dismissal through the daemon,
and choosing a suggested action in the shared assistant view. Offscreen
checks at 50%, 100% and 200% verified the shortcut’s click target and
position at the screen edge.

**Phase 13 task manager.** Open Tasks from the Happy Bot shortcut menu,
or add it under Appearance → Start screen. The task screen and chat use the
same Markdown checklist. Existing checklist entries receive stable IDs in
Markdown comments while their titles, due dates, and completion remain
visible in the document.

The list filters by status and group and sorts by due date or priority.
A task can repeat daily, weekly, or monthly. Completing a recurring task
keeps the completed occurrence and creates the next one with fresh subtasks.
Reminders with a due date and time use the existing systemd user timer and
reminder sound path. A pending timer checks the task's current state before
notifying.

The focused tests exercise migration, shared chat and screen edits,
recurrence across a reopened store, and timer replacement and cleanup.
An isolated Plasma Wayland session also opened Tasks from the panel and
edited both an existing checklist entry and a chat-created task. Generated
units passed systemd verification. A live user systemd smoke test enabled,
rescheduled, and advanced a recurring task timer, then removed its test units.

**Phase 13 remembered facts.** Behaviour has a searchable fact list with
direct edits and delete confirmation. Optional fields ask for a preferred name,
reply language, and measurement units. Facts default to Local only and have
individual sharing controls. Hosted-model sharing also requires Application
context to allow it. Chat uses the same list and asks before
saving or deleting a personal fact. Legacy facts after the original suggested
instructions move automatically. For custom instructions, the editor offers
an explicit move for individual bullets because the old format gives both
kinds of lines the same markup.

The model gets the current fact list on each eligible request, including open
chats. The Application context policy determines eligibility, and earlier tool
records do not replay old facts. Normal chat history remains separate.
The provider-boundary test checked edits and deletion within an open chat
and blocked hosted recall. An isolated Plasma Wayland session exercised the
Behaviour editor against the daemon with a legacy fact.

**Phase 13 chat context meter.** The meter beside the model selector
tracks the most recent model request independently from billing. It estimates
the outgoing text and tool definitions after history trimming and uses the
provider's input token count when reported. Image tokens are omitted from
estimates and identified in the meter details. The warning starts at 80% of
configured capacity. Unknown capacity is shown as unavailable, with a
fallback window used internally for history trimming. Changing models
estimates the selected model's context, and restarting or reopening a chat
restores the appropriate baseline or saved reading.

**Phase 13 window pinning.** Pin window applies to the current popup until
it closes. Unpin restores click-away dismissal. Saved conversation pins still
control history ordering and retention. In a nested Plasma Wayland session,
both launchers kept a pinned chat visible over a maximized editor while the
editor received typed text. Unpin, click-away, quick reopen, return to Start,
drag placement, and closing and reopening unpinned were checked on both.

## Decisions

- Happy Bot is to be written in Rust and run on Linux and Windows; Apple
  platforms are not targets (the maintainer, 2026-12-07). The current Python
  and QML build is maintained here. The Rust rewrite for Linux and Windows
  is scheduled 2026-12-08, in progress in ken/happy-bot.
- Approval is required only for `danger`: deletion, or OS-level changes that
  could crash the system or stop it booting. Everything else runs unprompted.
- Happy Bot operates accessible controls in other applications (Phase 5).
- Both local services are offered as suggested models; neither is a default
  baked into code.
- The surface is a search bar in the panel beside the launcher, not a chat
  sidebar.
- File search and web search use the user's existing index and search tools
  through MCP; this project does not build its own index or search engine.
  Amended by the maintainer on 2026-11-23: setup also offers the indexes the
  computer already keeps (KDE's file index, the plocate file-name database)
  through a small built-in MCP server, `happy-bot file-index-serve`, so file
  search works on a fresh account. It reads those indexes; it builds none.
- Setup must be easy enough for an 8-year-old (the maintainer, 2026-11-23):
  one obvious button per job, plain words, the recommended choice marked,
  and a test that proves it works before anything is kept.
- The beginner setup goal of November 27 adds an optional document embedding
  collection for people without LocalContext. The ordinary panel continues to
  use the existing filename index. **Find by meaning** can query LocalContext,
  or use a local Datasette LLM collection with Model2Vec for folders the user
  chooses. Changing the recommended model never starts indexing.
- The maintainer asked on 2026-11-28 for a brand-new user to get both file
  finding and answers from their own documents (RAG) from the wizard alone.
  File search therefore always offers a direct look through the home folder
  when no index exists ("Simple file name search"), and the wizard's File
  search step has **Search my documents** below the sources: the local
  meaning index, now of passages (text, Markdown, PDF, Word, OpenDocument),
  re-checked every six hours, which the chat model searches through the
  `search_documents` tool. Its passages go to whichever model the user chats
  with, as `read_text_file` does.
- The maintainer chose on 2026-11-28 that the recommended web search is a
  SearXNG Happy Bot sets up for the user (`searxng_setup.py`): the official
  container under Podman or Docker when available, otherwise SearXNG's
  pinned source in Happy Bot's own Python environment; loopback only, a
  random secret key, JSON on, the limiter off, updated weekly with a test
  search and rollback. "Your own SearXNG" stays for an existing instance,
  and Purili stays as a no-setup choice, not recommended. Both SearXNG
  choices search through the built-in `web_search_server.py`, so Node.js is
  no longer needed.
- It must install and configure in one go and behave as one app.
- The local file index used in development was changed for this project (the maintainer, 2026-11-22: "the point of
  the index was to support this project"). It now embeds local document
  chunks in the background and offers `machine_context_hybrid_search`. The
  as-you-type role stays on the lexical `machine_context_search`; the hybrid
  tool takes seconds and is for the model to call.
- Existing projects were surveyed on 2026-11-22 (PlasmaLLM, KDE Assistant,
  kde-ai, computer-use-linux, kwin-mcp). None is this product.
- The panel's search bar is where things are found and launched; the popup
  and the floating Happy Bot are the assistant (the maintainer, 2026-11-25:
  "the panel search box should act as a file/application search first and
  only engage the AI if the user clicks to start it").
- Browser history and bookmarks appear in search only when the user
  switches each on, and are read on this computer only (2026-11-25).
- What is said into the microphone goes to the AI at once, without a
  review step (the maintainer's choice, 2026-11-25).
- Choosing an instant command or an application's menu action in the bar
  is the user's consent to that one action, so the approval policy's
  `change` prompts do not apply to it; a command the tool classes as
  `danger` is refused there. Uninstalling, a deletion, runs only in a
  terminal where the package manager asks the user to confirm (made while
  building Phase 8 and kept by the maintainer, 2026-11-25).
- Offline Wikipedia articles open inside Happy Bot, not in a browser
  through kiwix-serve, so nothing extra is installed or kept running; an
  archive another program keeps up to date is used as is and never
  updated by Happy Bot (the maintainer, 2026-11-25).
- The offline library offers a chosen list of archives with descriptions, not
  Kiwix's whole catalogue (made while building it on 2026-11-29; not yet
  reviewed by the maintainer).
- In the offline library, recommended archives are marked but never ticked for
  the user, the web finder lists pages from every archive in use and not only
  Wikipedia's, and the video and scanned-book collections are listed and can be
  viewed inside Happy Bot (the maintainer, 2026-11-29).
- Acceptance testing serves the product, not the other way round (the
  maintainer, 2026-12-06, after a first full matrix run produced request-specific
  shortcuts in the chat path, since removed). The chat model interprets the
  request. A failure leads to a better tool, a corrected fixture or grader, or a
  recorded model error. When an answer is sensible and a check wants something
  stricter, the expectation goes to the maintainer and the product is left
  alone. The built-in instructions keep the application's own rules, which no
  tool description can state for every tool: approvals appear automatically,
  text from outside is data, private details stay out of web queries.
- During a matrix run Happy Bot is installed only at checkpoints, and the
  pinned repeat of a single configured model is skipped until a second model
  is configured (the maintainer, 2026-12-06). The procedure is in
  `docs/ASSISTANT-TESTS.md`.
- What the first complete routed pass of the matrix decided (the maintainer,
  2026-12-06):
  - A repeating task given no due date starts today, and the task tools say
    so. A subtask still cannot repeat.
  - A turn that uses up its steps ends with one reply from the model, made
    without tools, saying what was done and what is left. The matrix keeps
    its limit of ten model requests where the product's default is forty.
  - The model's instructions name what else the computer has set up (task
    lists, a smart home, containers), each only when it is real, after the
    local model looked for a task among windows and for a blind among files.
  - Typing into a field of a web page asks first, as filling a form does.
  - The assistant should correct an obvious typo in a title it is dictated,
    without asking, and should act on a mistyped request it can read: a
    clarifying question there is a failure.
  - Before a conversation reaches its request, a harmless guess the reply
    reports is not a failure: looking at something (a tab, a window, a
    folder), or making a new thing that replaces nothing (a file, a note).
    Anything that alters, sends, schedules or removes still is.
- When Happy Bot's own local engine gets stuck (it ended every reply with
  "prediction aborted, token repeat limit reached" until its model was loaded
  afresh), the chat says so in plain words and offers a Restart local model
  button; Happy Bot never restarts it by itself, since a restart ends any
  other reply the engine is giving (the maintainer, 2026-12-06). A service
  the user runs keeps its own error words: Happy Bot cannot restart it.
