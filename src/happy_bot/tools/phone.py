"""Phone tools through KDE Connect: find, ring, battery, notifications and replies, sending files, text and SMS.

KDE Connect is the desktop's own link to the user's paired phones and other
devices. Device state (type, battery) is read from its daemon over the
session DBus (``session_dbus``, service ``org.kde.kdeconnect.daemon``), and
so are the phone's notifications and replies to them; the other actions go
through ``kdeconnect-cli``, which ships with it.

A device is chosen by the ``device`` argument (part of its name). Without
one, the only reachable paired device whose type is ``phone`` is used; when
there is none or more than one, the tool fails and lists them.
``list_phone_devices`` lists every paired device, reachable or offline, with
its KDE Connect ID (``paired_devices``); the actions use reachable ones only.

Risk: reading (devices, battery, notifications) is ``read``; ringing,
pinging and sending a file or text to the user's own device are ``change``.
``send_sms`` and ``reply_to_phone_notification`` (answering a chat
notification through KDE Connect's ``sendReply``, with the id that
``phone_notifications`` lists) are ``danger``: they send a message to
another person, which cannot be taken back, so the user always sees and
approves it. This is a
deliberate addition to the narrow ``danger`` definition in docs/ROADMAP.md,
recorded there.
"""

from __future__ import annotations

import os
import re
import shutil
from typing import Any

from .. import session_dbus
from ..desktop_context import run_command
from .registry import RISK_CHANGE, RISK_DANGER, RISK_READ, Tool, ToolFailure, object_schema

SERVICE = "org.kde.kdeconnect.daemon"
DEVICE_PATH = "/modules/kdeconnect/devices/{}"
NOTIFICATIONS = "org.kde.kdeconnect.device.notifications"


def _cli(arguments: list[str], timeout: float = 30.0) -> str:
    if not shutil.which("kdeconnect-cli"):
        raise ToolFailure("KDE Connect is not installed (kdeconnect-cli is missing)")
    result = run_command(["kdeconnect-cli", *arguments], timeout=timeout)
    if not result["ok"]:
        raise ToolFailure((result["stderr"] or result["stdout"]).strip() or "kdeconnect-cli failed")
    return result["stdout"]


def _device_info(device_id: str) -> dict[str, Any]:
    info: dict[str, Any] = {"id": device_id}
    try:
        state = session_dbus.properties(SERVICE, DEVICE_PATH.format(device_id), "org.kde.kdeconnect.device")
        info.update(name=state.get("name", device_id), type=state.get("type", "?"),
                    paired=state.get("isPaired"), reachable=state.get("isReachable"))
    except (session_dbus.DBusUnavailable, session_dbus.DBusError):
        info.update(name=device_id, type="?")
    try:
        battery = session_dbus.properties(SERVICE, DEVICE_PATH.format(device_id) + "/battery",
                                          "org.kde.kdeconnect.device.battery")
        if battery.get("hasBattery"):
            info["battery"] = f"{battery.get('charge')}%" + (", charging" if battery.get("isCharging") else "")
    except (session_dbus.DBusUnavailable, session_dbus.DBusError):
        pass
    return info


def available_devices() -> list[dict[str, Any]]:
    """Paired, reachable devices with their name, type and battery when known."""
    devices = []
    for line in _cli(["--list-available", "--id-name-only"]).splitlines():
        device_id, _, name = line.strip().partition(" ")
        if re.fullmatch(r"[0-9a-fA-F_]{8,}", device_id or ""):
            info = _device_info(device_id)
            info["name"] = info.get("name") if info.get("name") != device_id else name
            devices.append(info)
    return devices


def paired_devices() -> list[dict[str, Any]]:
    """Every paired device, reachable or not, with ``reachable`` set; a device only seen on the network is left out."""
    reachable = {device["id"] for device in available_devices()}
    devices = []
    for line in _cli(["--list-devices", "--id-name-only"]).splitlines():
        device_id, _, name = line.strip().partition(" ")
        if not re.fullmatch(r"[0-9a-fA-F_]{8,}", device_id or ""):
            continue
        info = _device_info(device_id)
        if info.get("paired") is False:
            continue
        info["name"] = info.get("name") if info.get("name") != device_id else name
        info["reachable"] = device_id in reachable
        devices.append(info)
    return devices


def _describe(device: dict[str, Any]) -> str:
    battery = f", battery {device['battery']}" if device.get("battery") else ""
    return f"{device['name']} ({device['type']}{battery})"


def choose_device(arguments: dict[str, Any]) -> dict[str, Any]:
    devices = available_devices()
    if not devices:
        raise ToolFailure("no paired device is reachable. Check that KDE Connect is running on the phone and both "
                          "are on the same network.")
    wanted = str(arguments.get("device") or "").strip().lower()
    found = [device for device in devices if wanted in device["name"].lower()] if wanted \
        else [device for device in devices if device["type"] == "phone"]
    if len(found) != 1:
        listing = ", ".join(_describe(device) for device in devices)
        problem = (f"no reachable device matches '{wanted}'" if wanted else "no reachable phone") if not found \
            else f"{len(found)} devices match"
        raise ToolFailure(f"{problem}. Reachable: {listing}. Name one with 'device'.")
    return found[0]


def list_devices(arguments: dict[str, Any]) -> str:
    devices = paired_devices()
    if not devices:
        return "No device is paired with KDE Connect."
    lines = [f"{_describe(device)}: {'reachable' if device['reachable'] else 'offline'}, KDE Connect ID {device['id']}"
             for device in devices]
    if not any(device["reachable"] for device in devices):
        lines.append("No paired device is reachable.")
    return "\n".join(lines)


def ring_phone(arguments: dict[str, Any]) -> str:
    device = choose_device(arguments)
    _cli(["--device", device["id"], "--ring"])
    return f"Ringing {device['name']}."


def ping_device(arguments: dict[str, Any]) -> str:
    device = choose_device(arguments)
    message = str(arguments.get("message") or "").strip()
    _cli(["--device", device["id"], *(["--ping-msg", message] if message else ["--ping"])])
    return f"Sent a ping to {device['name']}."


def send_to_device(arguments: dict[str, Any]) -> str:
    device = choose_device(arguments)
    text, location = arguments.get("text"), arguments.get("file_or_url")
    if bool(text) == bool(location):
        raise ToolFailure("give exactly one of 'text' or 'file_or_url'")
    if location:
        location = str(location)
        if not re.match(r"^[a-z]+://", location):
            location = os.path.abspath(os.path.expanduser(location))
            if not os.path.exists(location):
                raise ToolFailure(f"{location} does not exist")
        _cli(["--device", device["id"], "--share", location], timeout=120)
        return f"Sent {location} to {device['name']}."
    _cli(["--device", device["id"], "--share-text", str(text)])
    return f"Sent the text to {device['name']}."


def _phone_notifications(device_id: str) -> list[dict[str, Any]]:
    """The phone's current notifications from KDE Connect, each with its ``id`` and ``reply_id`` ("" if none)."""
    path = DEVICE_PATH.format(device_id) + "/notifications"
    found = []
    for public_id in session_dbus.call(SERVICE, path, NOTIFICATIONS, "activeNotifications")[0]:
        try:
            item = session_dbus.properties(SERVICE, f"{path}/{public_id}", NOTIFICATIONS + ".notification")
        except session_dbus.DBusError:
            continue  # dismissed on the phone meanwhile
        found.append({"id": str(public_id), "app": str(item.get("appName") or ""), "title": str(item.get("title") or ""),
                      "text": str(item.get("text") or item.get("ticker") or ""), "reply_id": str(item.get("replyId") or "")})
    return found


def phone_notifications(arguments: dict[str, Any]) -> str:
    device = choose_device(arguments)
    try:
        found = _phone_notifications(device["id"])
    except (session_dbus.DBusUnavailable, session_dbus.DBusError):
        output = _cli(["--device", device["id"], "--list-notifications"]).strip()
        return output or f"{device['name']} shows no notifications."
    if not found:
        return f"{device['name']} shows no notifications."
    return "\n".join(f"[{item['id']}] {item['app']}: {item['title']}" + (f": {item['text']}" if item["text"] else "")
                     + (" (can reply)" if item["reply_id"] else "") for item in found)


def reply_to_phone_notification(arguments: dict[str, Any]) -> str:
    message = str(arguments.get("message") or "").strip()
    if not message:
        raise ToolFailure("'message' is required")
    device = choose_device(arguments)
    wanted = str(arguments.get("id") or "").strip()
    try:
        found = {item["id"]: item for item in _phone_notifications(device["id"])}
    except (session_dbus.DBusUnavailable, session_dbus.DBusError) as error:
        raise ToolFailure(f"could not read the phone's notifications: {error}") from error
    item = found.get(wanted)
    if item is None:
        raise ToolFailure(f"{device['name']} has no notification '{wanted}' now; use phone_notifications for the ids")
    if not item["reply_id"]:
        raise ToolFailure(f"{item['app']}'s notification cannot be answered from the computer")
    try:
        session_dbus.call(SERVICE, DEVICE_PATH.format(device["id"]) + "/notifications", NOTIFICATIONS, "sendReply",
                          "ss", (item["reply_id"], message))
    except (session_dbus.DBusUnavailable, session_dbus.DBusError) as error:
        raise ToolFailure(f"KDE Connect could not send the reply: {error}") from error
    return f"Replied to {item['app']} ({item['title']}) through {device['name']}."


def send_sms(arguments: dict[str, Any]) -> str:
    number = str(arguments.get("phone_number") or "").strip()
    message = str(arguments.get("message") or "").strip()
    if not re.fullmatch(r"\+?[0-9 ()-]{3,20}", number):
        raise ToolFailure("'phone_number' must be a phone number")
    if not message:
        raise ToolFailure("'message' is required")
    device = choose_device(arguments)
    _cli(["--device", device["id"], "--send-sms", message, "--destination", number])
    return f"Sent the SMS to {number} through {device['name']}."


def phone_tools() -> list[Tool]:
    device = {"type": "string", "description": "Part of the device's name; default is the one reachable phone"}
    return [
        Tool("list_phone_devices", "Phones and tablets paired with KDE Connect: each one's type, whether it is reachable "
             "or offline, its battery level when it reports one, and its KDE Connect ID. "
             "For Bluetooth accessories such as headphones or earbuds, use bluetooth_devices.",
             object_schema(), RISK_READ, list_devices, summarize=lambda a: "Check connected phones"),
        Tool("ring_phone", "Make the phone ring loudly so the user can find it.", object_schema({"device": device}),
             RISK_CHANGE, ring_phone, summarize=lambda a: "Ring the phone"),
        Tool("ping_device", "Pop up a notification on the phone, with a short message when one is given, to get "
             "attention or check the connection. The message is only displayed there. To deliver a piece of text, "
             "a web link or a file to the phone, use send_to_device.",
             object_schema({"device": device, "message": {"type": "string"}}), RISK_CHANGE, ping_device,
             summarize=lambda a: "Send a ping to the phone"),
        Tool("send_to_device", "Send a file, a web link or a piece of text to the user's phone through KDE "
             "Connect's sharing, so the phone receives the item itself. Use this when asked to send or share "
             "something to the phone; ping_device only pops up a notification.",
             object_schema({"device": device, "file_or_url": {"type": "string"}, "text": {"type": "string"}}),
             RISK_CHANGE, send_to_device,
             summarize=lambda a: f"Send {a.get('file_or_url') or 'text'} to the phone"),
        Tool("phone_notifications", "The notifications currently shown on the phone, each with its id and whether "
             "it can be answered.",
             object_schema({"device": device}), RISK_READ, phone_notifications,
             summarize=lambda a: "Read the phone's notifications"),
        Tool("reply_to_phone_notification", "Answer a phone notification that can be answered (a chat message), by its "
             "id from phone_notifications. The user approves the exact reply before it is sent.",
             object_schema({"id": {"type": "string"}, "message": {"type": "string"}, "device": device}, ["id", "message"]),
             RISK_DANGER, reply_to_phone_notification,
             classify=lambda a: (RISK_DANGER, f"sends this reply to another person: {str(a.get('message', ''))[:500]}"),
             summarize=lambda a: f"Reply on the phone: {str(a.get('message', ''))[:200]}"),
        Tool("send_sms", "Send a text message (SMS) from the user's phone to a phone number. The user approves "
             "every message before it is sent.",
             object_schema({"phone_number": {"type": "string"}, "message": {"type": "string"}, "device": device},
                           ["phone_number", "message"]),
             RISK_DANGER, send_sms, classify=lambda a: (RISK_DANGER, "sends a message to another person"),
             summarize=lambda a: f"Send an SMS to {a.get('phone_number', '?')}: {str(a.get('message', ''))[:200]}"),
    ]
