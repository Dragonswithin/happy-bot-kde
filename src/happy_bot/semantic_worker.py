"""The meaning index's private worker: embeds document passages, and finds the passages nearest a question.

``semantic_search`` runs this file with the feature's own interpreter (``feature_runtime``: Model2Vec
and Datasette's ``llm``, installed on first use) in isolated mode, as
``semantic_worker.py index|search MODEL_FOLDER INDEX_DATABASE``. It never reads the user's files:
the daemon extracts and cuts the text (``document_text``) and sends it over stdin, so only the
daemon decides what is indexed. Everything is stored in one ``llm`` collection, ``documents``, in
the private SQLite database; files are created with umask 077.

Index protocol (one JSON object per line, lockstep):

1. The worker prints ``ready``, then ``{"known": {path: [size, stamp]}}``: every document already
   stored, and every file already found to have nothing readable (a photo without text, kept in the
   ``happy_bot_unreadable`` table), with how each was read added when known (``[size, stamp, mode]``,
   ``mode`` from the daemon: the OCR choice and text limit), so the daemon skips files that are unchanged
   and were read the way the user now wants without reading them again.
2. The daemon sends, for each document in the chosen folders, either ``{"keep": path}`` (unchanged:
   its passages stay) or ``{"path", "size", "stamp", "mode", "passages": [text, ...]}`` (embed passage
   ``n`` as id ``path#n`` with its text and ``{"path", "size", "stamp", "mode", "n"}``; no passages
   records the file
   as unreadable). The worker answers ``ok``.
An index made before ``mode`` existed has an ``happy_bot_unreadable`` table without that column; it is
added on opening (``_unreadable_table``), so the earlier records stay and are read again only if the
reading choices differ.

3. ``{"finish": true}``: passages and unreadable records not kept or written in this run (deleted
   files, documents that got shorter, rows of the older one-vector-per-file format) are deleted, and
   the worker exits.

Search: one ``{"query", "limit"}`` request on stdin; the answer is a JSON list of
``{"path", "text", "score", "size", "stamp"}``, best first, at most ``limit * 4`` passages scoring at
least ``MIN_SCORE`` (several may come from one document; the daemon checks and groups them).

``run`` holds the logic and takes the collection and database, so it is tested with stand-ins;
``main`` imports the real libraries.
"""

import json
import os
import sys

MIN_SCORE = 0.4


UNREADABLE = "happy_bot_unreadable"


def _unreadable_table(db):
    """Create the unreadable-files table, or add ``mode`` to one from before it was recorded."""
    db.conn.execute(f"CREATE TABLE IF NOT EXISTS {UNREADABLE} (path TEXT PRIMARY KEY, size INTEGER, stamp INTEGER, "
                    "mode TEXT)")
    columns = {row[1] for row in db.conn.execute(f"PRAGMA table_info({UNREADABLE})")}
    if "mode" not in columns:
        db.conn.execute(f"ALTER TABLE {UNREADABLE} ADD COLUMN mode TEXT")


def _known(db, collection_id):
    known = {path: [size, stamp, mode]
             for path, size, stamp, mode in db.conn.execute(f"SELECT path, size, stamp, mode FROM {UNREADABLE}")}
    for (metadata,) in db.conn.execute("SELECT metadata FROM embeddings WHERE collection_id=?", (collection_id,)):
        meta = json.loads(metadata or "{}")
        if meta.get("n") == 0 and "path" in meta:
            known[meta["path"]] = [meta["size"], meta["stamp"], *([meta["mode"]] if "mode" in meta else [])]
    return known


def _store(db, collection, item):
    with db.conn:
        db.conn.execute("INSERT OR IGNORE INTO seen_paths VALUES (?)", (item["path"],))
        db.conn.execute(f"DELETE FROM {UNREADABLE} WHERE path=?", (item["path"],))
        if not item["passages"]:
            db.conn.execute(f"INSERT INTO {UNREADABLE} VALUES (?, ?, ?, ?)",
                            (item["path"], item["size"], item["stamp"], item.get("mode", "")))
            return
    meta = {"path": item["path"], "size": item["size"], "stamp": item["stamp"], "mode": item.get("mode", "")}
    rows = [(f"{item['path']}#{n}", text, {**meta, "n": n}) for n, text in enumerate(item["passages"])]
    collection.embed_multi_with_metadata(rows, store=True)
    # The collection skips a passage whose text is unchanged, metadata included; keep the new stamp.
    with db.conn:
        for ident, _, metadata in rows:
            db.conn.execute("UPDATE embeddings SET metadata=? WHERE id=? AND collection_id=?",
                            (json.dumps(metadata), ident, collection.id))
            db.conn.execute("INSERT OR IGNORE INTO seen VALUES (?)", (ident,))


def _keep(db, collection_id, path):
    with db.conn:
        db.conn.execute("INSERT OR IGNORE INTO seen_paths VALUES (?)", (path,))
        db.conn.execute("INSERT OR IGNORE INTO seen SELECT id FROM embeddings WHERE collection_id=? "
                        "AND json_extract(metadata, '$.path')=?", (collection_id, path))


def run(mode, collection, db, stdin, stdout):
    if mode == "search":
        request = json.load(stdin)
        found = []
        for entry in collection.similar(request["query"], number=request["limit"] * 4):
            meta = entry.metadata or {}
            if entry.score >= MIN_SCORE and "path" in meta:
                found.append({"path": meta["path"], "text": entry.content or "", "score": entry.score,
                              "size": meta["size"], "stamp": meta["stamp"]})
        print(json.dumps(found), file=stdout)
        return
    print("ready", file=stdout, flush=True)
    _unreadable_table(db)
    print(json.dumps({"known": _known(db, collection.id)}), file=stdout, flush=True)
    db.conn.execute("CREATE TEMP TABLE seen (id TEXT PRIMARY KEY)")
    db.conn.execute("CREATE TEMP TABLE seen_paths (path TEXT PRIMARY KEY)")
    for line in stdin:
        item = json.loads(line)
        if item.get("finish"):
            with db.conn:
                db.conn.execute("DELETE FROM embeddings WHERE collection_id=? AND id NOT IN (SELECT id FROM seen)",
                                (collection.id,))
                db.conn.execute(f"DELETE FROM {UNREADABLE} WHERE path NOT IN (SELECT path FROM seen_paths)")
            break
        if "keep" in item:
            _keep(db, collection.id, item["keep"])
        else:
            _store(db, collection, item)
        print("ok", file=stdout, flush=True)


def main():
    from pathlib import Path

    import llm
    from model2vec import StaticModel
    from sqlite_utils import Database

    class Potion(llm.EmbeddingModel):
        def __init__(self, folder):
            self.model_id = folder.name
            self.encoder = StaticModel.from_pretrained(str(folder))

        def embed_batch(self, items):
            yield from self.encoder.encode(list(items)).tolist()

    mode, folder, store = sys.argv[1:]
    db = Database(store)
    db.conn.execute("PRAGMA busy_timeout=3000")
    collection = llm.Collection("documents", db=db, model=Potion(Path(folder)), create=mode == "index")
    run(mode, collection, db, sys.stdin, sys.stdout)


if __name__ == "__main__":
    os.umask(0o077)
    main()
