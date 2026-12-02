from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Person:
    name: str
    daily_limit: int | None


def load_people(path: Path) -> dict[str, Person]:
    records = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(records, dict) or not records:
        raise ValueError("Invalid people configuration")

    people = {}
    for name, record in records.items():
        if not name or not isinstance(record, dict):
            raise ValueError("Invalid person")
        aliases = record.get("accounts")
        limit = record["daily_limit"]
        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValueError("Invalid daily limit")
        if not isinstance(aliases, list) or not aliases:
            raise ValueError("A person requires an AIOStreams account")
        for alias in aliases:
            if not isinstance(alias, str) or not alias or alias in people:
                raise ValueError("Invalid or duplicate AIOStreams account")
            people[alias] = Person(name, limit)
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
    search_token: str
    grab_url: str
    database: Path
    timezone: ZoneInfo
    people: dict[str, Person]
    parallelism: int = 4
    active_searches: int = 4
    variants: int = 8
    pages: int = 2
    page_size: int = 50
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
        token = os.environ["NZB_SEARCH_TOKEN"]
        prowlarr_key = os.environ["PROWLARR_API_KEY"]
        if len(token) < 24 or not prowlarr_key or token == prowlarr_key:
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
            search_token=token,
            grab_url=grab_url,
            database=Path(os.environ.get("NZB_DB", "/data/nzb-search.sqlite3")),
            timezone=ZoneInfo(os.environ.get("NZB_TIMEZONE", "Europe/Berlin")),
            people=load_people(Path(os.environ.get("NZB_PEOPLE", "/config/people.json"))),
            parallelism=number("NZB_PARALLELISM", 4, 16),
            active_searches=number("NZB_ACTIVE_SEARCHES", 4, 16),
            variants=number("NZB_VARIANTS", 8, 16),
            pages=number("NZB_PAGES", 2, 4),
            page_size=number("NZB_PAGE_SIZE", 50, 100),
            timeout=number("PROWLARR_TIMEOUT", 8, 60),
            search_timeout=number("NZB_SEARCH_TIMEOUT", 18, 60),
        )
