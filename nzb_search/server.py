from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import sqlite3
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore, Lock
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from .config import Settings
from .prowlarr import Prowlarr, UpstreamError
from .search import Media, merge_releases, parse_media, plan_queries
from .state import LimitReached, OperationConflict, State


LOG = logging.getLogger("nzb-search")
MAX_BODY = 16_384
GRAB_PATH = re.compile(r"/nzb/([A-Za-z0-9_-]{32})\.nzb")
CAPS = b"""<?xml version="1.0" encoding="UTF-8"?>
<caps>
  <server title="NZB Search"/>
  <limits max="50" default="50"/>
  <searching>
    <search available="yes" supportedParams="q"/>
    <movie-search available="yes" supportedParams="q,imdbid"/>
    <tv-search available="yes" supportedParams="q,imdbid,season,ep"/>
  </searching>
  <categories><category id="2000" name="Movies"/><category id="5000" name="TV"/></categories>
</caps>"""
EMPTY_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/">
  <channel><title>NZB Search</title><newznab:response offset="0" total="0"/></channel>
</rss>"""


class RequestError(Exception):
    def __init__(self, status: int, code: str):
        self.status = status
        self.code = code


class SearchService:
    def __init__(self, settings: Settings, prowlarr: Prowlarr):
        self.settings = settings
        self.prowlarr = prowlarr
        self.state = State(settings.database, settings.timezone)
        self.workers = ThreadPoolExecutor(max_workers=settings.parallelism)
        self.capacity = BoundedSemaphore(settings.active_searches)
        self.lock = Lock()
        self.inflight: dict[str, tuple[str, str, Future]] = {}

    def close(self) -> None:
        self.workers.shutdown(cancel_futures=True)

    def search(self, body: object) -> dict:
        if not isinstance(body, dict):
            raise RequestError(400, "invalid_search")
        try:
            account = body["person"]
            if not isinstance(account, str):
                raise ValueError
            operation = str(UUID(body["operation"]))
            media = parse_media(body["media"])
        except (KeyError, TypeError, ValueError, AttributeError):
            raise RequestError(400, "invalid_search") from None
        person = self.settings.people.get(account)
        if person is None:
            raise RequestError(403, "unknown_account")
        if not plan_queries(media):
            raise RequestError(400, "insufficient_search_metadata")

        payload = json.dumps(asdict(media), sort_keys=True, ensure_ascii=True)
        fingerprint = hashlib.sha256(payload.encode()).hexdigest()
        with self.lock:
            pending = self.inflight.get(operation)
            if pending:
                pending_person, pending_media, future = pending
                if (person.name, fingerprint) != (pending_person, pending_media):
                    raise RequestError(409, "operation_conflict")
            else:
                if not self.capacity.acquire(blocking=False):
                    raise RequestError(503, "search_capacity")
                future = Future()
                self.inflight[operation] = (person.name, fingerprint, future)

        if pending:
            return future.result()
        try:
            self.state.admit(person.name, operation, fingerprint, person.daily_limit)
            result = self.collect(media)
            future.set_result(result)
            return result
        except BaseException as error:
            future.set_exception(error)
            raise
        finally:
            with self.lock:
                self.inflight.pop(operation)
                self.capacity.release()

    def collect(self, media: Media) -> dict:
        variants = plan_queries(media)[:self.settings.variants]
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
                        tasks.append((indexer, variant, next_offset, page_number + 1))
                    earlier.update(keys)
        finally:
            for future in active:
                future.cancel()

        if not pages:
            raise RequestError(502, "indexers_unavailable")
        partial = bool(failures or tasks or active)
        if partial:
            LOG.info("Search completed with partial indexer responses")
        releases = merge_releases(media, (pages[key] for key in sorted(pages)))
        releases = [
            item for item in releases
            if self.settings.prowlarr_key not in item.title
            and self.settings.prowlarr_key not in item.indexer
        ]
        tokens = self.state.save_downloads(releases)
        results = []
        for item, token in zip(releases, tokens):
            result = {
                "title": item.title,
                "indexer": item.indexer,
                "size": item.size,
                "url": f"{self.settings.grab_url}/nzb/{token}.nzb",
            }
            if item.age_hours is not None:
                result["ageHours"] = item.age_hours
            for key, languages in (
                ("audioLanguages", item.audio_languages),
                ("subtitleLanguages", item.subtitle_languages),
            ):
                if languages:
                    result[key] = [
                        lang for lang in languages if self.settings.prowlarr_key not in lang
                    ]
            results.append(result)
        return {"results": results, "partial": partial}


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

    def send_data(self, status: int, data: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, status: int, data: dict) -> None:
        self.send_data(status, json.dumps(data).encode(), "application/json")

    def error(self, status: int, code: str) -> None:
        self.send_json(status, {"error": {"message": code}})

    def do_GET(self):
        target = urlsplit(self.path)
        if target.path == "/healthz":
            self.send_json(200, {"ok": True})
            return
        if target.path in ("/", "/api"):
            query_type = parse_qs(target.query).get("t", [None])[0]
            if query_type == "caps":
                self.send_data(200, CAPS, "application/xml")
                return
            if query_type in ("search", "movie", "tvsearch"):
                self.send_data(200, EMPTY_RSS, "application/rss+xml")
                return
        match = GRAB_PATH.fullmatch(target.path)
        if not match or target.query:
            self.error(404, "not_found")
            return
        try:
            entry = self.server.service.state.download(match[1])
            if entry is None:
                self.error(404, "not_found")
                return
            indexer, url = entry
            nzb = self.server.service.prowlarr.download(url, indexer)
        except UpstreamError:
            self.error(502, "nzb_unavailable")
            return
        except sqlite3.Error:
            self.error(503, "database_unavailable")
            return
        self.send_data(200, nzb, "application/x-nzb")

    def do_POST(self):
        if self.path != "/v1/search":
            self.error(404, "not_found")
            return
        token = self.server.service.settings.search_token
        if not hmac.compare_digest(
            self.headers.get("Authorization", "").encode(), f"Bearer {token}".encode()
        ):
            self.error(401, "unauthorized")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                raise ValueError
            body = json.loads(self.rfile.read(length))
            result = self.server.service.search(body)
        except (ValueError, RecursionError):
            self.error(400, "invalid_search")
        except RequestError as error:
            self.error(error.status, error.code)
        except LimitReached:
            self.error(429, "daily_limit")
        except OperationConflict:
            self.error(409, "operation_conflict")
        except sqlite3.Error:
            self.error(503, "database_unavailable")
        else:
            self.send_json(200, result)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        settings = Settings.from_env()
        upstream = Prowlarr(
            settings.prowlarr_url, settings.prowlarr_key,
            timeout=settings.timeout, redirect_hosts=settings.redirect_hosts,
        )
        service = SearchService(settings, upstream)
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
