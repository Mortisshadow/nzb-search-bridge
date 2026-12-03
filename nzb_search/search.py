"""Small, dependency-free Newznab search planning and result reconciliation.

This module deliberately plans broadly. Indexer capabilities vary, so callers
can pass each parameter map to an indexer and let unsupported searches fail
independently.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import re
from typing import Any, Callable, Iterable, Mapping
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
    germanTitles: tuple[str, ...] = ()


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


def _media_titles(value: Any, field: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{field} must be a list of strings")
    titles: list[str] = []
    seen: set[str] = set()
    for title in value:
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"{field} must contain non-empty strings")
        key = _normal_title(title)
        if key and key not in seen:
            titles.append(title.strip())
            seen.add(key)
    return tuple(titles)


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
    titles = _media_titles(value.get("titles"), "titles")
    german_titles = _media_titles(value.get("germanTitles", ()), "germanTitles")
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
    if not (titles or german_titles or any(ids.values())):
        raise ValueError("Search requires a title or a media ID")
    return Media(
        id=media_id.strip(), kind=kind, titles=titles, anime=anime, germanTitles=german_titles,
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


def plan_supplements(media: Media, baseline: Mapping[str, str]) -> list[dict[str, str]]:
    """Plan bounded title variants and a season-only fallback for a native episode search."""
    titles = _media_titles((*media.titles, *media.germanTitles), "titles")
    if not titles:
        return []
    primary = _plain_title(titles[0])
    german = [_plain_title(title) for title in media.germanTitles
              if _normal_title(title) != _normal_title(primary)]
    aliases = list(dict.fromkeys([*german, *map(_plain_title, titles[1:])]))
    category = "2000" if media.kind == "movie" else "5000"
    native_title = _plain_title(baseline.get("q", "")).casefold() if baseline.get("t") == "search" else None
    native_categories = set(baseline["cat"].split(",")) if baseline.get("cat") else set()
    variants: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add_text(title: str, suffix: str = "", *, cat: str = category) -> None:
        query = f"{title} {suffix}".rstrip()
        key = (_plain_title(query).casefold(), cat)
        if key[0] == native_title and (not native_categories or set(cat.split(",")) <= native_categories):
            return
        if key not in seen:
            variants.append({"t": "search", "q": query, "cat": cat})
            seen.add(key)

    if media.kind == "movie":
        year = str(media.year) if media.year else ""
        # A specific title/year can also find movies misfiled under TV/HD.
        add_text(primary, year, cat="2000,5040" if year else "2000")
        add_text(primary, f"{year} German".strip())
        for title in aliases:
            add_text(title, year)
        if year:
            add_text(primary)
        return variants[:16]

    season = media.season if media.season is not None else media.tvdbSeason
    episode = media.episode if media.episode is not None else media.tvdbEpisode
    season_tag = f"S{season:02d}" if season is not None else ""
    episode_tag = f"{season_tag}E{episode:02d}" if season_tag and episode is not None else ""
    air_date = media.episodeAirDate.replace("-", " ") if media.episodeAirDate else ""
    absolute = media.absoluteEpisode if media.anime else None
    if episode_tag:
        add_text(primary, episode_tag)
    if air_date:
        add_text(primary, air_date)
    if season_tag or not air_date:
        add_text(primary, season_tag)
        add_text(primary, f"{season_tag} German".strip())
    if absolute:
        add_text(primary, f"{absolute:02d}")
    if german:
        add_text(german[0], season_tag or air_date)
    if (episode_tag and not air_date and baseline.get("t") == "tvsearch"
            and {"season", "ep"} <= baseline.keys()):
        # Reuse the native ID for season packs without repeating ID-based episode searches.
        variants.append({key: value for key, value in baseline.items() if key != "ep"})
    for title in german[1:]:
        add_text(title, season_tag or air_date)

    for title in aliases:
        add_text(title, episode_tag or air_date or season_tag)
        if absolute:
            add_text(title, f"{absolute:02d}")
        if season_tag:
            add_text(title, season_tag)
    if media.anime and media.relativeAbsoluteEpisode:
        add_text(primary, f"{media.relativeAbsoluteEpisode:02d}")
    if season is not None:
        add_text(primary, f"Season {season}")
    return variants[:16]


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
_ORDINAL_EPISODE = re.compile(
    r"(?i)(\d{1,2})(?:st|nd|rd|th)(?:[ ._-]+season)?[ ._-]+e(?:pisode[ ._-]*)?"
    r"(\d{1,4})(?:v\d+)?(?=$|[\W_])"
)
_ABSOLUTE_PREFIX = re.compile(r"(?i)(?:e(?:p(?:isode)?)?[ ._-]*)?(\d{1,4})(?:v\d+)?(?=$|[\W_])")
_TITLE_WORD = re.compile(r"[^\W_]+")
_RELEASE_GROUP = re.compile(r"^(?:\s*\[[^\[\]\r\n]+\]\s*)+")
_RELEASE_YEAR = re.compile(r"((?:19|20)\d{2})(?=$|[\W_])")
_LANGUAGE_TAG = r"(?:german|deutsch|english|multi|dual(?:[ ._-]+audio)?|dubs?|dubbed|subs?|subbed)"
_LEADING_LANGUAGE = re.compile(rf"(?i)(?:{_LANGUAGE_TAG}(?:[ ._()\[\]\-–—]+|$))+")
_RELEASE_TAG = re.compile(
    rf"(?i)(?:{_LANGUAGE_TAG}|\d{{3,4}}[pi]|4k|uhd|hd|hdr10|hdr|dolby|dv|"
    r"complete|komplett|pack|dl|web|webdl|webrip|bluray|bd|bdmv|bdrip|brrip|bdremux|dvd|dvdrip|hdtv|"
    r"remux|proper|repack|imax|extended|unrated|internal|limited|[hx][ ._-]?26[45]|hevc|av1)"
    r"(?=$|[\W_])"
)


def _id_match(media: Media, release: Release, *, consistent: bool = False) -> bool | None:
    pairs = (
        (media.imdbId, release.imdb_id),
        (media.tmdbId, release.tmdb_id),
        (media.tvdbId, release.tvdb_id),
    )
    normalized = [
        (left.removeprefix("tt").lstrip("0"), right.removeprefix("tt").lstrip("0"))
        for left, right in pairs if left and right
    ]
    comparable = [left == right for left, right in normalized if right or not consistent]
    if not comparable:
        return None
    return all(comparable) if consistent else any(comparable)


def _covers_episode(match: re.Match[str], episode: int | None) -> bool:
    if episode is None:
        return True
    first = int(match[3])
    last = int(match[5]) if match[5] else first
    return episode == first or first < episode <= last or episode in map(int, re.findall(r"\d+", match["tail"]))


def _relevance(media: Media, release: Release) -> int:
    title = release.title
    id_match = _id_match(media, release)
    if id_match is False:
        return 0
    normalized = _normal_title(title)
    if not id_match and not any(_normal_title(alias) in normalized for alias in media.titles):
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
        if any(s == season and _covers_episode(match, e) for s, e in coordinates):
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


def _release_tails(title: str, aliases: set[str]) -> Iterable[str]:
    """Find complete title prefixes, allowing a leading bracketed release group."""
    longest = max(map(len, aliases))
    for candidate in dict.fromkeys((title, _RELEASE_GROUP.sub("", title))):
        prefix = ""
        for word in _TITLE_WORD.finditer(candidate):
            prefix += _normal_title(word.group())
            if len(prefix) > longest:
                break
            if prefix in aliases:
                yield candidate[word.end():]


def _trim_release_tail(tail: str) -> str:
    return tail.lstrip(" \t._-–—()[]{}:").replace("_", ".")


def _supplement_series_rank(media: Media, tail: str) -> int:
    coordinates = {(media.season, media.episode), (media.tvdbSeason, media.tvdbEpisode)}
    coordinates = {(season, episode) for season, episode in coordinates if season is not None}
    if dated := _DATE_FORMS.match(tail):
        return 4 if media.episodeAirDate == "-".join(dated.groups()) or (
            not coordinates and not media.episodeAirDate
        ) else 0
    if media.episodeAirDate and not coordinates:
        return 0
    if year := _RELEASE_YEAR.match(tail):
        tail = _trim_release_tail(tail[year.end():])
    tail = _LEADING_LANGUAGE.sub("", tail, count=1)

    absolute = {media.absoluteEpisode, media.relativeAbsoluteEpisode} - {None} if media.anime else set()
    # Anime can use a global episode number with the original season prefix.
    expected = coordinates | {
        (season, number) for season, episode in coordinates if episode is not None for number in absolute
    }
    if numbered := _NUMBERED.match(tail):
        season = int(numbered[1] or numbered[2])
        return 4 if not expected or any(s == season and _covers_episode(numbered, e) for s, e in expected) else 0
    if ordinal := _ORDINAL_EPISODE.match(tail):
        season, episode = map(int, ordinal.groups())
        return 4 if not expected or (season, episode) in expected or (season, None) in expected else 0
    if pack := _SEASONS.match(tail):
        first, last = int(pack[1]), int(pack[2] or pack[1])
        rest = _trim_release_tail(tail[pack.end():])
        if rest and not _RELEASE_TAG.match(rest):
            return 0
        return 2 if not coordinates or any(first <= s <= last for s, _ in coordinates) else 0
    if media.anime:
        if (1, media.episode) in coordinates and media.episode is not None:
            absolute.add(media.episode)
        if episode := _ABSOLUTE_PREFIX.match(tail):
            return 4 if int(episode[1]) in absolute else 0
    return 1 if not coordinates and (not tail or _RELEASE_TAG.match(tail)) else 0


def supplement_relevance(media: Media, release: Release) -> int:
    """Require positive title and numbering evidence before adding a non-native result."""
    id_match = _id_match(media, release, consistent=True)
    if id_match is False:
        return 0
    aliases = {_normal_title(title) for title in (*media.titles, *media.germanTitles)} - {""}
    if not aliases:
        return 3 if id_match and media.kind == "movie" else 0
    for tail in _release_tails(release.title, aliases):
        tail = _trim_release_tail(tail)
        if media.kind == "series":
            if rank := _supplement_series_rank(media, tail):
                return rank
        else:
            if year := _RELEASE_YEAR.match(tail):
                if media.year and int(year[1]) != media.year:
                    continue
                tail = _trim_release_tail(tail[year.end():])
            if not tail or _RELEASE_TAG.match(tail):
                return 3
    return 0


def merge_releases(
    media: Media, batches: Iterable[Iterable[Release]], *,
    relevance: Callable[[Media, Release], int] = _relevance,
) -> list[Release]:
    """Filter unrelated results and merge exact duplicates deterministically.

    Same-indexer GUIDs are duplicates. Across indexers, only identical
    normalized release titles *and* sizes collapse; alternate encodes survive.
    """
    candidates: list[tuple[int, Release]] = []
    for batch in batches:
        for release in batch:
            rank = relevance(media, release)
            if rank:
                candidates.append((rank, release))
    candidates.sort(key=lambda pair: (
        -pair[0], pair[1].indexer_id, _normal_title(pair[1].title),
        pair[1].size, pair[1].guid, pair[1].download_url,
    ))
    return deduplicate_releases(release for _, release in candidates)


def deduplicate_releases(releases: Iterable[Release]) -> list[Release]:
    """Keep the first copy of a release in caller order."""
    result: list[Release] = []
    seen_guid: set[tuple[int, str]] = set()
    seen_url: set[str] = set()
    seen_release: dict[tuple[str, int], list[Release]] = {}
    for release in releases:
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
