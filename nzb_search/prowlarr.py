"""Small, credential-safe adapter for Prowlarr's per-indexer Newznab API."""

from __future__ import annotations

import gzip
import http.client
import io
import math
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from .search import Release

_MAX_FEED_BYTES = 4 * 1024 * 1024
_MAX_CAPS_BYTES = 256 * 1024
_MAX_NZB_BYTES = 16 * 1024 * 1024
_MAX_COMPRESSED_BYTES = 8 * 1024 * 1024
_NZB_ROOT = "{http://www.newzbin.com/DTD/2003/nzb}nzb"
_CAP_SEARCH_TYPES = {"search": "search", "movie-search": "movie", "tv-search": "tvsearch"}
_CAP_PARAMETER = re.compile(r"[a-z][a-z0-9_]{0,31}")


class UpstreamError(Exception):
    """An upstream failure with no credential or response data attached."""

    def __init__(self, message: str = "Prowlarr request failed") -> None:
        super().__init__(message)


class _CapsTreeBuilder(ET.TreeBuilder):
    def doctype(self, _name: str, _pubid: str | None, _system: str | None) -> None:
        raise UpstreamError("Invalid Prowlarr capabilities")


@dataclass(frozen=True)
class Page:
    releases: list[Release]
    total: int | None
    count: int


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Restrict redirects to Prowlarr or explicitly configured download hosts."""

    def __init__(self, allowed_origins: set[tuple[str, str, int]], api_key: str) -> None:
        super().__init__()
        self._allowed_origins = allowed_origins
        self._api_key = api_key

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str,
                         headers: Any, newurl: str) -> Any:
        old = urllib.parse.urlsplit(req.full_url)
        new = urllib.parse.urlsplit(urllib.parse.urljoin(req.full_url, newurl))
        if not _valid_http_url(new):
            raise UpstreamError()
        new_origin = _origin(new)
        if new_origin not in self._allowed_origins:
            raise UpstreamError()
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is None:
            raise UpstreamError()
        if _origin(old) != new_origin:
            # The indexer's download URL can carry its own key or signature.
            if self._api_key in urllib.parse.unquote(redirected.full_url):
                raise UpstreamError()
            safe_headers = {
                name: value for name, value in redirected.headers.items()
                if name.lower() not in {"authorization", "cookie", "x-api-key"}
            }
            redirected = urllib.request.Request(redirected.full_url, headers=safe_headers)
        return redirected


def _valid_http_url(parts: urllib.parse.SplitResult) -> bool:
    return (
        parts.scheme in ("http", "https") and bool(parts.hostname)
        and parts.username is None and parts.password is None
    )


def _origin(parts: urllib.parse.SplitResult) -> tuple[str, str, int]:
    scheme = parts.scheme.lower()
    return scheme, (parts.hostname or "").lower(), parts.port or (443 if scheme == "https" else 80)


def _safe_int(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number >= 0 else None


def _text(parent: ET.Element, name: str) -> str | None:
    node = parent.find(name)
    if node is None or node.text is None:
        return None
    value = node.text.strip()
    return value or None


def _date_hours(value: str | None) -> tuple[int | None, str | None]:
    if not value:
        return None, None
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        published = dt.astimezone(timezone.utc).isoformat()
        age = max(0, math.ceil((datetime.now(timezone.utc) - dt).total_seconds() / 3600))
        return age, published
    except (TypeError, ValueError, OverflowError):
        return None, None


class Prowlarr:
    def __init__(self, base_url: str, api_key: str, timeout: float = 15.0,
                 redirect_hosts: tuple[str, ...] = ()) -> None:
        parsed = urllib.parse.urlsplit(base_url.strip())
        if not _valid_http_url(parsed) or parsed.query or parsed.fragment:
            raise ValueError("Invalid Prowlarr base URL")
        if not api_key or not api_key.strip():
            raise ValueError("Prowlarr API key is required")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self._base = base_url.strip().rstrip("/")
        self._api_key = api_key.strip()
        self._timeout = timeout
        self._origin = _origin(parsed)
        self._allowed_origins = {self._origin}
        for host in redirect_hosts:
            parsed_host = urllib.parse.urlsplit(host if "://" in host else f"https://{host}")
            if (
                not _valid_http_url(parsed_host) or parsed_host.path not in ("", "/")
                or parsed_host.query or parsed_host.fragment
            ):
                raise ValueError("Invalid redirect host")
            self._allowed_origins.add(_origin(parsed_host))

    def _open(self, url: str, *, headers: dict[str, str] | None = None,
              max_bytes: int, allow_external_redirects: bool = False) -> bytes:
        allowed = self._allowed_origins if allow_external_redirects else {self._origin}
        opener = urllib.request.build_opener(_SafeRedirectHandler(allowed, self._api_key))
        request = urllib.request.Request(url, headers=headers or {})
        try:
            with opener.open(request, timeout=self._timeout) as response:
                final = urllib.parse.urlsplit(response.geturl())
                if _origin(final) not in self._allowed_origins or not _valid_http_url(final):
                    raise UpstreamError()
                declared = _safe_int(response.headers.get("Content-Length"))
                if declared is not None and declared > max_bytes:
                    raise UpstreamError("Prowlarr response is too large")
                data = response.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise UpstreamError("Prowlarr response is too large")
                return data
        except UpstreamError:
            raise
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):
            raise UpstreamError() from None

    def capabilities(self, indexer_id: int) -> tuple[dict[str, frozenset[str]], int | None]:
        """Return the supported search parameters and advertised page limit."""
        if not isinstance(indexer_id, int) or indexer_id <= 0:
            raise ValueError("indexer_id must be a positive integer")
        body = self._open(
            f"{self._base}/{indexer_id}/api?t=caps",
            headers={"Accept": "application/xml", "X-Api-Key": self._api_key},
            max_bytes=_MAX_CAPS_BYTES,
        )
        try:
            root = ET.fromstring(body, parser=ET.XMLParser(target=_CapsTreeBuilder()))
        except (ET.ParseError, LookupError, ValueError):
            raise UpstreamError("Invalid Prowlarr capabilities") from None
        if root.tag.rsplit("}", 1)[-1] != "caps":
            raise UpstreamError("Invalid Prowlarr capabilities")

        limits = root.find("{*}limits")
        max_results = _safe_int(limits.get("max")) if limits is not None else None
        searching = root.find("{*}searching")
        searches = {}
        if searching is not None:
            for tag, search_type in _CAP_SEARCH_TYPES.items():
                node = searching.find(f"{{*}}{tag}")
                if node is None or node.get("available", "").strip().lower() != "yes":
                    continue
                params = (param.strip() for param in node.get("supportedParams", "").lower().split(","))
                searches[search_type] = frozenset(
                    param for param in params if _CAP_PARAMETER.fullmatch(param)
                )
        return searches, max_results or None

    def search(self, indexer_id: int, params: dict[str, str], offset: int,
               limit: int) -> Page:
        if not isinstance(indexer_id, int) or indexer_id <= 0:
            raise ValueError("indexer_id must be a positive integer")
        if offset < 0 or limit <= 0:
            raise ValueError("offset must be nonnegative and limit positive")
        query = {str(k): str(v) for k, v in params.items()}
        query.update({"offset": str(offset), "limit": str(limit)})
        url = f"{self._base}/{indexer_id}/api?{urllib.parse.urlencode(query)}"
        body = self._open(
            url,
            headers={
                "Accept": "application/rss+xml, application/xml",
                "X-Api-Key": self._api_key,
            },
            max_bytes=_MAX_FEED_BYTES,
        )
        try:
            if re.search(rb"<!ENTITY\s", body, re.IGNORECASE):
                raise UpstreamError("Invalid Prowlarr feed")
            root = ET.fromstring(body)
        except ET.ParseError:
            raise UpstreamError("Invalid Prowlarr feed") from None
        channel = root.find("channel")
        if channel is None and root.tag.lower().endswith("channel"):
            channel = root
        if channel is None:
            raise UpstreamError("Invalid Prowlarr feed")

        total = None
        for node in channel.iter():
            if node.tag.rsplit("}", 1)[-1].lower() in {"response", "meta"}:
                total = _safe_int(node.attrib.get("total"))
                if total is not None:
                    break
            if node.tag.rsplit("}", 1)[-1].lower() in {"total", "totalresults"}:
                total = _safe_int(node.text)
                if total is not None:
                    break
        releases: list[Release] = []
        items = [n for n in list(channel) if n.tag.rsplit("}", 1)[-1].lower() == "item"]
        for item in items:
            title = _text(item, "title") or ""
            guid = _text(item, "guid") or ""
            enclosure = item.find("enclosure")
            if enclosure is not None and "bittorrent" in enclosure.get("type", "").lower():
                continue
            links = [_text(item, "link"), enclosure.get("url") if enclosure is not None else None, guid]
            download_url = next(
                (normalized for link in links if link
                 and (normalized := self._normalize_download_url(link, indexer_id))),
                None,
            )
            if not download_url:
                continue
            size = _safe_int(_text(item, "size"))
            if size is None and enclosure is not None:
                size = _safe_int(enclosure.get("length"))
            age_hours, published = _date_hours(_text(item, "pubDate"))
            poster = None
            audio_languages = []
            subtitle_languages = []
            release_ids = {}
            for child in item.iter():
                local = child.tag.rsplit("}", 1)[-1].lower()
                if local == "attr":
                    name = child.attrib.get("name", "").lower()
                    value = child.attrib.get("value")
                    if name in {"size", "filesize"}:
                        attr_size = _safe_int(value)
                        if attr_size is not None:
                            size = attr_size
                    elif name == "poster":
                        poster = value
                    elif name in {"imdb", "imdbid", "tmdbid", "tvdbid"} and value:
                        release_ids[name] = value
                    elif name in {"language", "subs"} and value:
                        languages = audio_languages if name == "language" else subtitle_languages
                        languages.extend(part.strip() for part in value.split(",") if part.strip())
            if not title:
                continue
            releases.append(Release(
                indexer_id=indexer_id,
                indexer=_text(item, "prowlarrindexer") or _text(item, "indexer") or f"Prowlarr {indexer_id}",
                guid=guid,
                download_url=download_url,
                title=title,
                size=size or 0,
                age_hours=age_hours,
                published=published,
                poster=poster,
                audio_languages=tuple(dict.fromkeys(audio_languages)),
                subtitle_languages=tuple(dict.fromkeys(subtitle_languages)),
                imdb_id=release_ids.get("imdbid", release_ids.get("imdb")),
                tmdb_id=release_ids.get("tmdbid"),
                tvdb_id=release_ids.get("tvdbid"),
            ))
        return Page(releases=releases, total=total, count=len(items))

    def _normalize_download_url(self, value: str, indexer_id: int) -> str | None:
        if not value or len(value) > 8192:
            return None
        try:
            candidate = urllib.parse.urlsplit(urllib.parse.urljoin(self._base + "/", value))
            if not _valid_http_url(candidate) or _origin(candidate) != self._origin:
                return None
        except ValueError:
            return None
        path = re.sub(r"/{2,}", "/", candidate.path)
        allowed = {
            f"/{indexer_id}/download",
            f"/api/v1/indexer/{indexer_id}/download",
        }
        base_path = urllib.parse.urlsplit(self._base).path.rstrip("/")
        if base_path:
            allowed |= {base_path + p for p in tuple(allowed)}
        if path not in allowed or candidate.fragment:
            return None
        query = urllib.parse.parse_qsl(candidate.query, keep_blank_values=True)
        query = [(key, val) for key, val in query if key.lower() != "apikey"]
        return urllib.parse.urlunsplit((
            candidate.scheme, candidate.netloc, path, urllib.parse.urlencode(query), "",
        ))

    def download(self, download_url: str, indexer_id: int) -> bytes:
        normalized = self._normalize_download_url(download_url, indexer_id)
        if normalized is None:
            raise UpstreamError("Invalid Prowlarr download URL")
        raw = self._open(
            normalized,
            headers={
                "Accept": "application/x-nzb, application/xml, application/gzip",
                "X-Api-Key": self._api_key,
            },
            max_bytes=_MAX_COMPRESSED_BYTES,
            allow_external_redirects=True,
        )
        if raw.startswith(b"\x1f\x8b"):
            try:
                with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                    data = stream.read(_MAX_NZB_BYTES + 1)
            except (OSError, EOFError):
                raise UpstreamError("Invalid NZB payload") from None
            if len(data) > _MAX_NZB_BYTES:
                raise UpstreamError("NZB payload is too large")
        else:
            data = raw
        if len(data) > _MAX_NZB_BYTES:
            raise UpstreamError("NZB payload is too large")
        try:
            if self._api_key.encode() in data or re.search(rb"<!ENTITY\s", data, re.IGNORECASE):
                raise UpstreamError("Invalid NZB payload")
            root = ET.fromstring(data)
        except ET.ParseError:
            raise UpstreamError("Invalid NZB payload") from None
        if root.tag != _NZB_ROOT and root.tag.rsplit("}", 1)[-1].lower() != "nzb":
            raise UpstreamError("Invalid NZB payload")
        return data
