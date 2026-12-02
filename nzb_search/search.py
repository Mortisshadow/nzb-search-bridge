"""Small, dependency-free Newznab search planning and result reconciliation.

This module deliberately plans broadly. Indexer capabilities vary, so callers
can pass each parameter map to an indexer and let unsupported searches fail
independently.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import re
from typing import Any, Iterable, Mapping
import unicodedata


@dataclass(frozen=True)
class Media:
    id: str
    kind: str
    titles: tuple[str, ...]
    year: int | None = None
    imdbId: str | None = None
    tmdbId: str | None = None
    tvdbId: str | None = None
    season: int | None = None
    episode: int | None = None
    tvdbSeason: int | None = None
    tvdbEpisode: int | None = None
    anime: bool = False
    absoluteEpisode: int | None = None
    relativeAbsoluteEpisode: int | None = None
    episodeAirDate: str | None = None


@dataclass(frozen=True)
class Release:
    indexer_id: int
    indexer: str
    guid: str
    download_url: str
    title: str
    size: int
    age_hours: int | None = None
    published: str | None = None
    poster: str | None = None
    audio_languages: tuple[str, ...] = ()
    subtitle_languages: tuple[str, ...] = ()
    imdb_id: str | None = None
    tmdb_id: str | None = None
    tvdb_id: str | None = None


def _optional_int(value: Any, name: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive integer")
    if not isinstance(value, (int, str)):
        raise ValueError(f"{name} must be a positive integer")
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a positive integer") from None
    if result < 0 or (isinstance(value, str) and not re.fullmatch(r"\d+", value.strip())):
        raise ValueError(f"{name} must be a positive integer")
    return result


def parse_media(value: Any) -> Media:
    """Validate and normalize one incoming JSON media object."""
    if not isinstance(value, Mapping):
        raise ValueError("media must be a JSON object")
    media_id = value.get("id")
    if not isinstance(media_id, str) or not media_id.strip():
        raise ValueError("id must be a non-empty string")
    kind = value.get("kind")
    if kind not in ("movie", "series"):
        raise ValueError("kind must be 'movie' or 'series'")
    raw_titles = value.get("titles")
    if not isinstance(raw_titles, (list, tuple)):
        raise ValueError("titles must be a list of strings")
    titles: list[str] = []
    seen: set[str] = set()
    for title in raw_titles:
        if not isinstance(title, str) or not title.strip():
            raise ValueError("titles must contain non-empty strings")
        normalized = title.strip()
        key = _normal_title(normalized)
        if key and key not in seen:
            titles.append(normalized)
            seen.add(key)
    fields = {
        key: _optional_int(value.get(key), key)
        for key in (
            "year", "season", "episode", "tvdbSeason", "tvdbEpisode",
            "absoluteEpisode", "relativeAbsoluteEpisode",
        )
    }
    if kind == "movie" and (fields["season"] is not None or fields["episode"] is not None):
        raise ValueError("movie cannot have season or episode")
    if fields["episode"] is not None and fields["season"] is None:
        raise ValueError("episode requires season")
    anime = value.get("anime", False)
    if not isinstance(anime, bool):
        raise ValueError("anime must be a boolean")
    air_date = value.get("episodeAirDate")
    if air_date is not None:
        if not isinstance(air_date, str):
            raise ValueError("episodeAirDate must be YYYY-MM-DD")
        try:
            date.fromisoformat(air_date)
        except ValueError:
            raise ValueError("episodeAirDate must be YYYY-MM-DD") from None
        if len(air_date) != 10:
            raise ValueError("episodeAirDate must be YYYY-MM-DD")
    ids: dict[str, str | None] = {}
    implied_ids = {
        "imdbId": r"(?:imdb:)?(tt\d+)(?::\d+:\d+)?",
        "tmdbId": r"tmdb:(\d+)(?::\d+:\d+)?",
        "tvdbId": r"tvdb:(\d+)(?::\d+:\d+)?",
    }
    for key in ("imdbId", "tmdbId", "tvdbId"):
        item = value.get(key)
        if item is None:
            match = re.fullmatch(implied_ids[key], media_id.strip(), re.IGNORECASE)
            item = match[1] if match else None
        if item is None:
            ids[key] = None
            continue
        pattern = r"(?:tt)?\d+" if key == "imdbId" else r"\d+"
        if not isinstance(item, (str, int)) or not re.fullmatch(pattern, str(item).strip().lower()):
            raise ValueError(f"{key} has an invalid value")
        ids[key] = str(item).strip().lower()
    if not titles and not any(ids.values()):
        raise ValueError("Search requires a title or a media ID")
    return Media(
        id=media_id.strip(), kind=kind, titles=tuple(titles), anime=anime,
        episodeAirDate=air_date, **fields, **ids
    )


def _normal_title(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).casefold()
    return "".join(character for character in value if character.isalnum())


def _plain_title(value: str) -> str:
    value = unicodedata.normalize("NFKC", value)
    words = "".join(
        character if unicodedata.category(character)[0] in "LMN" else " "
        for character in value
    )
    return " ".join(words.split())


def _title_phrase(value: str) -> str:
    words = " ".join(_normal_title(word) for word in _plain_title(value).split())
    return f" {words} "


_PART_WORDS = ("One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten")
_PART_ALTERNATES = {
    **{word.lower(): str(number) for number, word in enumerate(_PART_WORDS, 1)},
    **{str(number): word for number, word in enumerate(_PART_WORDS, 1)},
}
_PART_NUMBER = re.compile(
    r"(?:^| )part (" + "|".join(_PART_ALTERNATES) + r")(?= |$)", re.IGNORECASE | re.ASCII
)


def _part_number_alias(title: str) -> str | None:
    match = _PART_NUMBER.search(title)
    if match is None:
        return None
    start, end = match.span(1)
    return title[:start] + _PART_ALTERNATES[match[1].lower()] + title[end:]


def plan_queries(media: Media) -> list[dict[str, str]]:
    """Return deterministic Newznab query maps in descending relevance order."""
    params: list[dict[str, str]] = []
    category = "2000" if media.kind == "movie" else "5000"

    def add(query: Mapping[str, Any]) -> None:
        clean = {key: str(val) for key, val in query.items() if val is not None and str(val) != ""}
        clean.setdefault("cat", category)
        if clean not in params:
            params.append(clean)

    # Prefer TVDB for structured requests when we have its episode coordinates.
    id_fields: list[tuple[str, str | None]] = []
    prefer_tvdb = media.kind == "series" and (
        media.tvdbSeason is not None or not media.imdbId
    )
    if prefer_tvdb and media.tvdbId:
        id_fields.append(("tvdbid", media.tvdbId))
    if media.imdbId:
        id_fields.append(("imdbid", media.imdbId.removeprefix("tt")))
    if media.tmdbId:
        id_fields.append(("tmdbid", media.tmdbId))
    if media.tvdbId and not prefer_tvdb:
        id_fields.append(("tvdbid", media.tvdbId))
    season = media.season if media.season is not None else media.tvdbSeason
    episode = media.episode if media.episode is not None else media.tvdbEpisode

    def add_structured(key: str, identifier: str | None) -> None:
        if not identifier:
            return
        base: dict[str, Any] = {"t": "movie" if media.kind == "movie" else "tvsearch", key: identifier}
        if media.kind == "movie" and media.year:
            base["year"] = media.year
        if media.kind == "series" and media.episodeAirDate:
            year, month, day = media.episodeAirDate.split("-")
            add({**base, "season": year, "ep": f"{month}/{day}"})
            if season is None:
                return
        mapped_season = media.tvdbSeason if key == "tvdbid" else None
        mapped_episode = media.tvdbEpisode if key == "tvdbid" else None
        search_season = mapped_season if mapped_season is not None else season
        search_episode = mapped_episode if mapped_episode is not None else episode
        if media.kind == "series" and search_season is not None:
            base["season"] = search_season
            if search_episode is not None:
                base["ep"] = search_episode
        add(base)
        if "ep" in base:
            season_only = dict(base)
            season_only.pop("ep", None)
            add(season_only)

    def add_text(title: str) -> None:
        add({"t": "search", "q": title})

    def add_numbered(title: str, *, primary: bool = False) -> None:
        if media.kind == "movie":
            if primary and media.year:
                # Some movie releases are filed under TV/HD. Include that
                # category in the specific title-and-year query only.
                add({"t": "search", "q": f"{title} {media.year}", "cat": "2000,5040"})
            else:
                add_text(f"{title} {media.year}" if media.year else title)
            counterpart = _part_number_alias(title)
            if counterpart:
                add_text(f"{counterpart} {media.year}" if media.year else counterpart)
        elif season is not None:
            if episode is not None:
                add_text(f"{title} S{season:02d}E{episode:02d}")
            add_text(f"{title} S{season:02d}")
        elif not media.absoluteEpisode and not media.episodeAirDate:
            add_text(title)

    # Text queries also find releases that the indexer has not linked to an ID.
    primary = _plain_title(media.titles[0]) if media.titles else None
    if primary:
        add_numbered(primary, primary=True)
    if id_fields:
        add_structured(*id_fields[0])

    if primary:
        aliases = [_plain_title(title) for title in media.titles[1:]]
        if media.episodeAirDate:
            add_text(f"{primary} {media.episodeAirDate.replace('-', ' ')}")
        if media.absoluteEpisode:
            add_text(f"{primary} {media.absoluteEpisode:02d}")
        if aliases:
            add_numbered(aliases[0])
            if media.absoluteEpisode:
                add_text(f"{aliases[0]} {media.absoluteEpisode:02d}")
        if media.relativeAbsoluteEpisode:
            add_text(f"{primary} {media.relativeAbsoluteEpisode:02d}")
        for title in aliases[1:]:
            add_numbered(title)
        if media.kind == "movie" and media.year:
            add_text(primary)
        if season is not None:
            add_text(f"{primary} Season {season}")

    for key, identifier in id_fields[1:]:
        add_structured(key, identifier)
    return params[:16]


_NUMBERED = re.compile(
    r"(?i)\b(?:s(?:eason[ ._-]*)?(\d{1,2})[ ._-]*e(?:pisode[ ._-]*)?"
    r"|(\d{1,2})x)(\d{1,4})(?!\d)(?P<tail>(?:[ ._]*e\d{1,4})*)"
    r"(?:\s*[-–]\s*e?(\d{1,3})(?![a-z0-9]))?"
)
_SEASONS = re.compile(
    r"(?i)\bs(?:easons?[ ._-]*)?(\d{1,2})\b"
    r"(?:[ ._]*(?:-|–|to)[ ._]*s?(\d{1,2})\b)?"
)
_EP_ONLY = re.compile(r"(?i)\be(\d{1,4})\b|\s-\s(\d{1,4})(?:v\d+)?\b")
_DATE_FORMS = re.compile(r"(?<!\d)(20\d{2})[ ._-]?(\d{2})[ ._-]?(\d{2})(?!\d)")


def _id_match(media: Media, release: Release) -> bool | None:
    pairs = (
        (media.imdbId, release.imdb_id),
        (media.tmdbId, release.tmdb_id),
        (media.tvdbId, release.tvdb_id),
    )
    comparable = [
        left.removeprefix("tt").lstrip("0") == right.removeprefix("tt").lstrip("0")
        for left, right in pairs if left and right
    ]
    return any(comparable) if comparable else None


def _relevance(
    media: Media, release: Release, aliases: tuple[str, ...], part_aliases: tuple[str, ...],
) -> int:
    title = release.title
    id_match = _id_match(media, release)
    if id_match is False:
        return 0
    if not id_match:
        normalized = _normal_title(title)
        if not any(alias in normalized for alias in aliases):
            if not part_aliases:
                return 0
            phrase = _title_phrase(title)
            if not any(alias in phrase for alias in part_aliases):
                return 0
    if media.kind == "movie":
        return 3 if id_match or not media.year or str(media.year) in title else 1

    coordinates = {(media.season, media.episode), (media.tvdbSeason, media.tvdbEpisode)}
    coordinates = {(s, e) for s, e in coordinates if s is not None}
    absolute = {media.episode, media.absoluteEpisode, media.relativeAbsoluteEpisode} - {None}
    dated = _DATE_FORMS.search(title)
    if dated and media.episodeAirDate:
        return 4 if "-".join(dated.groups()) == media.episodeAirDate else 0
    if media.episodeAirDate and not coordinates:
        return 0
    numbered = list(_NUMBERED.finditer(title))
    for match in numbered:
        season = int(match[1] or match[2])
        first = int(match[3])
        episodes = {first, *(int(value) for value in re.findall(r"\d+", match["tail"]))}
        last = int(match[5]) if match[5] else first
        if any(s == season and (e is None or e in episodes or first <= e <= last)
               for s, e in coordinates):
            return 4
    if numbered and coordinates:
        return 0
    pack = _SEASONS.search(title)
    if pack and coordinates:
        first, last = int(pack[1]), int(pack[2] or pack[1])
        return 2 if any(first <= s <= last for s, _ in coordinates) else 0
    if media.anime and absolute:
        episode = _EP_ONLY.search(title)
        if episode:
            return 4 if int(episode[1] or episode[2]) in absolute else 0
    return 1


def merge_releases(media: Media, batches: Iterable[Iterable[Release]]) -> list[Release]:
    """Filter unrelated results and merge exact duplicates deterministically.

    Same-indexer GUIDs are duplicates. Across indexers, only identical
    normalized release titles *and* sizes collapse; alternate encodes survive.
    """
    aliases = tuple(_normal_title(title) for title in media.titles)
    part_aliases: tuple[str, ...] = ()
    if media.kind == "movie":
        part_aliases = tuple(
            _title_phrase(counterpart) for title in media.titles
            if (counterpart := _part_number_alias(_plain_title(title))) is not None
        )
    candidates: list[tuple[int, Release]] = []
    for batch in batches:
        for release in batch:
            rank = _relevance(media, release, aliases, part_aliases)
            if rank:
                candidates.append((rank, release))
    candidates.sort(key=lambda pair: (
        -pair[0], pair[1].indexer_id, _normal_title(pair[1].title),
        pair[1].size, pair[1].guid, pair[1].download_url,
    ))
    result: list[Release] = []
    seen_guid: set[tuple[int, str]] = set()
    seen_url: set[str] = set()
    seen_release: dict[tuple[str, int], list[Release]] = {}
    for _, release in candidates:
        guid_key = (release.indexer_id, release.guid)
        release_key = (_normal_title(release.title), release.size)
        if (release.guid and guid_key in seen_guid) or release.download_url in seen_url:
            continue
        earlier = seen_release.get(release_key, [])
        if release.size > 0 and any(_same_post(previous, release) for previous in earlier):
            continue
        if release.guid:
            seen_guid.add(guid_key)
        seen_url.add(release.download_url)
        seen_release.setdefault(release_key, []).append(release)
        result.append(release)
    return result


def _same_post(first: Release, second: Release) -> bool:
    if first.poster and second.poster and first.poster.casefold() != second.poster.casefold():
        return False
    if first.published and second.published and first.published != second.published:
        return False
    return True
