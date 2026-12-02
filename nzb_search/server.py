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
from .newznab import CAPS, NewznabError, NewznabRequest, error_xml, parse_request, rss
from .prowlarr import Prowlarr, UpstreamError
from .search import Media, merge_releases, plan_queries
from .state import LimitReached, State


LOG = logging.getLogger("nzb-search")
GRAB_PATH = re.compile(r"/nzb/([A-Za-z0-9_-]{32})\.nzb")
PAGE_TTL = 300
MAX_SNAPSHOTS = 64
MAX_RESULTS = 1000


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

    def close(self) -> None:
        self.workers.shutdown(cancel_futures=True)

    def search(self, request: NewznabRequest) -> bytes:
        person = self.settings.people.get(key_digest(request.key))
        if person is None:
            raise RequestError(401, 100, "Incorrect user credentials")
        if request.kind == "probe":
            return rss([])

        page_key = (
            person.name, request.kind, tuple(sorted(request.ids.items())),
            request.air_date if request.air_date else (
                int(request.season) if request.season is not None else None,
                int(request.episode) if request.episode is not None else None,
            ),
        )
        category = 2000 if request.kind == "movie" else 5000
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
            media = self.metadata.resolve(
                request.kind, request.ids, request.season, request.episode,
            )
            results = self.collect(media)
            with self.lock:
                self.snapshots[page_key] = (time.monotonic() + PAGE_TTL, results)
                self.snapshots.move_to_end(page_key)
                if len(self.snapshots) > MAX_SNAPSHOTS:
                    self.snapshots.popitem(last=False)
            return self.render_page(results, request, category)
        finally:
            self.capacity.release()

    @staticmethod
    def render_page(results: list[dict], request: NewznabRequest, category: int) -> bytes:
        offset = request.offset
        return rss(
            results[offset:offset + request.limit], offset, len(results), category=category,
        )

    def collect(self, media: Media) -> list[dict]:
        variants = plan_queries(media)[:self.settings.variants]
        if not variants:
            raise RequestError(502, 900, "Search metadata unavailable")
        tasks = deque(
            (indexer, variant, 0, 1)
            for variant in range(len(variants))
            for indexer in self.settings.indexer_ids
        )
        deadline = time.monotonic() + self.settings.search_timeout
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
                        offset, self.settings.page_size,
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

                    pages[(variant, indexer, offset)] = page.releases
                    keys = {(item.guid, item.download_url) for item in page.releases}
                    earlier = seen.setdefault((variant, indexer), set())
                    next_offset = offset + page.count
                    has_more = next_offset < page.total if page.total is not None else (
                        page.count >= self.settings.page_size
                    )
                    if page_number < self.settings.pages and page.count and keys - earlier and has_more:
                        # Finish paginating the higher-priority queries while
                        # their results can still make the search deadline.
                        tasks.appendleft((indexer, variant, next_offset, page_number + 1))
                    earlier.update(keys)
        finally:
            for future in active:
                future.cancel()

        if not pages:
            raise RequestError(502, 900, "Indexers unavailable")
        partial = bool(failures or tasks or active)
        if partial:
            LOG.info("Search completed with partial indexer responses")
        releases = merge_releases(media, (pages[key] for key in sorted(pages)))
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
                self.send_data(200, CAPS, "application/xml")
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
