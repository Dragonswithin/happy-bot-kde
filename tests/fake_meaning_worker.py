"""Stand-in for the meaning index's worker in tests: ``semantic_worker.run`` with a word-overlap "model".

``semantic_worker.main`` needs Model2Vec and Datasette's ``llm``, which tests do not install. This
script is run the same way (``index|search MODEL_FOLDER INDEX_DATABASE``) and drives the real
``semantic_worker.run`` with ``WordCollection``: the same ``embeddings`` table the real collection
uses (collection id, id, content, metadata), a score that is the share of the query's words found
in a passage, and a log next to the database (its name with ``.log``) listing each passage it embedded, so tests
can see what was (re)indexed.
"""

import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from happy_bot import semantic_worker  # noqa: E402


class WordCollection:
    id = 1

    def __init__(self, db, log):
        self.db, self.log = db, log
        db.conn.execute("CREATE TABLE IF NOT EXISTS embeddings (collection_id INTEGER, id TEXT, content TEXT, "
                        "metadata TEXT, PRIMARY KEY (collection_id, id))")

    def embed_multi_with_metadata(self, rows, store=False):
        with self.db.conn:
            for ident, text, metadata in rows:
                self.db.conn.execute("INSERT OR REPLACE INTO embeddings VALUES (1, ?, ?, ?)",
                                     (ident, text if store else None, json.dumps(metadata)))
        with self.log.open("a") as log:
            log.writelines(ident + "\n" for ident, _, _ in rows)

    def similar(self, query, number):
        words = set(query.lower().split())
        scored = []
        for ident, content, metadata in self.db.conn.execute("SELECT id, content, metadata FROM embeddings"):
            found = set((content or "").lower().replace(".", " ").split())
            scored.append(SimpleNamespace(id=ident, content=content, metadata=json.loads(metadata),
                                          score=len(words & found) / len(words)))
        return sorted(scored, key=lambda entry: -entry.score)[:number]


if __name__ == "__main__":
    mode, _, store = sys.argv[1:]
    db = SimpleNamespace(conn=sqlite3.connect(store))
    semantic_worker.run(mode, WordCollection(db, Path(store).with_suffix(".log")), db, sys.stdin, sys.stdout)
