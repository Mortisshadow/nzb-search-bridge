from __future__ import annotations

import logging
import re
import sqlite3
import time
from collections import OrderedDict, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore, Lock
from urllib.parse import urlsplit

from .config import Settings, key_digest
from .metadata import MetadataError, MetadataResolver
from .newznab import (
    MAX_LIMIT, SUPPORTED_SEARCH_PARAMS, NewznabError, NewznabRequest,
    error_xml, parse_request, render_caps, rss,
)
from .prowlarr import Page, Prowlarr, UpstreamError
from .search import Release, deduplicate_releases, merge_releases, plan_supplements
from .state import LimitReached, State


LOG = logging.getLogger("nzb-search")
GRAB_PATH = re.compile(r"/nzb/([A-Za-z0-9_-]{32})\.nzb")
PAGE_TTL = 300
MAX_SNAPSHOTS = 64
MAX_RESULTS = 1000
CAPS_TTL = 300


class RequestError(Exception):
    def __init__(self, status: int, code: int, message: str):
        self.status = status
        self.code = code
        self.message = message


class SearchService:
    def __init__(self, settings: Settings, prowlarr: Prowlarr, metadata: MetadataResolver):
        self.settings = settings
        self.prowlarr = prowlarr
        self.metadata = metadata
        self.state = State(settings.database, settings.timezone)
        self.workers = ThreadPoolExecutor(max_workers=settings.parallelism)
        self.capacity = BoundedSemaphore(settings.active_searches)
        self.lock = Lock()
        self.snapshots = OrderedDict()
        self.caps_lock = Lock()
        self.caps_expiry = 0.0
        self.indexer_caps: dict[int, tuple[dict[str, frozenset[str]], int | None]] = {}

    def close(self) -> None:
        self.workers.shutdown(cancel_futures=True)

    def capabilities(self) -> bytes:
        with self.caps_lock:
            if time.monotonic() >= self.caps_expiry:
                pending = {
                    self.workers.submit(self.prowlarr.capabilities, indexer): indexer
                    for indexer in self.settings.indexer_ids
                }
                done, outstanding = wait(pending, timeout=self.settings.timeout)
                known = {
                    indexer: self.indexer_caps[indexer] for indexer in self.settings.indexer_ids
                    if indexer in self.indexer_caps
                }
                for future in outstanding:
                    future.cancel()
                for future in done:
                    try:
                        known[pending[future]] = future.result()
                    except UpstreamError:
                        continue
                self.indexer_caps = known
                ttl = CAPS_TTL if len(known) == len(self.settings.indexer_ids) else 10
                self.caps_expiry = time.monotonic() + ttl

            supported = [caps for caps, _ in self.indexer_caps.values()]
            if not supported:
                raise RequestError(502, 900, "Indexer capabilities unavailable")
            common = {}
            for kind, allowed in SUPPORTED_SEARCH_PARAMS.items():
                fields = allowed.intersection(*(caps.get(kind, frozenset()) for caps in supported))
                if fields & {"q", "imdbid", "tmdbid", "tvdbid"}:
                    common[kind] = fields
            return render_caps(common)

    def search(self, request: NewznabRequest) -> bytes:
        person = self.settings.people.get(key_digest(request.key))
        if person is None:
            raise RequestError(401, 100, "Incorrect user credentials")
        if request.kind == "probe":
            return rss([])

        page_key = (person.name, tuple(sorted(request.upstream_params.items())))
        category = {"movie": 2000, "series": 5000}.get(request.kind)
        if request.offset:
            with self.lock:
                cached = self.snapshots.get(page_key)
            if cached is None or cached[0] <= time.monotonic():
                raise RequestError(400, 201, "Start with the first search page")
            return self.render_page(cached[1], request, category)

        if not self.capacity.acquire(blocking=False):
            raise RequestError(503, 900, "Search capacity reached")
        try:
            self.state.admit(person.name, person.daily_limit)
            results = self.collect(request)
            with self.lock:
                self.snapshots[page_key] = (time.monotonic() + PAGE_TTL, results)
                self.snapshots.move_to_end(page_key)
                if len(self.snapshots) > MAX_SNAPSHOTS:
                    self.snapshots.popitem(last=False)
            return self.render_page(results, request, category)
        finally:
            self.capacity.release()

    @staticmethod
    def render_page(results: list[dict], request: NewznabRequest, category: int | None) -> bytes:
        offset = request.offset
        return rss(
            results[offset:offset + request.limit], offset, len(results), category=category,
        )

    def collect(self, request: NewznabRequest) -> list[dict]:
        deadline = time.monotonic() + self.settings.search_timeout
        baseline = self._fetch_pages([request.upstream_params], deadline, request.limit, 1)
        if not baseline:
            raise RequestError(502, 900, "Indexers unavailable")
        native_by_url = {}
        for page in baseline:
            for release in page.releases:
                native_by_url.setdefault(release.download_url, release)
        native = list(native_by_url.values())
        if request.ids and self.settings.variants > 1:
            additional = self._supplements(request, native, deadline)
            # Keep distinct native NZB URLs even when the titles and sizes are identical.
            unique_releases = deduplicate_releases(native + additional)
            native.extend(
                release for release in unique_releases if release.download_url not in native_by_url
            )
        return self._render_results(native)

    def _supplements(self, request: NewznabRequest, native: list[Release], deadline: float) -> list[Release]:
        if time.monotonic() >= deadline:
            return []
        ids = dict(request.ids)
        if ids and "imdbid" not in ids:
            matching_imdb = set()
            for release in native:
                observed = {"tmdbid": release.tmdb_id, "tvdbid": release.tvdb_id}
                if release.imdb_id and all(observed[key] == value for key, value in ids.items()):
                    matching_imdb.add(release.imdb_id)
            if len(matching_imdb) == 1:
                ids["imdbid"] = matching_imdb.pop()
        try:
            media = self.metadata.resolve(
                request.kind, ids, request.season, request.episode, query=request.query,
            )
        except (MetadataError, ValueError):
            return []
        variants = plan_supplements(media, request.upstream_params)[:self.settings.variants - 1]
        if not variants:
            return []
        if category := request.upstream_params.get("cat"):
            variants = [dict(variant, cat=category) for variant in variants]
        pages = self._fetch_pages(variants, deadline, self.settings.page_size, self.settings.pages)
        return merge_releases(media, (page.releases for page in pages))

    def _fetch_pages(
        self, variants: list[dict[str, str]], deadline: float, limit: int, max_pages: int,
    ) -> list[Page]:
        tasks = deque(
            (indexer, variant, 0, 1)
            for variant in range(len(variants))
            for indexer in self.settings.indexer_ids
        )
        limits = {
            indexer: min(limit, self.indexer_caps.get(indexer, ({}, None))[1] or MAX_LIMIT)
            for indexer in self.settings.indexer_ids
        }
        active = {}
        pages = {}
        seen = {}
        failures = 0

        try:
            while tasks or active:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                while tasks and len(active) < self.settings.parallelism:
                    task = tasks.popleft()
                    indexer, variant, offset, _ = task
                    future = self.workers.submit(
                        self.prowlarr.search, indexer, variants[variant],
                        offset, limits[indexer],
                    )
                    active[future] = task
                done, _ = wait(active, timeout=remaining, return_when=FIRST_COMPLETED)
                for future in done:
                    indexer, variant, offset, page_number = active.pop(future)
                    try:
                        page = future.result()
                    except UpstreamError:
                        failures += 1
                        continue

                    pages[(variant, indexer, offset)] = page
                    keys = {(item.guid, item.download_url) for item in page.releases}
                    earlier = seen.setdefault((variant, indexer), set())
                    next_offset = offset + page.count
                    has_more = next_offset < page.total if page.total is not None else (
                        page.count >= limits[indexer]
                    )
                    if page_number < max_pages and page.count and keys - earlier and has_more:
                        # Finish paginating the higher-priority queries while
                        # their results can still make the search deadline.
                        tasks.appendleft((indexer, variant, next_offset, page_number + 1))
                    earlier.update(keys)
        finally:
            for future in active:
                future.cancel()

        if failures or tasks or active:
            LOG.info("Search completed with partial indexer responses")
        return [pages[key] for key in sorted(pages)]

    def _render_results(self, releases: list[Release]) -> list[dict]:
        releases = [
            item for item in releases
            if self.settings.prowlarr_key not in item.title
            and self.settings.prowlarr_key not in item.indexer
        ][:MAX_RESULTS]
        tokens = self.state.save_downloads(releases)
        results = []
        for item, token in zip(releases, tokens):
            result = {
                "title": item.title,
                "indexer": item.indexer,
                "size": item.size,
                "url": f"{self.settings.grab_url}/nzb/{token}.nzb",
            }
            if item.published and self.settings.prowlarr_key not in item.published:
                result["published"] = item.published
            if item.poster and self.settings.prowlarr_key not in item.poster:
                result["poster"] = item.poster
            for key, languages in (
                ("audioLanguages", item.audio_languages),
                ("subtitleLanguages", item.subtitle_languages),
            ):
                if languages:
                    result[key] = [
                        lang for lang in languages if self.settings.prowlarr_key not in lang
                    ]
            results.append(result)
        return results


class Server(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], service: SearchService):
        self.service = service
        self.connections = BoundedSemaphore(32)
        super().__init__(address, Handler)

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(10)
        return connection, address

    def process_request(self, request, client_address):
        if self.connections.acquire(blocking=False):
            try:
                super().process_request(request, client_address)
            except BaseException:
                self.connections.release()
                raise
        else:
            self.shutdown_request(request)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()

    def handle_error(self, request, client_address):
        LOG.warning("HTTP request failed")


class Handler(BaseHTTPRequestHandler):
    server: Server

    def log_message(self, format, *args):
        pass

    def send_data(
        self, status: int, data: bytes, content_type: str, retry_after: int | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if retry_after is not None:
            self.send_header("Retry-After", str(retry_after))
        self.end_headers()
        self.wfile.write(data)

    def error(self, status: int, code: int, message: str, retry_after: int | None = None) -> None:
        self.send_data(status, error_xml(code, message), "application/xml", retry_after)

    def do_GET(self):
        target = urlsplit(self.path)
        if target.path == "/healthz":
            self.send_data(200, b'{"ok":true}', "application/json")
            return
        if target.path in ("/", "/api"):
            self.newznab(target.query)
            return
        match = GRAB_PATH.fullmatch(target.path)
        if not match or target.query:
            self.error(404, 202, "Not found")
            return
        try:
            entry = self.server.service.state.download(match[1])
            if entry is None:
                self.error(404, 202, "Not found")
                return
            indexer, url = entry
            nzb = self.server.service.prowlarr.download(url, indexer)
        except UpstreamError:
            self.error(502, 900, "NZB unavailable")
            return
        except sqlite3.Error:
            self.error(503, 900, "Database unavailable")
            return
        self.send_data(200, nzb, "application/x-nzb")

    def newznab(self, query: str):
        try:
            request = parse_request(query)
            if request.kind == "caps":
                self.send_data(200, self.server.service.capabilities(), "application/xml")
                return
            data = self.server.service.search(request)
        except NewznabError as error:
            self.error(400, error.code, error.message)
        except RequestError as error:
            self.error(error.status, error.code, error.message)
        except LimitReached as error:
            self.error(429, 500, "Daily search limit reached", error.retry_after)
        except MetadataError:
            self.error(502, 900, "Search metadata unavailable")
        except ValueError:
            self.error(400, 201, "Invalid search parameters")
        except sqlite3.Error:
            self.error(503, 900, "Database unavailable")
        else:
            self.send_data(200, data, "application/rss+xml")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        settings = Settings.from_env()
        upstream = Prowlarr(
            settings.prowlarr_url, settings.prowlarr_key,
            timeout=settings.timeout, redirect_hosts=settings.redirect_hosts,
        )
        metadata = MetadataResolver(
            settings.metadata_url, tmdb_token=settings.tmdb_token, timeout=settings.metadata_timeout,
        )
        service = SearchService(settings, upstream, metadata)
    except (OSError, KeyError, ValueError, sqlite3.Error, UpstreamError):
        raise SystemExit("Invalid NZB Search configuration or database") from None

    try:
        with Server(("0.0.0.0", 8080), service) as server:
            LOG.info("NZB Search listening on port 8080")
            server.serve_forever()
    finally:
        service.close()


if __name__ == "__main__":
    main()
