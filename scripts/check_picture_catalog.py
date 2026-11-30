#!/usr/bin/env python3
"""Check the reviewed picture model list (src/happy_bot/picture_models.json) against upstream, for the next review.

Run weekly by .github/workflows/picture-catalog.yml and by hand before publishing a new list revision.
It reads public metadata only and changes nothing. It reports, one line each:

- a list not reviewed for ``REVIEW_DAYS`` days;
- a newer stable-diffusion.cpp release than the pinned one (GitHub's latest release), with its Linux
  Vulkan and CPU builds' names, sizes and SHA-256, ready to copy into ``server`` after testing;
- a pinned build whose asset is gone or whose size or SHA-256 changed;
- a model file that is gone from Hugging Face or whose size or SHA-256 (``lfs.oid``) changed.

The list itself is validated with the app's own rules (happy_bot.picture_catalog.checked). Exit status 1
means there is something to review; 0 means the list matches upstream.
"""
import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from happy_bot import picture_catalog  # noqa: E402

CATALOG = ROOT / "src/happy_bot/picture_models.json"
RELEASES = "https://api.github.com/repos/leejet/stable-diffusion.cpp/releases"
REVIEW_DAYS = 45
LINUX = {"vulkan": re.compile(r"^sd-.*-bin-Linux-Ubuntu-[0-9.]+-x86_64-vulkan\.zip$"),
         "cpu": re.compile(r"^sd-.*-bin-Linux-Ubuntu-[0-9.]+-x86_64\.zip$")}


def fetch(url, limit=4_000_000):
    with urlopen(Request(url, headers={"Accept": "application/json", "User-Agent": "happy-bot-catalog-check"}),
                 timeout=30) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"Metadata exceeded its size limit at {url}")
    return json.loads(data)


def builds(release):
    found = {}
    for asset in release.get("assets", []):
        for kind, pattern in LINUX.items():
            if pattern.match(asset["name"]) and kind not in found:
                found[kind] = {"file": asset["name"], "bytes": asset["size"],
                               "sha256": str(asset.get("digest", "")).removeprefix("sha256:")}
    return found


def tree(repo, cache):
    if repo not in cache:
        items = fetch(f"https://huggingface.co/api/models/{quote(repo, safe='/')}/tree/main?recursive=true")
        cache[repo] = {item["path"]: item for item in items if item.get("type") == "file"}
    return cache[repo]


def main():
    document = picture_catalog.checked(json.loads(CATALOG.read_bytes()))
    issues = []
    reviewed = date.fromisoformat(document["reviewed_on"])
    if (datetime.now(timezone.utc).date() - reviewed).days > REVIEW_DAYS:
        issues.append(f"The picture model list was last reviewed on {reviewed}. Look for better open image models.")
    pinned = document["server"]
    latest = fetch(RELEASES + "/latest", 2_000_000)
    if latest["tag_name"] != pinned["release"]:
        issues.append(f"stable-diffusion.cpp {latest['tag_name']} ({latest['published_at'][:10]}) is newer than the "
                      f"pinned {pinned['release']}. Test it, then pin: {json.dumps(builds(latest))}")
    release = fetch(f"{RELEASES}/tags/{quote(pinned['release'])}", 2_000_000)
    published = builds(release)
    for kind, build in pinned["builds"].items():
        if published.get(kind) != build:
            issues.append(f"The pinned {kind} build changed or is gone: {published.get(kind)}")
    cache = {}
    for model in document["models"]:
        for item in model["files"]:
            found = tree(item["repo"], cache).get(item["path"])
            lfs = (found or {}).get("lfs") or {}
            if not found:
                issues.append(f"{model['id']}: {item['repo']}/{item['path']} is gone.")
            elif lfs.get("oid") != item["sha256"] or lfs.get("size", found.get("size")) != item["bytes"]:
                issues.append(f"{model['id']}: {item['repo']}/{item['path']} changed (now {lfs.get('size')} bytes, "
                              f"{lfs.get('oid')}). Test it before publishing.")
    for issue in issues:
        print(issue)
    if issues:
        print("Review the models and sizes, update reviewed_on, and increment revision when publishing.")
    else:
        print(f"Checked the pinned generator and {sum(len(m['files']) for m in document['models'])} model files.")
    return bool(issues)


if __name__ == "__main__":
    sys.exit(main())
