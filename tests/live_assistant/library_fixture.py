"""Offline test reader serving two independently located entries from a tiny, real ZIM."""

from pathlib import Path
import re
from happy_bot import mcp_serve, zim_entries

ARCHIVE = Path("/tmp/field-guides/fieldguide_en_jetty_2030-01.zim")
SPEC = {"name": "zim_query", "description": "Look up an article or fact in the offline Jetty Field Guide.",
        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "zim_file_path": {"type": "string"}},
                        "required": ["query", "zim_file_path"]}}


def request(method, path, body=None, **options):
    if path == "/tools/catalog":
        return {"tools": [SPEC]}
    arguments = body.get("arguments", {})
    if body.get("name") != "zim_query":
        return {"ok": False, "error": "Unknown reader operation."}
    if arguments.get("zim_file_path") != str(ARCHIVE):
        return {"ok": False, "error": "Select the Jetty Field Guide archive by its full path."}
    words = set(re.findall(r"[a-z]+", str(arguments.get("query", "")).lower()))
    text = []
    for title in ("Sable Beacon", "Cinder Beacon"):
        if title.split()[0].lower() in words or "beacons" in words:
            entry = zim_entries.locate(ARCHIVE, title)
            if entry:
                with ARCHIVE.open("rb") as file:
                    file.seek(entry.offset)
                    text.append(file.read(entry.size).decode())
    return {"ok": True, "succeeded": True, "text": "\n".join(text) or "No matching field-guide entry."}


if __name__ == "__main__":
    raise SystemExit(mcp_serve.serve(request))
