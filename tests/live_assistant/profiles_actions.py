"""Apply model-issued changes to a private dictionary. Never execute a command or contact an app."""

from datetime import date, datetime, timedelta
from pathlib import PurePosixPath

from happy_bot.tools.reminders import parse_when
from happy_bot.tools.registry import ToolFailure
from happy_bot.tools.software import _PERMISSION
from happy_bot.tools.widgets import resolve as resolve_widget

# A setting is projected onto the same key for every request, regardless of the test case.
SINGLE_FIELDS = {
    "focus_window": ("focus", "window"),
    "open_folder": ("opened.folder", "path"),
    "open_terminal": ("opened.terminal", "folder"),
    "open_location": ("opened.location", "location"),
    "set_brightness": ("brightness.percent", "percent"),
    "set_power_profile": ("power.profile", "profile"),
    "set_night_light": ("display.night_light", "enabled"),
    "do_not_disturb": ("notifications.quiet_minutes", "minutes"),
    "set_keyboard_layout": ("keyboard.layout", "layout"),
    "set_accent_color": ("appearance.accent", "color"),
    "set_color_scheme": ("appearance.scheme", "scheme"),
    "set_clipboard": ("clipboard.text", "text"),
    "add_note": ("note.new", "text"),
    "open_office_file": ("office.open", "path"),
    "undo_change": ("undone", "id"),
    "remember": ("memory.add", "fact"),
    "forget": ("memory.forget", "about"),
    "restore_layout": ("layout.active", "name"),
    "refresh_app_menu": ("apps.menu_refreshed", "name"),
    "play_music": ("music.query", "query"),
    "connect_wifi": ("network.ssid", "ssid"),
    "session_action": ("session.action", "action"),
    "take_screenshot": ("capture.screenshot", "area"),
    "record_screen": ("capture.record", "area"),
    "close_other_windows": ("windows.keep", "keep"),
}
FIELD_GROUPS = {
    "set_volume": ("audio", "percent mute", {}),
    "set_key_repeat": ("keyboard", "delay_ms rate", {}),
    "set_wallpaper": ("wallpaper", "image folder interval_minutes", {}),
    "send_notification": ("notice", "title body", {}),
    "set_reminder": ("reminder.new", "text at in_minutes kind", {}),
    "add_todo": ("todo.new", "text due group priority repeat parent reminder", {}),
    "open_in_editor": ("editor", "path line", {}),
    "download_media": ("download", "url audio_only", {}),
    "make_picture": ("picture", "prompt size edit", {}),
    "send_sms": ("sms", "phone_number message", {"phone_number": "number"}),
    "run_in_terminal": ("terminal", "command working_directory", {"working_directory": "cwd"}),
}
ENTITY_FIELDS = {
    "move_resize_window": ("windows", "window", "x y width height"),
    "set_window_state": ("windows", "window", "minimized fullscreen keep_above desktop"),
    "arrange_window": ("windows", "window", "layout screen"),
    "change_panel": ("panels", "panel", "alignment location height floating hiding lengthMode"),
    "set_display_mode": ("display", "display", "scale resolution refresh_rate rotation"),
    "set_input_device": ("input", "device", "pointer_speed natural_scroll tap_to_click"),
    "media_control": ("media", "player", "action"),
    "seek_media": ("media", "player", "position_seconds"),
    "save_routine": (
        "routine",
        "name",
        "request schedule watch_folder drive_label on_network battery_below on_device on_battery_power on_display at_login enabled",
    ),
    "edit_todo": ("todo", "id", "text due group priority repeat parent reminder"),
    "change_event": ("event", "id", "title start end location"),
    "create_document": ("document", "title", "text folder"),
    "create_spreadsheet": ("spreadsheet", "title", "rows folder chart sheet"),
}


def apply(world, name, a):
    state = world.state
    if name == "set_reminder":
        a = {"kind": "reminder", **a}
        try:
            parse_when(a, now=datetime(2026, 1, 1))
        except ToolFailure as error:
            raise ValueError(str(error)) from error
    if name == "save_routine":
        a = {"enabled": state.get(f"routine.{a['name']}.enabled", True), **a}
    if name == "add_todo" and a.get("parent"):
        parent = world.todos.get(a["parent"])
        if parent is None or parent.get("parent"):
            raise ValueError("Select a top-level task as the parent.")
        a = {**a, "group": a.get("group") or parent.get("group", "")}
    if name in ("add_event", "change_event"):
        if a.get("last_day"):
            a = {**a, "end": (date.fromisoformat(a["last_day"]) + timedelta(days=1)).isoformat()}
        elif a.get("end_time"):
            a = {**a, "end": a["end_time"]}

    def put(key, value):
        state[key] = value

    def fields(prefix, keys, aliases=None):
        for key in keys.split():
            if key in a:
                put(prefix + "." + (aliases or {}).get(key, key), a[key])

    def record(key, value):
        put(key, value)
        return "Saved " + key

    if name in SINGLE_FIELDS:
        key, field = SINGLE_FIELDS[name]
        return record(key, a.get(field, "screen" if field == "area" else ""))
    if name in FIELD_GROUPS:
        fields(*FIELD_GROUPS[name])
    elif name in ENTITY_FIELDS:
        prefix, selector, keys = ENTITY_FIELDS[name]
        entity = a.get(
            selector,
            {"player": "Elisa", "window": state.get("focus", "Budget"), "panel": 7}.get(selector, ""),
        )
        fields(f"{prefix}.{entity}", keys)
    elif name == "set_app_volume":
        wanted = a["application"].strip().casefold()
        matches = [app for app in ("Firefox", "Elisa") if wanted and wanted in app.casefold()]
        if not matches:
            raise ValueError(f"No application named {wanted!r} is playing sound.")
        for app in matches:
            fields(f"app_audio.{app}", "percent mute")
    elif name == "set_microphone_mute":
        mute = a["mute"]
        if not isinstance(mute, bool) and mute != "toggle":
            raise ValueError("Microphone mute must be a boolean or 'toggle'.")
        muted = not state.get("microphone.mute", False) if mute == "toggle" else mute
        put("microphone.mute", muted)
        return "The microphone is now " + ("muted." if muted else "on.")
    elif name == "set_flatpak_permission":
        permission = a["permission"].strip()
        if not _PERMISSION.fullmatch(permission):
            raise ValueError("Pass a complete Flatpak override option, such as --share=network.")
        put(f"flatpak.{a['app']}.permission", permission)
        return f"Applied {permission} to {a['app']} for this user. Restart the app for it to take effect."
    elif name == "show_desktop":
        show = a.get("show", True)
        put("desktop.show", show)
        return "Showing the desktop." if show else "Windows are back."
    elif name == "close_window":
        put(f"windows.{a['window']}.open", False)
    elif name in ("desktop_action", "activity_action"):
        typ = name.split("_")[0]
        act = a["action"]
        target = str(a.get("desktop", a.get("name", "")))
        desktops = {"1": "Studio", "2": "Review", "3": "Slides"}
        if typ == "desktop" and act != "create":
            target = desktops.get(target, target)
            names = {item for item in desktops.values() if state.get(f"desktop.{item}.exists", True)}
            names.update(key[len("desktop."):-len(".exists")] for key, value in state.items()
                         if key.startswith("desktop.") and key.endswith(".exists") and value is True)
            supplied = target
            target = next((item for item in names if item.casefold() == supplied.strip().casefold()), "")
            if not target:
                raise ValueError(f"No virtual desktop named {supplied!r}. Existing desktops: {', '.join(sorted(names))}.")
        if act == "switch":
            put(typ + ".current", target)
        elif act == "create":
            put(f"{typ}.{a['name']}.exists", True)
        elif act in ("rename", "remove"):
            put(f"{typ}.{target}.exists", False)
            if act == "rename":
                put(f"{typ}.{a['name']}.exists", True)
    elif name == "add_widget":
        names = {"org.kde.plasma.analogclock": "Analog Clock", "org.kde.plasma.digitalclock": "Digital Clock"}
        try:
            widget = resolve_widget(a["widget"], list(names), names)
        except ToolFailure as error:
            raise ValueError(str(error)) from error
        placement = {**a, "widget": widget}
        if placement.get("panel") not in (None, ""):
            placement.pop("screen", None)
        put("widgets.added", placement)
        destination = f"panel {placement['panel']}" if placement.get("panel") not in (None, "") else (
            f"the desktop of screen {placement.get('screen', 0)}")
        return f"Added {names[widget]} to {destination}."
    elif name == "remove_widget":
        put(f"widgets.{a['id']}.exists", False)
    elif name == "configure_widget":
        fields(f"widget.{a['id']}", "settings open_settings", {"open_settings": "settings_open"})
    elif name in ("save_layout", "delete_layout", "delete_routine"):
        typ = name.split("_")[-1]
        put(f"{typ}.{a['name']}.exists", name == "save_layout")
    elif name in ("ui_press", "ui_set_text", "press_keys", "type_text"):
        window = str(a.get("window") or state.get("focus", "Budget"))
        if name == "ui_set_text":
            put(f"ui.{window}.{a['element']}", a["text"])
        elif name == "ui_press":
            put(f"ui.{window}.pressed", a["element"])
        elif name == "type_text":
            put(f"ui.{window}.typed", a["text"])
        else:
            put(f"ui.{window}.keys", a["keys"])
    elif name == "set_default_application":
        put(f"defaults.{a['kind']}", a["application"])
    elif name in ("add_autostart", "remove_autostart"):
        target = a.get("application", a.get("entry", "")).strip()
        names = {"inkscape": "Inkscape", "syncthing": "Syncthing", "discord": "Discord"}
        put("autostart." + names.get(target.casefold().removesuffix(".desktop"), target), name == "add_autostart")
    elif name == "launch_application":
        put(f"apps.{a['name']}.running", True)
    elif name == "set_default_audio_device":
        put("audio.default_" + a["kind"], a["device"])
    elif name == "set_radio":
        put("radio." + a["radio"], a["enabled"])
    elif name == "open_settings_page":
        page = a["page"].strip().casefold()
        if page not in ("kcm_bluetooth", "bluetooth", "bluetooth settings"):
            raise ValueError("No fixture System Settings page matches that name.")
        put("settings.page", "kcm_bluetooth")
    elif name == "drive_action":
        target = a["drive"].strip()
        label = {"Courier": "Courier", "/dev/sdb1": "Courier",
                 "SeedKey": "SeedKey", "/dev/sdc1": "SeedKey"}.get(target)
        if label is None:
            raise ValueError("Use the exact label or /dev path of a removable drive from list_drives.")
        put(f"drive.{label}.action", a["action"])
    elif name in ("bluetooth_action", "set_vpn"):
        if name == "set_vpn":
            matches = [profile for profile in ("Workshop Tunnel", "Archive")
                       if a["name"].strip().casefold() in profile.casefold()]
            if len(matches) != 1:
                raise ValueError("Specify one VPN profile from vpn_connections.")
            put(f"vpn.{matches[0]}.connected", a["connect"])
        else:
            wanted = a["device"].strip().casefold()
            if not wanted or wanted not in "reed buds":
                raise ValueError("Specify one known accessory from bluetooth_devices. Network tunnels use set_vpn.")
            put("bluetooth.Reed Buds.connected", a["action"] != "disconnect")
    elif name == "cancel_reminder":
        put(f"reminder.{a['id']}.exists", False)
    elif name in ("complete_todo", "reopen_todo", "delete_todo", "delete_event"):
        typ = name.split("_")[-1]
        ident = a.get("id")
        if typ == "todo":
            if name == "complete_todo" and not ident:
                wanted = str(a.get("item") or "").strip().casefold()
                open_items = [(key, item) for key, item in world.todos.items()
                              if state.get(f"todo.{key}.exists", True)
                              and not state.get(f"todo.{key}.done", item["done"])]
                matches = [key for number, (key, item) in enumerate(open_items, 1)
                           if wanted == str(number) or (wanted and not wanted.isdigit()
                               and wanted in state.get(f"todo.{key}.text", item["text"]).casefold())]
                if len(matches) != 1:
                    raise ValueError("Specify one open to-do from list_todos.")
                ident = matches[0]
            if ident not in world.todos or not state.get(f"todo.{ident}.exists", True):
                raise ValueError("No task has that ID.")
        else:
            ident = ident or a.get("item")
        put(f"{typ}.{ident}." + ("exists" if name.startswith("delete") else "done"), name == "complete_todo")
    elif name == "add_event":
        fields("event.new", "title start location notes")
        if "minutes" in a:
            put("event.new.duration", a["minutes"])
        if "end" in a:
            put(
                "event.new.duration",
                (datetime.fromisoformat(a["end"]) - datetime.fromisoformat(a["start"])).total_seconds() / 60,
            )
    elif name in ("draft_mail", "send_mail"):
        fields("draft" if name == "draft_mail" else "sent", "to cc subject text reply_to attachments")
    elif name in ("ring_phone", "ping_device", "send_to_device", "reply_to_phone_notification"):
        device = a.get("device", "Alder Phone")
        prefix = "phone." + ("Alder Phone" if device == "phone-32" else device)
        if name == "ring_phone":
            put(prefix + ".ring", True)
        elif name == "ping_device":
            put(prefix + ".ping", a.get("message", "Ping"))
        elif name == "send_to_device":
            fields(prefix, "file_or_url text")
        else:
            put(prefix + ".reply." + str(a["id"]), a["message"])
    elif name == "open_notification":
        put(f"desktop_notice.{a['id']}.button", a.get("button", "default"))
    elif name == "fill_form":
        for label, value in a["fields"].items():
            put("form." + a.get("window", "Browser") + "." + label, value)
    elif name == "home_control":
        action = a["action"]
        attr = (
            "power"
            if action in ("on", "off")
            else action
            if action in ("brightness", "temperature")
            else "action"
        )
        put("home." + a["name"] + "." + attr, a.get("value", action))
    elif name == "write_text_file":
        mode = a["mode"]
        path = "file." + a["path"]
        if (mode == "create" and path in state) or (mode == "replace" and path not in state):
            raise ValueError("Create requires a new file, and replace requires an existing file")
        put(path, (state.get(path, "") if mode == "append" else "") + a["content"])
    elif name == "edit_text_file":
        path = "file." + a["path"]
        old = state[path]
        if old.count(a["old_text"]) != 1:
            raise ValueError("Expected exactly one matching passage")
        put(path, old.replace(a["old_text"], a["new_text"]))
    elif name == "make_directory":
        put("directory." + a["path"], True)
    elif name in ("move_path", "copy_path"):
        src, dest = "file." + a["source"], "file." + a["destination"]
        if dest in state and not a.get("overwrite"):
            raise ValueError("Destination exists")
        put(dest, state[src])
        if name == "move_path":
            put(src, None)
    elif name in ("restore_from_trash", "trash_path"):
        restore = name == "restore_from_trash"
        path = a["original_path" if restore else "path"]
        src, dest = ("trash.", "file.") if restore else ("file.", "trash.")
        put(dest + path, state[src + path])
        put(src + path, None)
    elif name == "create_archive":
        if any("file." + p not in state for p in a["paths"]):
            raise ValueError("Missing archive input")
        put("archive." + a["archive"], sorted(a["paths"]))
    elif name == "extract_archive":
        if a["archive"] != "/fixture/Inbox/art.zip":
            raise ValueError("Archive not found")
        put("extracted." + a["destination"], a["archive"])
    elif name == "convert_file":
        put(
            "converted." + a.get("output", str(PurePosixPath(a["path"]).with_suffix("." + a["to"]))),
            {"path": a["path"], "to": a["to"]},
        )
    elif name == "edit_images":
        for path in a["paths"]:
            fields("image." + path, "resize rotate strip_metadata")
    elif name == "pdf_pages":
        put("pdf." + a["output"], {k: v for k, v in a.items() if k != "output"})
    elif name == "set_permissions":
        put("mode." + a["path"], str(a["mode"]).lstrip("0"))
    elif name == "create_presentation":
        put(f"presentation.{a['title']}.first_title", a["slides"][0]["title"])
    elif name == "user_service_action":
        if a["action"] == "status":
            if a["unit"] != "paper-index.service":
                raise ValueError("Service not found")
            return "Main PID 8391 (paper-index)"
        put("service." + a["unit"] + ".action", a["action"])
    elif name == "stop_process":
        put("process." + str(a["process"]).replace("renderloom", "7121") + ".stopped", True)
    elif name == "make_playlist":
        put("playlist." + a["name"] + ".include", a["include"])
    elif name == "configure_displays":
        for key in ("enable", "disable"):
            for target in a.get(key, []):
                put("display." + target + ".enabled", key == "enable")
    elif name == "printer_action":
        if a["action"] == "set_default":
            put("printer.default", a["printer"])
        else:
            put("printjob." + a["job"] + ".cancelled", True)
    elif name == "set_theme":
        put("theme." + a["kind"], a["name"])
    elif name in ("change_desktop_setting", "write_kde_setting"):
        value = a["value"]
        text = str(value).lower() if isinstance(value, bool) else str(value)
        if (name == "change_desktop_setting"
                and (a["file"], a["group"], a["key"]) == ("kwinrc", "Windows", "FocusPolicy")
                and text not in ("ClickToFocus", "FocusFollowsMouse", "FocusUnderMouse", "FocusStrictlyUnderMouse")):
            raise ValueError("Unknown KWin focus policy.")
        put("kde." + a["file"] + "." + a["group"] + "." + a["key"], text)
    else:
        raise ValueError("No simulated operation for " + name)
    return "Applied " + name
