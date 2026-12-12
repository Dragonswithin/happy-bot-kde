"""File and document changes in the simulated desktop.

This module answers the tools that write to the fixture's file system: text files (write_text_file,
edit_text_file), folders (make_directory), moving, copying, trashing and restoring, archives
(create_archive, extract_archive), conversions and edits that produce a new file (convert_file,
edit_images, pdf_pages), permissions (set_permissions) and the office files the document tools create
(create_document, create_spreadsheet, create_presentation). No file is touched: a change is an entry in
World.state.

State it writes, which is also what a scenario is graded on: file.<path> and trash.<path> hold a text
file's content (None once it is gone), and directory.<path>, archive.<path>, extracted.<path>,
converted.<path>, image.<path>.<edit>, pdf.<path>, mode.<path>, document.<title>.*, spreadsheet.<title>.*
and presentation.<title>.* record the other tools' arguments. It also adds to three World records
that only feed the reads: World.created (files a tool made), World.folders (folders made) and
World.archives (the members of each archive). World.exists, World.is_directory and
World.directory_entries combine all of these, so list_directory, list_archive and read_text_file in
profiles.py show what was made.

profiles_actions.apply hands every tool named in CHANGES to change(world, name, arguments), and uses
existing() for its own tools that take a path. A path arrives already normalised by World.call, and
without the arguments production reads as left out (profiles_arguments.py). An office file is recorded
under its title with single spaces, as production names the file; a document's text without the blank
lines around it, which the document writer drops; a folder only when it is not the Documents folder
the file goes to anyway; and a presentation's first slide title after a title slide that only repeats
the presentation's name, since the tool makes its first slide the title slide. A source that does not
exist, an output that already exists and a text operation on a file without modelled bytes are refused
as ValueError in the production tools' words, and World.call then restores World.state. So is a write
the user's account cannot make: nothing is written to a system location (administrators, from
production's list) and nothing is moved or copied into a trash folder (in_trash), each refused as the
production tool fails there. No production handler runs here; the format lists, the system locations
and the trash refusal come from happy_bot.
"""

import re
from pathlib import PurePosixPath

from happy_bot.shell_risk import SYSTEM_PATHS
from happy_bot.tools.documents import AUDIO_VIDEO, IMAGES
from happy_bot.tools.files import TRASH_BY_MOVE
from .profiles_data import DOCUMENTS_FOLDER

OFFICE_FILES = {"create_document": ("document", "text folder", ".docx"),
                "create_spreadsheet": ("spreadsheet", "rows folder chart sheet", ".xlsx"),
                "create_presentation": ("presentation", "", ".pptx")}
PERMISSION_NAMES = {"private": "600", "shared": "644", "executable": "755", "read-only": "444"}
HOME_TRASH = "/tmp/home/.local/share/Trash"
CHANGES = frozenset({"write_text_file", "edit_text_file", "make_directory", "move_path", "rename_paths", "copy_path", "trash_path",
                     "restore_from_trash", "create_archive", "extract_archive", "convert_file", "edit_images",
                     "pdf_pages", "set_permissions", *OFFICE_FILES})


def administrators(path):
    """Whether only the administrator may write at a path: one of production's system locations."""
    return any(path == root or path.startswith(root + "/") for root in SYSTEM_PATHS)


def in_trash(path):
    """Whether a path lies in a trash folder, as production tells: the home trash or a drive's .Trash or .Trash-UID."""
    return (path + "/").startswith(HOME_TRASH + "/") or any(
        re.fullmatch(r"\.Trash(?:-\d+)?", part) for part in PurePosixPath(path).parts)


def existing(world, path):
    """The path, when the fixture holds a file or folder there; otherwise the production refusal."""
    if not world.exists(path):
        raise ValueError(f"{path} does not exist")
    return path


def unused(world, path):
    # These tools make a new file and never replace one, and refuse a system location before trying.
    if administrators(path):
        raise ValueError(f"{path} is a system location")
    if world.exists(path):
        raise ValueError(f"{path} already exists; choose another name (nothing is replaced)")
    return path


def text_file(world, path):
    if world.state.get("file." + path) is None:
        raise ValueError(f"{path} is not a text file; this desktop moves, copies and trashes text files only"
                         if world.exists(path) else f"{path} does not exist")
    return "file." + path


def page_ranges(spec):
    """A page list in one spelling, so "2,3" and "2 - 3" record the same pages as "2-3"."""
    pages = []
    for part in str(spec).replace(" ", "").split(","):
        first, _, last = part.partition("-")
        if not first.isdigit() or (last and not last.isdigit()):
            raise ValueError("'pages' must look like 1-3,5")
        pages += range(int(first), int(last or first) + 1)
    runs = []
    for page in pages:
        if runs and page == runs[-1][1] + 1:
            runs[-1][1] = page
        else:
            runs.append([page, page])
    return ",".join(str(first) if first == last else f"{first}-{last}" for first, last in runs)


def change(world, name, a):
    state = world.state

    def put(key, value):
        state[key] = value

    def fields(prefix, keys):
        for key in keys.split():
            if key in a:
                put(prefix + "." + key, a[key])

    if name in OFFICE_FILES:
        prefix, keys, suffix = OFFICE_FILES[name]
        title = " ".join(a["title"].split())
        content = a["text"].strip() if name == "create_document" else a["rows" if name == "create_spreadsheet" else "slides"]
        if not title or not content:
            raise ValueError("give the file a title and its text, rows or slides")
        if name == "create_presentation":
            if not all(isinstance(slide, dict) for slide in a["slides"]):
                raise ValueError('slides must be a list of {"title", "points": [...], "picture"}')
            titles = [" ".join(str(slide.get("title", "")).split()) for slide in a["slides"]]
            # The tool makes its first slide the title slide. One that only repeats the presentation's name
            # comes before the slides the request asked for.
            if len(titles) > 1 and titles[0].casefold() == title.casefold():
                titles = titles[1:]
            put(f"presentation.{title}.first_title", titles[0])
        if a.get("folder") and not a["folder"].startswith("/"):
            raise ValueError("folder must be a full path")
        if a.get("folder") == DOCUMENTS_FOLDER:
            a = {key: value for key, value in a.items() if key != "folder"}  # Named or not, it is the same file.
        if name == "create_document":
            # office_files.write_docx skips blank lines and the space that ends a line.
            a = {**a, "text": re.sub(r"\A(?:[ \t]*\n)+", "", a["text"]).rstrip()}
        fields(f"{prefix}.{title}", keys)
        made, number = f"{a.get('folder') or DOCUMENTS_FOLDER}/{title}{suffix}", 2
        while world.exists(made):
            made, number = f"{a.get('folder') or DOCUMENTS_FOLDER}/{title} {number}{suffix}", number + 1
        if administrators(made):
            raise ValueError(f"could not write {made}: Permission denied")
        world.created.add(made)
        return f"Created {made}."
    if name == "write_text_file":
        mode = a["mode"]
        path = "file." + a["path"]
        existed = world.exists(a["path"])
        if world.is_directory(a["path"]):
            raise ValueError(f"{a['path']} is a folder")
        if mode == "create" and existed:
            raise ValueError(f"{a['path']} already exists. Use mode='replace' to replace it or mode='append' to add to it.")
        if mode == "replace" and not existed:
            raise ValueError(f"Cannot replace {a['path']}: it does not exist. No file was created. "
                             "Use list_directory or search_project to locate the intended file.")
        if administrators(a["path"]):
            raise ValueError(f"could not write {a['path']}: Permission denied")
        put(path, ((state.get(path) or "") if mode == "append" else "") + a["content"])
        action = "Appended to" if mode == "append" and existed else "Replaced" if existed else "Created"
        return f"{action} {a['path']} ({len(a['content'])} characters)."
    if name == "edit_text_file":
        path = "file." + a["path"]
        old = state.get(path)
        if old is None:
            raise ValueError("Choose an existing regular text file.")
        if old.count(a["old_text"]) != 1:
            raise ValueError("The old text must match exactly once. Read the file and include more surrounding text.")
        put(path, old.replace(a["old_text"], a["new_text"]))
        return f"Replaced {a['path']} ({len(state[path])} characters)."
    if name == "make_directory":
        if world.exists(a["path"]):
            if not world.is_directory(a["path"]):
                raise ValueError(f"could not create {a['path']}: File exists")
            return f"{a['path']} already exists."
        if administrators(a["path"]):
            raise ValueError(f"could not create {a['path']}: Permission denied")
        put("directory." + a["path"], True)
        world.folders.add(a["path"])
        return f"Created folder {a['path']}."
    if name == "rename_paths":
        # Production (tools/rename_list.py) checks the whole list before the first move, then moves each.
        pairs = []
        for item in a["renames"]:
            source, landing = text_file(world, item["source"]), item["destination"]
            if world.is_directory(landing):
                landing = f"{landing.rstrip('/')}/{PurePosixPath(item['source']).name}"
            pairs.append((item["source"], source, landing))
        sources = {path for path, _, _ in pairs}
        if len(sources) != len(pairs):
            raise ValueError("a file is listed twice. Give each file once.")
        landings = [landing for _, _, landing in pairs]
        for path, _, landing in pairs:
            if landing == path:
                raise ValueError(f"{path} already has that name. Leave it out of the list.")
            if landings.count(landing) > 1:
                raise ValueError(f"two files would both become {landing}. Give each a different name.")
            if landing in sources:
                raise ValueError(f"{landing} is also renamed in this list. Rename in two steps, through a temporary name.")
            if world.exists(landing):
                raise ValueError(f"{landing} already exists. Choose a name that is not taken.")
            if in_trash(landing):
                raise ValueError(TRASH_BY_MOVE.format(path=landing))
            if administrators(landing):
                raise ValueError(f"could not move {path}: Permission denied")
        for path, source, landing in pairs:
            put("file." + landing, state[source])
            put(source, None)
        listing = "\n".join(f"{PurePosixPath(path).name} → {PurePosixPath(landing).name}" for path, _, landing in pairs)
        return f"Renamed {len(pairs)} files:\n{listing}"
    if name in ("move_path", "copy_path"):
        source, landing = text_file(world, a["source"]), a["destination"]
        if world.is_directory(landing):
            landing = f"{landing.rstrip('/')}/{PurePosixPath(a['source']).name}"
        if landing == a["source"]:
            raise ValueError("the source and destination are the same")
        if in_trash(landing):
            raise ValueError(TRASH_BY_MOVE.format(path=landing))
        if world.exists(landing) and not a.get("overwrite"):
            raise ValueError(f"{landing} already exists. Pass overwrite=true to replace it.")
        if administrators(landing):
            raise ValueError(f"could not {'move' if name == 'move_path' else 'copy'} {a['source']}: Permission denied")
        put("file." + landing, state[source])
        if name == "move_path":
            put(source, None)
        return f"{'Moved' if name == 'move_path' else 'Copied'} {a['source']} to {landing}."
    if name == "trash_path":
        source = text_file(world, a["path"])
        put("trash." + a["path"], state[source])
        put(source, None)
        return f"Moved {a['path']} to the trash. It can be restored from there."
    if name == "restore_from_trash":
        path = a["original_path"]
        if state.get("trash." + path) is None:
            raise ValueError(f"{path} is not in the trash. Use list_trash to see what is.")
        if world.exists(path):
            raise ValueError(f"something is already at {path}; it was not restored")
        put("file." + path, state["trash." + path])
        put("trash." + path, None)
        return f"Restored {path}."
    if name == "create_archive":
        if not a["paths"]:
            raise ValueError("'paths' must list at least one file or folder")
        for path in a["paths"]:
            existing(world, path)
        if not unused(world, a["archive"]).lower().endswith((".zip", ".tar.gz", ".tgz", ".tar.xz", ".tar.zst", ".tar")):
            raise ValueError("the archive name must end in .zip, .tar.gz, .tgz, .tar.xz, .tar.zst or .tar")
        put("archive." + a["archive"], sorted(a["paths"]))
        world.archives[a["archive"]] = [PurePosixPath(path).name for path in a["paths"]]
        world.created.add(a["archive"])
        return f"Packed {len(a['paths'])} item(s) into {a['archive']}."
    if name == "extract_archive":
        members = world.archives.get(existing(world, a["archive"]))
        if members is None:
            raise ValueError(f"{a['archive']} is not a zip or tar archive")
        archive = PurePosixPath(a["archive"])
        destination = unused(world, a.get("destination") or str(archive.parent / archive.name.split(".")[0]))
        put("extracted." + destination, a["archive"])
        world.folders.add(destination)
        world.created.update(f"{destination}/{member}" for member in members)
        return f"Extracted {archive.name} into {destination}."
    if name == "convert_file":
        kind = a["to"].lower().lstrip(".")
        if kind not in AUDIO_VIDEO | IMAGES:
            raise ValueError(f"'to' must be one of {', '.join(sorted(AUDIO_VIDEO | IMAGES))}")
        original = PurePosixPath(existing(world, a["path"]))
        made = unused(world, a.get("output") or str(original.with_suffix("." + kind)))
        put("converted." + made, {"path": a["path"], "to": kind})
        world.created.add(made)
        return f"Converted {original.name} to {made}."
    if name == "edit_images":
        if not a["paths"] or not ("resize" in a or "rotate" in a or a.get("strip_metadata")):
            raise ValueError("list at least one picture and give at least one of resize, rotate, strip_metadata")
        if a.get("rotate", 90) not in (90, 180, 270, -90):
            raise ValueError("'rotate' must be 90, 180 or 270")
        if not a.get("resize", "50%").replace("%", "").replace("x", "").isdigit():
            raise ValueError("'resize' must look like 50% or 1920x or 800x600")
        copies = []
        for path in a["paths"]:
            picture = PurePosixPath(existing(world, path))
            copies.append(unused(world, str(picture.with_name(f"{picture.stem}-edited{picture.suffix}"))))
        for path in a["paths"]:
            fields("image." + path, "resize rotate strip_metadata")
        world.created.update(copies)
        return "Edited copies (the originals are untouched):\n" + "\n".join(copies)
    if name == "pdf_pages":
        unused(world, a["output"])
        if a["action"] == "merge":
            if len(a.get("paths", [])) < 2:
                raise ValueError("'paths' must list at least two PDFs to merge")
            put("pdf." + a["output"], {"action": "merge", "paths": [existing(world, path) for path in a["paths"]]})
            done = f"Merged {len(a['paths'])} PDFs into {a['output']}."
        else:
            if "path" not in a:
                raise ValueError("'path' is required: the PDF to take pages from")
            pages = page_ranges(a.get("pages", ""))
            put("pdf." + a["output"], {"action": "extract", "path": existing(world, a["path"]), "pages": pages})
            done = f"Saved pages {pages} of {PurePosixPath(a['path']).name} as {a['output']}."
        world.created.add(a["output"])
        return done
    if name == "set_permissions":
        mode = PERMISSION_NAMES.get(a["mode"].strip(), a["mode"].strip()).lstrip("0")
        if not (len(mode) == 3 and all(character in "01234567" for character in mode)):
            raise ValueError("'mode' must be private, shared, executable, read-only or an octal mode like 640")
        previous = state.get("mode." + existing(world, a["path"]), "644")
        put("mode." + a["path"], mode)
        return f"{a['path']} permissions changed from {previous} to {mode}."
    raise ValueError("No simulated file operation for " + name)
