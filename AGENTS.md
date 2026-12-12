# Happy Bot Project Instructions

- Product goal: a search bar on the Plasma panel beside the launcher where
  the user types anything and the computer does it: find files through the
  user's existing index, answer from the web through their configured search
  tool, or act on the system through tools, using any model the user
  configures. It is one app with one install and setup, not a chat sidebar
  and not a set of services the user wires together. `docs/ROADMAP.md` is the
  authoritative goal, architecture and phase order; read it before planning
  or coding.
- No model, vendor or endpoint is assumed in code. Local services are offered
  as suggestions; the user chooses.
- Rust, on Linux and Windows (the maintainer, 2026-12-07): the whole project
  is to be written in Rust and run on Linux (any mainstream distribution) and
  Windows. macOS and other Apple platforms are not supported targets. The
  current Python and QML implementation is the one to be replaced. The rewrite
  is scheduled 2026-12-08, in progress in ken/happy-bot. See
  `docs/ROADMAP.md` ("Rust rewrite for Linux and Windows"). Maintain the
  current code here and develop the Rust implementation in ken/happy-bot.
- This repo is a standalone KDE Plasma assistant surface, not a machine-setup
  repo for any one computer.
- Keep the UI/backend bridge reusable. New code should avoid hard-coded
  backend paths when a user-configurable path or environment variable is
  reasonable.
- Every Happy Bot surface must follow the user's selected appearance, including
  the panel, floating app, wizard, settings, dialogs, and controls revealed
  after a click. Pass the active mascot accent and Native mode into
  shared components and anything created by a Loader. Reuse themed controls
  for fields, password actions, buttons, and selection controls. Native uses
  native KDE styling. Preserve keyboard focus, contrast, and checked and
  disabled states in each theme.
- For UI changes, exercise the actual entry point and open any affected
  nested forms. Add or extend a focused QML regression check when coverage
  is missing. Verify a non-default mascot and Native, including switching
  themes with the controls open and interacting with them afterward. Run the
  source check in `tests/test_theme_coverage.py`. The audited surfaces and
  their test entry points are listed in `docs/THEME-COVERAGE.md`.
- Prefer user-local install paths for the desktop assistant:
  `~/.local/bin`, `~/.config/systemd/user`, and KDE's per-user Plasma applet
  package store.
- The daemon is intentionally a logged-in desktop-session service. Do not make
  it a durable boot-level service unless the feature being added is no longer
  desktop-interactive.
- Do not store screenshots, logs, transcripts, or command output in the repo.
  Runtime state belongs under `$XDG_RUNTIME_DIR/happy-bot`. The one
  exception, chosen by the maintainer, is the user's conversation history: saved 0600
  under `$XDG_DATA_HOME/happy-bot/conversations` and deleted after
  `history_days` (default 30) without use. Pictures chosen by the
  maintainer for the README (`docs/images/`) are documentation, not
  runtime output, and may be committed; check them for private details
  first.
- Keep root/system actions behind an explicit external broker. This project can
  report broker availability, but it should not grow an unbounded root helper.
- Before closeout, run focused checks: Python syntax, shell syntax, service
  unit sanity where possible, and Plasma package install/windowed smoke when a
  KDE session is available.

- The maintainer always runs the newest build (2026-11-28). Once a change's
  checks pass, install it with `scripts/install.sh` without asking, verify
  the installed widget matches the source, then restart the panel with
  `systemctl --user restart plasma-plasmashell.service` and check it came
  back. Plasma keeps each QML file it has loaded, so without the restart the
  panel popup runs old (or mixed old and new) code. This covers installing
  and the panel restart only, not commits or pushes.
- During a live-model matrix run (`docs/ASSISTANT-TESTS.md`), install and
  restart the panel only at checkpoints: when the run pauses for the
  maintainer or finishes (the maintainer, 2026-12-06). The matrix tests a
  frozen copy of the source, not the installed build, and each install
  restarts the chat engine, so installing after every fix blinks the desktop
  and adds a cold start to the next check. Still run each change's checks,
  including the whole Python suite after a product change.

- Use `scripts/test_session.sh` for private D-Bus or nested Plasma tests.
  It isolates the runtime directory before the bus starts so test services
  cannot replace the desktop accessibility socket.
