import json
import logging
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4
from zoneinfo import ZoneInfo

from nzb_search.config import Person, Settings
from nzb_search.prowlarr import Page, UpstreamError
from nzb_search.search import Release
from nzb_search.server import SearchService, Server
from nzb_search.state import LimitReached, State


EPISODE = "Example.Show.S02E07.1080p.WEB-DL-GROUP"
PACK = "Example.Show.S02.COMPLETE.1080p.WEB-DL-GROUP"
ALT = "Example.Show.S02E07.2160p.WEB-DL-OTHER"
SECRET = "never-publish-prowlarr-key"
SEARCH_TOKEN = "private-bridge-authentication-token"
NZB = b"""<nzb xmlns="http://www.newzbin.com/DTD/2003/nzb">
<file subject="Example.Show.S02E06.mkv"/><file subject="Example.Show.S02E07.mkv"/>
</nzb>"""
MEDIA = {
    "id": "tt1000000:2:7",
    "kind": "series",
    "titles": ["Example Show"],
    "season": 2,
    "episode": 7,
}


class FixtureProwlarr:
    def __init__(self):
        self.calls = []
        self.downloads = []
        self.fail_search = False

    def search(self, indexer_id, params, offset, limit):
        self.calls.append((indexer_id, params, offset))
        if self.fail_search:
            raise UpstreamError(f"http://prowlarr.local/api?apikey={SECRET}")
        if params.get("q", "").endswith("S02E07"):
            releases = {0: [EPISODE], 1: [ALT]}[offset]
            total = 2 if indexer_id == 1 else 1
        elif params.get("q", "").endswith("S02") or params.get("season") == "2" and "ep" not in params:
            releases = [PACK]
            total = 1
        else:
            releases = []
            total = 0
        return Page([
            Release(
                indexer_id, f"Indexer {indexer_id}", title,
                f"http://prowlarr.local/{indexer_id}/download?apikey={SECRET}&link={title}",
                title, 1234,
            ) for title in releases
        ], total, len(releases))

    def download(self, url, indexer_id):
        self.downloads.append((indexer_id, url))
        return NZB


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.storage = tempfile.TemporaryDirectory()
        self.addCleanup(self.storage.cleanup)
        self.upstream = FixtureProwlarr()
        limited = Person("limited", 1)
        self.settings = Settings(
            prowlarr_url="http://prowlarr.local",
            prowlarr_key=SECRET,
            indexer_ids=(1, 2),
            redirect_hosts=(),
            search_token=SEARCH_TOKEN,
            grab_url="http://localhost",
            database=Path(self.storage.name) / "quota.sqlite3",
            timezone=ZoneInfo("Europe/Berlin"),
            people={"phone": limited, "tv": limited, "admin": Person("admin", None)},
            page_size=1,
        )
        self.start_gateway()
        self.addCleanup(self.stop_gateway)

    def start_gateway(self):
        self.gateway = SearchService(self.settings, self.upstream)
        self.server = Server(("127.0.0.1", 0), self.gateway)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.gateway.settings = replace(self.settings, grab_url=self.url)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()

    def stop_gateway(self):
        self.server.shutdown()
        self.worker.join(timeout=3)
        self.server.server_close()
        self.gateway.close()

    def request(self, path, body=None, token=SEARCH_TOKEN):
        data = json.dumps(body).encode() if body is not None else None
        request = Request(self.url + path, data=data, headers={"Authorization": f"Bearer {token}"})
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, response.read()
        except HTTPError as error:
            with error:
                return error.code, error.read()

    def search(self, account="phone", operation=None, media=None, **options):
        return self.request("/v1/search", {
            "person": account,
            "operation": str(operation or uuid4()),
            "media": MEDIA if media is None else media,
        }, **options)

    def test_episode_pack_pagination_download_and_quota_after_restart(self):
        operation = uuid4()
        status, body = self.search(operation=operation)
        self.assertEqual(status, 200)
        results = json.loads(body)["results"]
        self.assertEqual({item["title"] for item in results}, {EPISODE, PACK, ALT})
        self.assertEqual(len(results), 3)
        self.assertTrue(any(offset == 1 for _, _, offset in self.upstream.calls))
        self.assertTrue(any(params.get("q", "").endswith("S02") for _, params, _ in self.upstream.calls))
        self.assertNotIn(SECRET.encode(), body)
        self.assertNotIn(b"prowlarr.local", body)
        self.assertNotIn(b"apikey", body)
        pack_url = next(item["url"] for item in results if item["title"] == PACK)
        path = pack_url.removeprefix(self.url)
        self.assertEqual(self.request(path), (200, NZB))
        self.assertEqual(self.request("/?t=caps")[0], 200)
        self.assertEqual(self.request("/api?t=search")[0], 200)
        self.assertEqual(self.request("/healthz")[0], 200)
        self.assertEqual(self.search("tv", operation=operation)[0], 200)
        self.assertEqual(self.search("tv")[0], 429)
        self.stop_gateway()
        self.start_gateway()
        self.assertEqual(self.search("tv", operation=operation)[0], 200)
        self.assertEqual(self.search()[0], 429)
        self.assertEqual(self.request(path), (200, NZB))

    def test_parallel_requests_share_person_limit_and_idempotency(self):
        operation = uuid4()
        barrier = threading.Barrier(3)

        def find(account, operation_id):
            barrier.wait(timeout=3)
            return self.search(account, operation=operation_id)[0]

        with ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(find, "tv", operation)
            second = pool.submit(find, "phone", operation)
            third = pool.submit(find, "phone", uuid4())
            statuses = sorted([first.result(), second.result(), third.result()])
        self.assertIn(statuses, ([200, 200, 429], [200, 429, 429]))
        self.assertEqual(self.search("tv")[0], 429)
        self.assertEqual(self.search("admin")[0], 200)
        self.assertEqual(self.search("admin")[0], 200)

    def test_authorization_and_conflicting_replay(self):
        self.assertEqual(self.search(token="wrong")[0], 401)
        self.assertEqual(self.search("unknown")[0], 403)
        self.assertEqual(self.upstream.calls, [])
        operation = uuid4()
        self.assertEqual(self.search(operation=operation)[0], 200)
        self.assertEqual(self.search("admin", operation=operation)[0], 409)
        changed = {**MEDIA, "episode": 8}
        self.assertEqual(self.search(operation=operation, media=changed)[0], 409)

    def test_upstream_errors_are_sanitized_and_admitted_search_counts(self):
        self.upstream.fail_search = True
        status, body = self.search()
        self.assertEqual(status, 502)
        self.assertNotIn(SECRET.encode(), body)
        self.assertEqual(self.search()[0], 429)

    def test_logs_omit_request_urls(self):
        with self.assertNoLogs("nzb-search", level=logging.INFO):
            self.assertEqual(self.request(f"/missing?apikey={SECRET}")[0], 404)


class StateTests(unittest.TestCase):
    def test_berlin_midnight_after_dst_change_and_idempotency(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.sqlite3"
            tz = ZoneInfo("Europe/Berlin")
            state = State(path, tz)
            before = datetime(2026, 3, 29, 21, 59, tzinfo=timezone.utc)
            after = datetime(2026, 3, 29, 22, 0, tzinfo=timezone.utc)
            state.admit("person", "first", "media", 1, now=before)
            with self.assertRaises(LimitReached):
                state.admit("person", "second", "media", 1, now=before)
            state = State(path, tz)
            state.admit("person", "first", "media", 1, now=after)
            state.admit("person", "second", "media", 1, now=after)
            with self.assertRaises(LimitReached):
                state.admit("person", "third", "media", 1, now=after)
