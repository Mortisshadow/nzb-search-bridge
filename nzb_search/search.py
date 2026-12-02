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
    if not isinstance(raw_titles, (list, tuple)) or not raw_titles:
        raise ValueError("titles must be a non-empty list of strings")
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
    if not titles:
        raise ValueError("titles must contain at least one usable title")
    fields = {
        key: _optional_int(value.get(key), key)
        for key in ("year", "season", "episode", "tvdbSeason", "tvdbEpisode", "absoluteEpisode")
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
    for key in ("imdbId", "tmdbId", "tvdbId"):
        item = value.get(key)
        if item is not None:
            if not isinstance(item, (str, int)) or isinstance(item, bool) or not str(item).strip():
                raise ValueError(f"{key} must be a non-empty string or integer")
            ids[key] = str(item).strip()
        else:
            ids[key] = None
    return Media(
        id=media_id.strip(), kind=kind, titles=tuple(titles), anime=anime,
        episodeAirDate=air_date, **fields, **ids
    )


def _normal_title(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).casefold()
    value = "".join(c for c in value if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "", value)


def plan_queries(media: Media) -> list[dict[str, str]]:
    """Return deterministic Newznab query maps in descending relevance order."""
    params: list[dict[str, str]] = []
    category = "2000" if media.kind == "movie" else "5000"

    def add(query: Mapping[str, Any]) -> None:
        clean = {key: str(val) for key, val in query.items() if val is not None and str(val) != ""}
        clean["cat"] = category
        if clean not in params:
            params.append(clean)

    # A query carrying an indexable ID is the strongest signal. TVDB episode
    # coordinates take precedence when present, as they belong to the same map.
    id_fields: list[tuple[str, str | None]] = []
    if media.kind == "series" and media.tvdbId:
        id_fields.append(("tvdbid", media.tvdbId))
    if media.imdbId:
        id_fields.append(("imdbid", media.imdbId.removeprefix("tt")))
    if media.tmdbId:
        id_fields.append(("tmdbid", media.tmdbId))
    if media.tvdbId and media.kind != "series":
        id_fields.append(("tvdbid", media.tvdbId))
    season = media.tvdbSeason if media.tvdbSeason is not None else media.season
    episode = media.tvdbEpisode if media.tvdbEpisode is not None else media.episode
    def add_structured(key: str, identifier: str | None) -> None:
        if not identifier:
            return
        base: dict[str, Any] = {"t": "movie" if media.kind == "movie" else "tvsearch", key: identifier}
        if media.kind == "movie" and media.year:
            base["year"] = media.year
        if media.kind == "series" and season is not None:
            base["season"] = season
            if episode is not None:
                base["ep"] = episode
        add(base)
        if media.kind == "series" and season is not None and episode is not None:
            season_only = dict(base)
            season_only.pop("ep", None)
            add(season_only)

    # Put the best structured request first. For episode searches the adjacent
    # season-only request finds complete packs even when the episode query hits.
    if id_fields:
        add_structured(*id_fields[0])

    # Older indexers expose only generic search, and some accept IDs only via q.
    titles = list(media.titles)
    variants: list[str] = []
    if media.kind == "series" and titles:
        primary = titles[0]
        if season is not None and episode is not None:
            variants.append(f"{primary} S{season:02d}E{episode:02d}")
        if season is not None:
            variants.append(f"{primary} S{season:02d}")
        if media.episodeAirDate:
            variants.append(f"{primary} {media.episodeAirDate}")
    for query in variants:
        add({"t": "search", "q": query})

    # Then try remaining IDs, followed by every alias and anime absolute title.
    for key, identifier in id_fields[1:]:
        add_structured(key, identifier)
    variants = []
    if media.anime and media.absoluteEpisode and media.titles:
        variants.extend(f"{title} {media.absoluteEpisode:02d}" for title in titles)
    for title in titles:
        if media.kind == "movie":
            add({"t": "search", "q": f"{title} {media.year}" if media.year else title})
            continue
        if media.episodeAirDate:
            variants.append(f"{title} {media.episodeAirDate}")
        if title != titles[0] and season is not None and episode is not None:
            variants.append(f"{title} S{season:02d}E{episode:02d}")
        if title != titles[0] and season is not None:
            variants.append(f"{title} S{season:02d}")
    for query in variants:
        add({"t": "search", "q": query})
    return params[:16]


_SEASON_EP_PATTERNS = (
    re.compile(r"(?i)(?:^|[^a-z0-9])s(\d{1,2})[ ._-]*e(\d{1,3})(?:[^0-9]|$)"),
    re.compile(r"(?i)(?:^|[^0-9])(\d{1,2})x(\d{1,3})(?:[^0-9]|$)"),
    re.compile(r"(?i)(?:^|[^a-z0-9])season[ ._-]*(\d{1,2})[ ._-]*(?:episode[ ._-]*)?(\d{1,3})(?:[^0-9]|$)"),
)
_SEASON_ONLY_PATTERNS = (
    re.compile(r"(?i)(?:^|[^a-z0-9])s(\d{1,2})(?:[ ._-]*(?:complete|batch|pack))?(?:[^a-z0-9]|$)"),
    re.compile(r"(?i)(?:^|[^a-z0-9])season[ ._-]*(\d{1,2})(?:[ ._-]*(?:complete|batch|pack))?(?:[^0-9]|$)"),
)
_EP_ONLY = re.compile(r"(?i)(?:^|[^a-z0-9])e(\d{1,3})(?:[^0-9]|$)")
_DATE_FORMS = re.compile(r"(?<!\d)(\d{4})[ ._-]?(\d{2})[ ._-]?(\d{2})(?!\d)")


def _episode_relevance(media: Media, title: str) -> int:
    """Return 0 for unrelated, otherwise higher values for exact episodes."""
    normalized = _normal_title(title)
    matching = [t for t in media.titles if _normal_title(t) and _normal_title(t) in normalized]
    if not matching:
        return 0
    if media.kind == "movie":
        return 3 if not media.year or str(media.year) in title else 1
    season = media.tvdbSeason if media.tvdbSeason is not None else media.season
    episode = media.tvdbEpisode if media.tvdbEpisode is not None else media.episode
    if season is None:
        return 1
    pair = next((pattern.search(title) for pattern in _SEASON_EP_PATTERNS if pattern.search(title)), None)
    if pair:
        got_season, got_episode = int(pair.group(1)), int(pair.group(2))
        if got_season != season:
            return 0
        return 4 if episode is None or got_episode == episode else 0
    season_match = next((pattern.search(title) for pattern in _SEASON_ONLY_PATTERNS if pattern.search(title)), None)
    if season_match:
        return 2 if int(season_match.group(1)) == season else 0
    ep_match = _EP_ONLY.search(title)
    if ep_match and episode is not None:
        target_ep = media.absoluteEpisode if media.anime and media.absoluteEpisode else episode
        return 3 if int(ep_match.group(1)) == target_ep else 0
    if media.episodeAirDate:
        y, m, d = media.episodeAirDate.split("-")
        compact = f"{y}{m}{d}"
        if compact in re.sub(r"\D", "", title):
            return 3
    # A title match without any recognizable episode marker is retained as a
    # possible season pack/poorly formatted release, but ranked last.
    return 1


def merge_releases(media: Media, batches: Iterable[Iterable[Release]]) -> list[Release]:
    """Filter unrelated results and merge exact duplicates deterministically.

    Same-indexer GUIDs are duplicates. Across indexers, only identical
    normalized release titles *and* sizes collapse; alternate encodes survive.
    """
    candidates: list[tuple[int, Release]] = []
    for batch in batches:
        for release in batch:
            rank = _episode_relevance(media, release.title)
            if rank:
                candidates.append((rank, release))
    candidates.sort(key=lambda pair: (
        -pair[0], pair[1].indexer_id, _normal_title(pair[1].title),
        pair[1].size, pair[1].guid, pair[1].download_url,
    ))
    result: list[Release] = []
    seen_guid: set[tuple[int, str]] = set()
    seen_url: set[str] = set()
    seen_release: set[tuple[str, int]] = set()
    for _, release in candidates:
        guid_key = (release.indexer_id, release.guid)
        release_key = (_normal_title(release.title), release.size)
        if guid_key in seen_guid or (release.download_url and release.download_url in seen_url):
            continue
        if release_key[0] and release_key in seen_release:
            continue
        seen_guid.add(guid_key)
        if release.download_url:
            seen_url.add(release.download_url)
        if release_key[0]:
            seen_release.add(release_key)
        result.append(release)
    return result
