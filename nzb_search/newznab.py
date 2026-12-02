"""Newznab XML requests and responses for the gateway."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from email.utils import format_datetime
from typing import Literal
from urllib.parse import parse_qsl
from xml.etree import ElementTree as ET


DEFAULT_LIMIT = 50
MAX_LIMIT = 500
MAX_OFFSET = 10_000
XML_NAMESPACE = "http://www.newznab.com/DTD/2010/feeds/attributes/"
CAPS = f"""<?xml version="1.0" encoding="UTF-8"?>
<caps>
  <server title="NZB Search"/>
  <limits max="{MAX_LIMIT}" default="{DEFAULT_LIMIT}"/>
  <searching>
    <search available="no" supportedParams=""/>
    <movie-search available="yes" supportedParams="imdbid,tmdbid"/>
    <tv-search available="yes" supportedParams="imdbid,tmdbid,season,ep"/>
  </searching>
  <categories><category id="2000" name="Movies"/><category id="5000" name="TV"/></categories>
</caps>""".encode("UTF-8")

_INVALID_XML_CHARS = re.compile(r"[^\x09\x0A\x0D\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]")
_PROBE_PARAMS = frozenset({"t", "apikey", "limit", "offset", "o", "cat", "extended"})


class NewznabError(ValueError):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class NewznabRequest:
    kind: Literal["caps", "probe", "movie", "series"]
    key: str = field(default="", repr=False)
    ids: dict[str, str] = field(default_factory=dict)
    season: str | None = None
    episode: str | None = None
    air_date: str | None = None
    limit: int = DEFAULT_LIMIT
    offset: int = 0


def parse_request(query: str) -> NewznabRequest:
    try:
        if len(query) > 4096:
            raise ValueError
        pairs = parse_qsl(query, keep_blank_values=True, max_num_fields=32, errors="strict")
    except ValueError:
        raise NewznabError(201, "Invalid parameters") from None

    params: dict[str, str] = {}
    for name, value in pairs:
        name = name.lower()
        if name in params:
            raise NewznabError(201, "Duplicate parameters")
        params[name] = value

    request_type = params.get("t", "").lower()
    if not request_type:
        raise NewznabError(200, "Missing function")
    if params.get("o", "xml").lower() != "xml":
        raise NewznabError(201, "Only XML output is supported")
    if request_type == "caps":
        return NewznabRequest("caps")
    if request_type not in ("search", "movie", "tvsearch"):
        raise NewznabError(202, "Unsupported function")

    limit = min(_number(params.get("limit"), DEFAULT_LIMIT, 1, 1_000_000), MAX_LIMIT)
    offset = _number(params.get("offset"), 0, 0, MAX_OFFSET)
    key = params.get("apikey", "")
    if request_type == "search":
        if params.keys() - _PROBE_PARAMS:
            raise NewznabError(202, "Only movie and TV ID searches are supported")
        return NewznabRequest("probe", key, limit=limit, offset=offset)

    ids = {}
    if params.keys() & {"q", "rid", "tvdbid"}:
        raise NewznabError(201, "Only IMDb and TMDb IDs are supported")
    for name in ("imdbid", "tmdbid"):
        if name not in params:
            continue
        value = params[name]
        if name == "imdbid":
            value = value.lower().removeprefix("tt")
        if not re.fullmatch(r"[0-9]{1,16}", value) or not int(value):
            raise NewznabError(201, "Invalid media ID")
        ids[name] = value if name == "imdbid" else str(int(value))
    if not ids:
        raise NewznabError(200, "Missing media ID")

    season, episode = params.get("season"), params.get("ep")
    if request_type == "movie":
        if season is not None or episode is not None:
            raise NewznabError(201, "Season and episode are only supported for TV")
        return NewznabRequest("movie", key, ids, limit=limit, offset=offset)

    air_date = _episode_date(season, episode)
    return NewznabRequest(
        "series", key, ids, season=season, episode=episode,
        air_date=air_date, limit=limit, offset=offset,
    )


def _number(value: str | None, default: int, minimum: int, maximum: int) -> int:
    if value is None:
        return default
    if re.fullmatch(r"[0-9]{1,7}", value):
        number = int(value)
        if minimum <= number <= maximum:
            return number
    raise NewznabError(201, "Invalid pagination parameters")


def _episode_date(season: str | None, episode: str | None) -> str | None:
    if season is not None and not re.fullmatch(r"[0-9]{1,4}", season):
        raise NewznabError(201, "Invalid season")
    if episode is None:
        return None
    if season is None:
        raise NewznabError(200, "Episode requires a season")
    if re.fullmatch(r"[0-9]{1,4}", episode):
        return None
    if len(season) == 4 and re.fullmatch(r"[0-9]{2}/[0-9]{2}", episode):
        month, day = episode.split("/")
        try:
            return date(int(season), int(month), int(day)).isoformat()
        except ValueError:
            pass
    raise NewznabError(201, "Invalid episode")


def _xml_text(value: str) -> str:
    return _INVALID_XML_CHARS.sub("", value)


def _xml(document: ET.Element) -> bytes:
    return ET.tostring(document, encoding="UTF-8", xml_declaration=True)


def error_xml(code: int, message: str) -> bytes:
    return _xml(ET.Element("error", code=str(code), description=_xml_text(message)))


def _append_attr(item: ET.Element, name: str, value: str) -> None:
    ET.SubElement(item, "newznab:attr", name=name, value=_xml_text(value))


def rss(
    results: list[dict], offset: int = 0, total: int | None = None, *,
    category: int | None = None,
) -> bytes:
    document = ET.Element("rss", {"version": "2.0", "xmlns:newznab": XML_NAMESPACE})
    channel = ET.SubElement(document, "channel")
    ET.SubElement(channel, "title").text = "NZB Search"
    ET.SubElement(channel, "description").text = "NZB Search results"
    ET.SubElement(
        channel, "newznab:response", offset=str(offset),
        total=str(len(results) if total is None else total),
    )
    for result in results:
        title, url = _xml_text(result["title"]), _xml_text(result["url"])
        size = str(result["size"])
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = title
        ET.SubElement(item, "guid", isPermaLink="false").text = url
        ET.SubElement(item, "link").text = url
        ET.SubElement(item, "size").text = size
        ET.SubElement(item, "enclosure", url=url, length=size, type="application/x-nzb")

        if published := result.get("published"):
            timestamp = datetime.fromisoformat(published)
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            ET.SubElement(item, "pubDate").text = format_datetime(
                timestamp.astimezone(timezone.utc), usegmt=True,
            )
        if category is not None:
            _append_attr(item, "category", str(category))
        _append_attr(item, "size", size)
        _append_attr(item, "sourceIndexerName", result["indexer"])
        if poster := result.get("poster"):
            _append_attr(item, "poster", poster)
        for field_name, attr_name in (("audioLanguages", "language"), ("subtitleLanguages", "subs")):
            for language in result.get(field_name, ()):
                _append_attr(item, attr_name, language)
    return _xml(document)
