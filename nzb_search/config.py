from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Person:
    name: str
    daily_limit: int | None


def key_digest(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def load_people(path: Path) -> dict[str, Person]:
    records = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(records, dict) or not records:
        raise ValueError("Invalid people configuration")

    people = {}
    for name, record in records.items():
        if not name or not isinstance(record, dict):
            raise ValueError("Invalid person")
        api_key = record.get("api_key")
        limit = record["daily_limit"]
        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValueError("Invalid daily limit")
        if not isinstance(api_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", api_key):
            raise ValueError("Invalid Newznab API key")
        digest = key_digest(api_key)
        if digest in people:
            raise ValueError("Duplicate Newznab API key")
        people[digest] = Person(name, limit)
    return people


def number(key: str, default: int, maximum: int) -> int:
    value = int(os.environ.get(key, default))
    if not 1 <= value <= maximum:
        raise ValueError("Configuration value out of bounds")
    return value


@dataclass(frozen=True)
class Settings:
    prowlarr_url: str
    prowlarr_key: str
    indexer_ids: tuple[int, ...]
    redirect_hosts: tuple[str, ...]
    grab_url: str
    database: Path
    timezone: ZoneInfo
    people: dict[str, Person]
    metadata_url: str = "https://v3-cinemeta.strem.io"
    tmdb_token: str | None = None
    metadata_timeout: int = 4
    parallelism: int = 4
    active_searches: int = 4
    variants: int = 8
    pages: int = 2
    page_size: int = 250
    timeout: int = 8
    search_timeout: int = 18

    @classmethod
    def from_env(cls) -> Settings:
        grab_url = os.environ["NZB_GRAB_URL"].rstrip("/")
        grab = urlsplit(grab_url)
        if (
            grab.scheme not in ("http", "https") or not grab.hostname
            or grab.username is not None or grab.query or grab.fragment
            or grab.path
        ):
            raise ValueError("Invalid NZB_GRAB_URL")
        indexer_ids = tuple(dict.fromkeys(
            int(part) for part in os.environ["PROWLARR_INDEXER_IDS"].split(",")
        ))
        if not 1 <= len(indexer_ids) <= 16 or min(indexer_ids) < 1:
            raise ValueError("Configure 1 to 16 Usenet indexer IDs")
        prowlarr_key = os.environ["PROWLARR_API_KEY"]
        people = load_people(Path(os.environ.get("NZB_PEOPLE", "/config/people.json")))
        if not prowlarr_key or key_digest(prowlarr_key) in people:
            raise ValueError("Invalid service credentials")

        return cls(
            prowlarr_url=os.environ["PROWLARR_URL"],
            prowlarr_key=prowlarr_key,
            indexer_ids=indexer_ids,
            redirect_hosts=tuple(
                host.strip().lower() for host in os.environ.get(
                    "PROWLARR_REDIRECT_HOSTS", ""
                ).split(",") if host.strip()
            ),
            grab_url=grab_url,
            database=Path(os.environ.get("NZB_DB", "/data/nzb-search.sqlite3")),
            timezone=ZoneInfo(os.environ.get("NZB_TIMEZONE", "Europe/Berlin")),
            people=people,
            metadata_url=os.environ.get("NZB_METADATA_URL", "https://v3-cinemeta.strem.io"),
            tmdb_token=os.environ.get("NZB_TMDB_TOKEN") or None,
            metadata_timeout=number("NZB_METADATA_TIMEOUT", 4, 15),
            parallelism=number("NZB_PARALLELISM", 4, 16),
            active_searches=number("NZB_ACTIVE_SEARCHES", 4, 16),
            variants=number("NZB_VARIANTS", 8, 16),
            pages=number("NZB_PAGES", 2, 4),
            page_size=number("NZB_PAGE_SIZE", 250, 500),
            timeout=number("PROWLARR_TIMEOUT", 8, 60),
            search_timeout=number("NZB_SEARCH_TIMEOUT", 18, 60),
        )
