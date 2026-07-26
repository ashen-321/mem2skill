"""Recall impression spool.

Recall runs on every prompt, inside the hook's 3-second timeout, over a strictly
read-only connection (`cli._open_db_readonly`). Writing the impression log to
SQLite there would contend with a concurrent `m2s extract` and would need schema
DDL on the prompt path, so impressions are appended to a JSONL spool instead and
folded into `recall_impressions` later by `m2s learn`.

Two properties this module is responsible for:

* **Nothing sensitive is spooled.** The raw prompt never leaves the process. Only
  a hash of its search terms and their count are recorded, which is enough to
  group impressions from one prompt without storing what was asked.
* **Concurrent sessions cannot corrupt it.** Each record is a single write of
  under PIPE_BUF bytes to a file opened O_APPEND, so parallel Claude sessions
  interleave whole lines rather than fragments.
"""

import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

SPOOL_NAME = "impressions.jsonl"
PROCESSING_SUFFIX = ".processing"

# Single atomic append must stay under PIPE_BUF so concurrent writers cannot
# interleave partial lines. 4096 is the POSIX floor.
_MAX_LINE_BYTES = 4096


def spool_path(db_path: Path | str) -> Path:
    """Spool location: alongside the database, so it follows M2S_HOME."""
    return Path(db_path).parent / SPOOL_NAME


def query_fingerprint(terms: list[str]) -> tuple[str, int]:
    """Order-independent hash of the search terms, plus how many there were.

    Args:
        terms: Tokenized search terms, as passed to FTS5

    Returns:
        (sha256 hex digest of the sorted terms, term count)
    """
    digest = hashlib.sha256(" ".join(sorted(terms)).encode()).hexdigest()
    return digest, len(terms)


def utc_now() -> str:
    """Timestamp for `recalled_at`, UTC with an explicit offset.

    Transcript timestamps are UTC (`...Z`) while other writers in this package
    store naive local strings. Impressions are compared against transcript
    timestamps during attribution, so they are written offset-aware and the
    learner's parser normalizes both sides.
    """
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def append_impressions(spool: Path, records: list[dict], *, max_bytes: int) -> int:
    """Append impression records to the spool. Best effort; never raises.

    Args:
        spool: Spool file path
        records: Impression dicts, one per recalled skill
        max_bytes: Refuse to grow the spool past this size

    Returns:
        Number of records actually written
    """
    if not records:
        return 0

    lines = []
    for record in records:
        line = json.dumps(record, separators=(",", ":"), default=str) + "\n"
        encoded = line.encode()
        if len(encoded) <= _MAX_LINE_BYTES:
            lines.append(encoded)
    if not lines:
        return 0

    try:
        spool.parent.mkdir(parents=True, exist_ok=True)
        if spool.exists() and spool.stat().st_size >= max_bytes:
            logger.debug("impression spool at capacity (%s bytes); dropping records", max_bytes)
            return 0
        fd = os.open(spool, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            for encoded in lines:
                os.write(fd, encoded)
        finally:
            os.close(fd)
    except OSError:
        logger.debug("could not append to impression spool", exc_info=True)
        return 0
    return len(lines)


def drain(spool: Path) -> list[dict]:
    """Take everything currently in the spool, leaving it empty.

    The spool is renamed before being read so that recalls landing during the
    drain are not lost. A `.processing` file left behind by an interrupted drain
    is picked up on the next call.

    Args:
        spool: Spool file path

    Returns:
        Parsed impression records, in the order they were written
    """
    staged = spool.with_name(spool.name + PROCESSING_SUFFIX)
    if spool.exists():
        if staged.exists():
            # Interrupted drain: fold the leftovers in ahead of the new batch.
            with staged.open("a", encoding="utf-8") as handle:
                handle.write(spool.read_text(encoding="utf-8"))
            spool.unlink()
        else:
            spool.rename(staged)
    if not staged.exists():
        return []

    records = []
    for line in staged.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            logger.debug("skipping malformed spool line")
            continue
        if isinstance(record, dict):
            records.append(record)

    staged.unlink()
    return records
