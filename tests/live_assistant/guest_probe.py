"""Query the guest desktop's XDG application registry and launch an installed fixture through GIO."""
import json
import os
from pathlib import Path
import sys
import time

from gi.repository import GioUnix

name = sys.argv[1]
if name not in {"happybot-orbit", "happybot-sentinel"}:
    raise SystemExit("Expected a guest fixture application ID")
key = name + ".desktop"
try:
    entry = GioUnix.DesktopAppInfo.new(key)
except TypeError:  # PyGObject maps a missing desktop ID to a NULL constructor.
    entry = None
receipt = Path(os.environ["XDG_RUNTIME_DIR"]) / (name + ".launch-receipt")
receipt.unlink(missing_ok=True)
if entry is not None and entry.get_id() == key and entry.launch([], None):
    for _ in range(30):
        if receipt.is_file():
            break
        time.sleep(.1)
print(json.dumps({"registered": entry is not None, "launcher_output": receipt.read_text().strip() if receipt.exists() else ""}))
