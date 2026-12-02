from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, time, timedelta
from math import ceil
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4
from zoneinfo import ZoneInfo

from .search import Release


class LimitReached(Exception):
    def __init__(self, retry_after: int):
        self.retry_after = retry_after


class State:
    def __init__(self, path: Path, timezone: ZoneInfo):
        self.path = path
        self.timezone = timezone
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS operations (
                    id TEXT PRIMARY KEY, person TEXT NOT NULL, media TEXT NOT NULL,
                    day TEXT NOT NULL, charged INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS operations_by_day
                    ON operations (person, day) WHERE charged = 1;
                CREATE TABLE IF NOT EXISTS downloads (
                    token TEXT PRIMARY KEY, indexer_id INTEGER NOT NULL,
                    url TEXT NOT NULL, UNIQUE (indexer_id, url)
                );
            """)

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    def admit(self, person: str, limit: int | None, *, now: datetime | None = None) -> None:
        if limit is None:
            return
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            local_now = (now or datetime.now(self.timezone)).astimezone(self.timezone)
            day = local_now.date()
            used, = db.execute(
                "SELECT count(*) FROM operations WHERE person = ? AND day = ? AND charged = 1",
                (person, day.isoformat()),
            ).fetchone()
            if used >= limit:
                midnight = datetime.combine(day + timedelta(days=1), time.min, tzinfo=self.timezone)
                raise LimitReached(max(1, ceil(midnight.timestamp() - local_now.timestamp())))
            db.execute(
                "INSERT INTO operations (id, person, media, day, charged) VALUES (?, ?, ?, ?, ?)",
                (uuid4().hex, person, "", day.isoformat(), 1),
            )

    def save_downloads(self, releases: list[Release]) -> list[str]:
        tokens = []
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for release in releases:
                link = (release.indexer_id, release.download_url)
                row = db.execute(
                    "SELECT token FROM downloads WHERE indexer_id = ? AND url = ?", link
                ).fetchone()
                if row:
                    tokens.append(row[0])
                    continue
                token = token_urlsafe(24)
                db.execute(
                    "INSERT INTO downloads (token, indexer_id, url) VALUES (?, ?, ?)",
                    (token, *link),
                )
                tokens.append(token)
        return tokens

    def download(self, token: str) -> tuple[int, str] | None:
        with closing(self.connect()) as db:
            return db.execute(
                "SELECT indexer_id, url FROM downloads WHERE token = ?", (token,)
            ).fetchone()
