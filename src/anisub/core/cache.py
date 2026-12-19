"""Checkpoint cache: translated batches and manual edits survive crashes and restarts.

Every finished batch is committed to SQLite straight away, keyed by
``(file_hash, track_index, target_lang, model, glossary_hash, batch_index)``. Re-running an
episode replays cached batches for free and only calls the LLM for what is still missing.

``file_hash`` is a fingerprint of the *subtitle track content* (timings + text), so it stays
valid when the video is renamed, moved, or remuxed with a new track.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import paths

_SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    file_hash     TEXT NOT NULL,
    track_index   INTEGER NOT NULL,
    target_lang   TEXT NOT NULL,
    model         TEXT NOT NULL,
    glossary_hash TEXT NOT NULL,
    batch_index   INTEGER NOT NULL,
    batch_hash    TEXT NOT NULL,
    payload       TEXT NOT NULL,
    created       REAL NOT NULL,
    PRIMARY KEY (file_hash, track_index, target_lang, model, glossary_hash, batch_index)
);
CREATE TABLE IF NOT EXISTS edits (
    file_hash   TEXT NOT NULL,
    track_index INTEGER NOT NULL,
    target_lang TEXT NOT NULL,
    line_id     INTEGER NOT NULL,
    text        TEXT NOT NULL,
    PRIMARY KEY (file_hash, track_index, target_lang, line_id)
);
"""


@dataclass(frozen=True)
class CacheKey:
    file_hash: str
    track_index: int
    target_lang: str
    model: str
    glossary_hash: str

    def as_tuple(self) -> tuple:
        return (self.file_hash, self.track_index, self.target_lang, self.model, self.glossary_hash)

    def edit_tuple(self) -> tuple:
        return (self.file_hash, self.track_index, self.target_lang)


def batch_hash(sources: list[str], salt: str = "") -> str:
    digest = hashlib.sha1(salt.encode("utf-8"))
    for text in sources:
        digest.update(b"\x00")
        digest.update(text.encode("utf-8"))
    return digest.hexdigest()


class TranslationCache:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else paths.cache_dir() / "translations.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        with self._lock, self._db:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(_SCHEMA)

    # ------------------------------------------------------------------ batches

    def get_batch(self, key: CacheKey, index: int, expected_hash: str) -> list[str] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT batch_hash, payload FROM batches WHERE file_hash=? AND track_index=? "
                "AND target_lang=? AND model=? AND glossary_hash=? AND batch_index=?",
                (*key.as_tuple(), index),
            ).fetchone()
        if not row or row[0] != expected_hash:
            return None   # nothing stored, or the batch boundaries / source text changed
        try:
            data = json.loads(row[1])
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, list) else None

    def put_batch(self, key: CacheKey, index: int, hash_: str, translations: list[str]) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO batches VALUES (?,?,?,?,?,?,?,?,?)",
                (*key.as_tuple(), index, hash_,
                 json.dumps(translations, ensure_ascii=False), time.time()),
            )

    def count_batches(self, key: CacheKey) -> int:
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*) FROM batches WHERE file_hash=? AND track_index=? "
                "AND target_lang=? AND model=? AND glossary_hash=?",
                key.as_tuple(),
            ).fetchone()
        return int(row[0])

    def clear(self, key: CacheKey) -> None:
        with self._lock, self._db:
            self._db.execute(
                "DELETE FROM batches WHERE file_hash=? AND track_index=? AND target_lang=? "
                "AND model=? AND glossary_hash=?",
                key.as_tuple(),
            )

    # -------------------------------------------------------------------- edits

    def get_edits(self, key: CacheKey) -> dict[int, str]:
        with self._lock:
            rows = self._db.execute(
                "SELECT line_id, text FROM edits WHERE file_hash=? AND track_index=? "
                "AND target_lang=?",
                key.edit_tuple(),
            ).fetchall()
        return {int(line_id): text for line_id, text in rows}

    def set_edits(self, key: CacheKey, edits: dict[int, str | None]) -> None:
        """Store manual edits; a value of ``None`` removes the edit for that line."""
        with self._lock, self._db:
            for line_id, text in edits.items():
                if text is None:
                    self._db.execute(
                        "DELETE FROM edits WHERE file_hash=? AND track_index=? "
                        "AND target_lang=? AND line_id=?",
                        (*key.edit_tuple(), line_id),
                    )
                else:
                    self._db.execute(
                        "INSERT OR REPLACE INTO edits VALUES (?,?,?,?,?)",
                        (*key.edit_tuple(), line_id, text),
                    )

    def close(self) -> None:
        with self._lock:
            self._db.close()
