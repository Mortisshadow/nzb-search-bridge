"""Resolve Newznab media IDs for the bridge's release search planner."""

from __future__ import annotations

import http.client
import json
import math
import re
import time
from datetime import date
from typing import Any, Mapping
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from .search import Media, parse_media


CINEMETA_URL = "https://v3-cinemeta.strem.io"
TMDB_URL = "https://api.themoviedb.org/3"
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_NEWZNAB_IDS = {"imdbid": "imdbId", "tmdbid": "tmdbId", "tvdbid": "tvdbId"}


class MetadataError(ValueError):
    """The request provides no usable metadata lookup key."""


def _object(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _title(value: Any) -> str | None:
    if isinstance(value, str):
        value = value.strip()
        if 0 < len(value) <= 256 and any(character.isalnum() for character in value):
            return value
    return None


def _id(value: Any, *, imdb: bool = False) -> str | None:
    if type(value) not in (str, int):
        return None
    digits = str(value).strip().lower()
    if imdb:
        digits = digits.removeprefix("tt")
    if not re.fullmatch(r"[0-9]{1,16}", digits) or not int(digits):
        return None
    digits = str(int(digits))
    return f"tt{digits.zfill(7)}" if imdb else digits


def _number(value: Any) -> int | None:
    if type(value) in (str, int) and re.fullmatch(r"[0-9]{1,4}", str(value)):
        return int(value)
    return None


def _air_date(value: Any) -> str | None:
    if isinstance(value, str) and re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}(?:$|T)", value):
        try:
            return date.fromisoformat(value[:10]).isoformat()
        except ValueError:
            pass
    return None


def _coordinates(kind: str, season: str | None, episode: str | None) -> tuple[int | None, int | None, str | None]:
    if kind == "movie" and (season is not None or episode is not None):
        raise ValueError("Movies do not have season or episode numbers")
    if episode is not None and season is None:
        raise ValueError("Episode requires a season")
    season_number, episode_number = _number(season), _number(episode)
    if season is not None and season_number is None:
        raise ValueError("Invalid season number")
    if isinstance(episode, str) and (month_day := re.fullmatch(r"([0-9]{1,2})/([0-9]{1,2})", episode)):
        if season is None or len(str(season)) != 4:
            raise ValueError("Daily episode requires a four-digit year")
        air_date = _air_date(f"{season}-{int(month_day[1]):02d}-{int(month_day[2]):02d}")
        if air_date is None:
            raise ValueError("Invalid daily episode date")
        return None, None, air_date
    if episode is not None and episode_number is None:
        raise ValueError("Invalid episode number")
    return season_number, episode_number, None


def _year(*values: Any) -> int | None:
    for value in values:
        if type(value) in (str, int) and (match := re.match(r"^([1-9][0-9]{3})(?![0-9])", str(value))):
            return int(match[1])
    return None


def _base_url(value: str) -> str:
    value = value.strip().rstrip("/")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("Invalid metadata base URL") from None
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.query or parsed.fragment or port == 0):
        raise ValueError("Invalid metadata base URL")
    return value


def _schedule(meta: dict) -> dict[tuple[int, int], dict]:
    videos = {}
    for value in _list(meta.get("videos")):
        video = _object(value)
        season = _number(video.get("season"))
        episode = _number(video.get("episode"))
        if season is not None and episode is not None:
            videos[season, episode] = video
    return videos


def _absolute_episode(videos: dict[tuple[int, int], dict], season: int, episode: int) -> int | None:
    if not season or not episode:
        return None
    video = videos.get((season, episode), {})
    declared = _number(video.get("absoluteEpisode"))
    if declared:
        return declared
    if season == 1:
        return episode
    if not video:
        return None
    prior = {s: set() for s in range(1, season)}
    for s, e in videos:
        if s in prior and e:
            prior[s].add(e)
    if any(not episodes or len(episodes) != max(episodes) for episodes in prior.values()):
        return None
    return episode + sum(map(len, prior.values()))


def _titles(cinemeta: dict, tmdb: dict, query: str | None) -> tuple[list[str], list[str]]:
    german, localized = [], []
    for value in _list(_object(tmdb.get("translations")).get("translations")):
        entry = _object(value)
        data = _object(entry.get("data"))
        group = german if entry.get("iso_639_1") == "de" else localized
        group.append(data.get("title") or data.get("name"))
    alternatives = _object(tmdb.get("alternative_titles"))
    other_alternatives = []
    for value in _list(alternatives.get("titles") or alternatives.get("results")):
        entry = _object(value)
        group = german if entry.get("iso_3166_1") in ("DE", "AT", "CH") else other_alternatives
        group.append(entry.get("title"))
    candidates = (
        cinemeta.get("name"), tmdb.get("title"), tmdb.get("name"), query,
        *german,
        tmdb.get("original_title"), tmdb.get("original_name"), cinemeta.get("originalTitle"),
        *_list(cinemeta.get("aliases")), *other_alternatives, *localized,
    )
    titles = list(dict.fromkeys(title for value in candidates if (title := _title(value))))[:20]
    german_titles = {title for value in german if (title := _title(value))}
    return titles, [title for title in titles if title in german_titles]


class MetadataResolver:
    def __init__(self, cinemeta_url: str = CINEMETA_URL, tmdb_token: str | None = None,
                 timeout: float = 4.0, tmdb_url: str = TMDB_URL) -> None:
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Metadata timeout must be positive")
        self._cinemeta_url = _base_url(cinemeta_url)
        self._tmdb_url = _base_url(tmdb_url)
        self._tmdb_token = tmdb_token.strip() if tmdb_token else None
        self._timeout = timeout

    def _fetch(self, url: str, deadline: float, *, tmdb: bool = False) -> dict:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {}
        request = Request(url, headers={"Accept": "application/json"})
        if tmdb and self._tmdb_token:
            request.add_unredirected_header("Authorization", f"Bearer {self._tmdb_token}")
        try:
            # Leave time for the other provider when both are configured.
            timeout = min(remaining, self._timeout / 2) if self._tmdb_token else remaining
            with urlopen(request, timeout=timeout) as response:
                data = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(data) <= _MAX_RESPONSE_BYTES and time.monotonic() < deadline:
                return _object(json.loads(data))
        except (OSError, ValueError, RecursionError, http.client.HTTPException):
            pass
        return {}

    def _tmdb_meta(self, kind: str, ids: dict[str, str], deadline: float) -> dict:
        if not self._tmdb_token:
            return {}
        resource = "movie" if kind == "movie" else "tv"
        tmdb_id = ids.get("tmdbId")
        if not tmdb_id:
            external_id = ids.get("imdbId") or (ids.get("tvdbId") if kind == "series" else None)
            if not external_id:
                return {}
            source = "imdb_id" if ids.get("imdbId") else "tvdb_id"
            lookup_url = f"{self._tmdb_url}/find/{external_id}?external_source={source}"
            lookup = self._fetch(lookup_url, deadline, tmdb=True)
            results = [_object(entry) for entry in _list(lookup.get(f"{resource}_results"))]
            if len(results) != 1:
                return {}
            tmdb_id = _id(results[0].get("id"))
            if not tmdb_id:
                return {}
        query = urlencode({"append_to_response": "external_ids,translations,alternative_titles"})
        meta = self._fetch(f"{self._tmdb_url}/{resource}/{tmdb_id}?{query}", deadline, tmdb=True)
        return meta if _id(meta.get("id")) == tmdb_id else {}

    def _cinemeta_meta(self, kind: str, imdb_id: str | None, deadline: float) -> dict:
        if not imdb_id:
            return {}
        result = self._fetch(f"{self._cinemeta_url}/meta/{kind}/{imdb_id}.json", deadline)
        meta = _object(result.get("meta"))
        identifier = _id(meta.get("imdb_id") or meta.get("id") or imdb_id, imdb=True)
        if meta.get("type", kind) != kind or identifier != imdb_id:
            return {}
        return meta

    def resolve(self, kind: str, ids: Mapping[str, str], season: str | None = None,
                episode: str | None = None, query: str | None = None) -> Media:
        if kind not in {"movie", "series"}:
            raise ValueError("Invalid media kind")
        season_number, episode_number, air_date = _coordinates(kind, season, episode)
        resolved: dict[str, str] = {}
        for key, field in _NEWZNAB_IDS.items():
            if key in ids:
                identifier = _id(ids[key], imdb=key == "imdbid")
                if identifier is None:
                    raise ValueError(f"Invalid {key}")
                resolved[field] = identifier
        if not resolved and not _title(query):
            raise MetadataError("Search requires a supported ID or title")

        deadline = time.monotonic() + self._timeout
        imdb_id = resolved.get("imdbId")
        cinemeta = self._cinemeta_meta(kind, imdb_id, deadline)
        cinemeta_tmdb = _id(cinemeta.get("tmdb_id") or cinemeta.get("moviedb_id"))
        if resolved.get("tmdbId") and cinemeta_tmdb and resolved["tmdbId"] != cinemeta_tmdb:
            raise ValueError("Media IDs refer to different titles")
        tmdb_lookup = dict(resolved)
        if cinemeta_tmdb:
            tmdb_lookup.setdefault("tmdbId", cinemeta_tmdb)
        tmdb = self._tmdb_meta(kind, tmdb_lookup, deadline)
        external = _object(tmdb.get("external_ids"))
        tmdb_imdb = _id(external.get("imdb_id") or tmdb.get("imdb_id"), imdb=True)
        tmdb_tvdb = _id(external.get("tvdb_id"))
        if (imdb_id and tmdb_imdb and imdb_id != tmdb_imdb) or (
            resolved.get("tvdbId") and tmdb_tvdb and resolved["tvdbId"] != tmdb_tvdb
        ):
            raise ValueError("Media IDs refer to different titles")
        if not imdb_id and tmdb_imdb:
            cinemeta = self._cinemeta_meta(kind, tmdb_imdb, deadline)
        inferred = {
            "imdbId": tmdb_imdb,
            "tmdbId": _id(tmdb.get("id")) or cinemeta_tmdb,
            "tvdbId": tmdb_tvdb or _id(cinemeta.get("tvdb_id")),
        }
        resolved.update({key: value for key, value in inferred.items() if value and key not in resolved})

        videos = _schedule(cinemeta)
        if air_date:
            matching = [key for key, video in videos.items() if _air_date(video.get("released")) == air_date]
            if len(matching) == 1:
                season_number, episode_number = matching[0]
        genres = [value.casefold() for value in _list(cinemeta.get("genres")) if isinstance(value, str)]
        anime = cinemeta.get("anime") is True or "anime" in genres or (
            "animation" in genres and cinemeta.get("country") in ("Japan", "JP")
        ) or (
            tmdb.get("original_language") == "ja"
            and any(_object(genre).get("id") == 16 for genre in _list(tmdb.get("genres")))
        )
        absolute = None
        if anime and season_number is not None and episode_number is not None:
            absolute = _absolute_episode(videos, season_number, episode_number)
        media_id = resolved.get("imdbId") or next(
            (f"{key.removesuffix('Id')}:{resolved[key]}" for key in ("tmdbId", "tvdbId") if key in resolved),
            "query",
        )
        titles, german_titles = _titles(cinemeta, tmdb, query)
        return parse_media({
            "id": media_id, "kind": kind, "titles": titles, "germanTitles": german_titles,
            "year": _year(cinemeta.get("releaseInfo"), cinemeta.get("year"),
                          tmdb.get("release_date"), tmdb.get("first_air_date"), cinemeta.get("released")),
            "season": season_number, "episode": episode_number, "episodeAirDate": air_date,
            "anime": anime, "absoluteEpisode": absolute, **resolved,
        })
