"""Record the origin of attachment excerpts in the saved tool receipt."""
from __future__ import annotations

import hashlib
import json


def account_key(account):
    keys = ("imap_host", "imap_port", "imap_security", "user", "address")
    return json.dumps([account.get(key) for key in keys], ensure_ascii=False)


def _digest(account, excerpt):
    return hashlib.sha256((account + "\0" + excerpt).encode()).hexdigest()


def receipt_spans(result, evidence, envelope=""):
    """Bind the genuine MIME envelope and excerpts to the redacted, size-limited receipt."""
    if not evidence:
        return ()
    account, excerpts = evidence
    headers = [(0, len(envelope), _digest(account, envelope))] if envelope and result.startswith(envelope) else []
    spans = []
    for excerpt in excerpts:
        start = result.find(excerpt)
        if start < 0 or result.find(excerpt, start + 1) >= 0:
            return tuple(headers)
        spans.append((start, len(excerpt), _digest(account, excerpt)))
    return tuple(headers + spans)
