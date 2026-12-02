import logging
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from nzb_search.config import Person, Settings, key_digest, load_people
from nzb_search.prowlarr import Page, UpstreamError
from nzb_search.search import Release, parse_media
from nzb_search.server import SearchService, Server
from nzb_search.state import LimitReached, State


EPISODE = "Example.Show.S02E07.1080p.WEB-DL-GROUP"
PACK = "Example.Show.S02.COMPLETE.1080p.WEB-DL-GROUP"
ALT = "Example.Show.S02E07.2160p.WEB-DL-OTHER"
FILM = "Example.Movie.2021.1080p.WEB-DL-GROUP"
SECRET = "never-publish-prowlarr-key"
LIMITED = "private-bridge-limited-test-key"
ADMIN = "private-bridge-unlimited-test-key"
NZB = b"""<nzb xmlns="http://www.newzbin.com/DTD/2003/nzb">
<file subject="Example.Show.S02E06.mkv"/><file subject="Example.Show.S02E07.mkv"/>
</nzb>"""
MOVIE_QUERY = {"t": "movie", "imdbid": "2000000"}
TV_QUERY = {"t": "tvsearch", "imdbid": "1000000", "season": "2", "ep": "7"}
RESPONSE = "{http://www.newznab.com/DTD/2010/feeds/attributes/}response"


class FixtureMetadata:
    def resolve(self, kind, ids, season, episode):
        return parse_media({
            "id": "tt" + ids["imdbid"],
            "imdbId": ids["imdbid"],
            "kind": kind,
            "titles": ["Example Movie" if kind == "movie" else "Example Show"],
            "year": 2021 if kind == "movie" else None,
            "season": season,
            "episode": episode,
        })


class FixtureProwlarr:
    def __init__(self):
        self.calls = []
        self.downloads = []
        self.fail_search = False

    def search(self, indexer_id, params, offset, limit):
        self.calls.append((indexer_id, params, offset))
        if self.fail_search:
            raise UpstreamError(f"http://prowlarr.local/api?apikey={SECRET}")
        if params["cat"] == "2000":
            releases, total = [FILM], 1
        elif params.get("q", "").endswith("S02E07"):
            releases = {0: [EPISODE], 1: [ALT]}[offset]
            total = 2 if indexer_id == 1 else 1
        elif params.get("q", "").endswith("S02") or (
            params.get("season") == "2" and "ep" not in params
        ):
            releases, total = [PACK], 1
        else:
            releases, total = [], 0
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
        self.settings = Settings(
            prowlarr_url="http://prowlarr.local",
            prowlarr_key=SECRET,
            indexer_ids=(1, 2),
            redirect_hosts=(),
            grab_url="http://localhost",
            database=Path(self.storage.name) / "quota.sqlite3",
            timezone=ZoneInfo("Europe/Berlin"),
            people={
                key_digest(LIMITED): Person("limited", 2),
                key_digest(ADMIN): Person("admin", None),
            },
            page_size=1,
        )
        self.start_gateway()
        self.addCleanup(self.stop_gateway)

    def start_gateway(self):
        self.gateway = SearchService(self.settings, self.upstream, FixtureMetadata())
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

    def request(self, path):
        try:
            with urlopen(self.url + path, timeout=5) as response:
                return response.status, response.read()
        except HTTPError as error:
            with error:
                return error.code, error.read()

    def newznab(self, query, key=LIMITED, **extra):
        params = {**query, **extra}
        if key is not None:
            params["apikey"] = key
        return self.request("/api?" + urlencode(params))

    def ledger(self):
        with sqlite3.connect(self.settings.database) as db:
            return dict(db.execute(
                "SELECT person, sum(charged) FROM operations GROUP BY person",
            ))

    def test_one_unit_each_for_film_and_episode_with_internal_pagination(self):
        self.assertEqual(self.newznab({"t": "caps"}, key=None)[0], 200)
        self.assertEqual(self.newznab({"t": "search", "limit": 1})[0], 200)
        self.assertEqual(self.ledger(), {})
        status, film = self.newznab(MOVIE_QUERY)
        self.assertEqual(status, 200)
        self.assertEqual(ET.fromstring(film).findtext("channel/item/title"), FILM)
        self.assertEqual(self.ledger(), {"limited": 1})

        status, body = self.newznab(TV_QUERY, limit=2)
        self.assertEqual(status, 200)
        channel = ET.fromstring(body).find("channel")
        self.assertEqual(channel.find(RESPONSE).attrib, {"offset": "0", "total": "3"})
        self.assertEqual({item.findtext("title") for item in channel.findall("item")}, {EPISODE, ALT})
        self.assertEqual(self.ledger(), {"limited": 2})
        self.assertTrue(any(offset == 1 for _, _, offset in self.upstream.calls))
        self.assertTrue(any(params.get("q", "").endswith("S02") for _, params, _ in self.upstream.calls))
        self.assertNotIn(SECRET.encode(), body)
        self.assertNotIn(LIMITED.encode(), body)
        self.assertNotIn(b"prowlarr.local", body)
        self.assertNotIn(b"apikey", body)

        calls = len(self.upstream.calls)
        status, body = self.newznab(TV_QUERY, limit=2, offset=2)
        self.assertEqual(status, 200)
        item = ET.fromstring(body).find("channel/item")
        self.assertEqual(item.findtext("title"), PACK)
        pack_url = urlsplit(item.find("enclosure").get("url"))
        self.assertEqual(self.request(pack_url.path), (200, NZB))
        self.assertEqual(self.newznab(TV_QUERY, key=ADMIN, offset=2)[0], 400)
        self.assertEqual(len(self.upstream.calls), calls)
        self.assertEqual(self.ledger(), {"limited": 2})
        self.assertEqual(self.newznab(TV_QUERY)[0], 429)
        self.assertEqual(self.newznab(TV_QUERY, key=ADMIN)[0], 200)
        self.assertEqual(self.newznab(MOVIE_QUERY, key=ADMIN)[0], 200)
        self.assertEqual(self.ledger(), {"limited": 2})

        self.stop_gateway()
        self.start_gateway()
        self.assertEqual(self.newznab(TV_QUERY)[0], 429)
        self.assertEqual(self.newznab(TV_QUERY, offset=2)[0], 400)
        self.assertEqual(self.request(pack_url.path), (200, NZB))

    def test_parallel_requests_cannot_overspend_and_repeats_are_new_searches(self):
        barrier = threading.Barrier(3)

        def find():
            barrier.wait(timeout=3)
            return self.newznab(TV_QUERY)[0]

        with ThreadPoolExecutor(max_workers=3) as pool:
            responses = [pool.submit(find) for _ in range(3)]
            self.assertEqual(sorted(job.result() for job in responses), [200, 200, 429])
        self.assertEqual(self.ledger(), {"limited": 2})

    def test_primary_episode_second_page_runs_before_other_variants(self):
        self.gateway.settings = replace(
            self.gateway.settings, indexer_ids=(1,), parallelism=1,
        )
        self.assertEqual(self.newznab(TV_QUERY)[0], 200)
        first, second = self.upstream.calls[:2]
        self.assertEqual(first[1]["q"], "Example Show S02E07")
        self.assertEqual(second, (first[0], first[1], 1))
        self.assertEqual(self.ledger(), {"limited": 1})

    def test_authorization_and_invalid_probes_do_not_start_searches(self):
        self.assertEqual(self.newznab(MOVIE_QUERY, key="wrong")[0], 401)
        self.assertEqual(self.newznab(MOVIE_QUERY, key=None)[0], 401)
        self.assertEqual(self.newznab({"t": "search", "limit": 1}, key="wrong")[0], 401)
        self.assertEqual(self.newznab({"t": "tvsearch", "imdbid": "1000000", "ep": 7})[0], 400)
        self.assertEqual(self.newznab(TV_QUERY, offset=1)[0], 400)
        self.assertEqual(self.upstream.calls, [])
        self.assertEqual(self.ledger(), {})

    def test_upstream_errors_are_sanitized_and_accepted_search_counts(self):
        self.upstream.fail_search = True
        status, body = self.newznab(TV_QUERY)
        self.assertEqual(status, 502)
        self.assertNotIn(SECRET.encode(), body)
        self.assertEqual(self.ledger(), {"limited": 1})

    def test_logs_omit_request_urls(self):
        with self.assertNoLogs("nzb-search", level=logging.INFO):
            self.assertEqual(self.request(f"/missing?apikey={LIMITED}")[0], 404)


class StateTests(unittest.TestCase):
    def test_berlin_midnight_after_dst_change_and_legacy_counts(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.sqlite3"
            tz = ZoneInfo("Europe/Berlin")
            state = State(path, tz)
            before = datetime(2026, 3, 29, 21, 59, tzinfo=timezone.utc)
            after = datetime(2026, 3, 29, 22, 0, tzinfo=timezone.utc)
            with sqlite3.connect(path) as db:
                db.execute(
                    "INSERT INTO operations VALUES (?, ?, ?, ?, ?)",
                    ("old-operation", "person", "old-media", "2026-03-29", 1),
                )
            with self.assertRaises(LimitReached) as caught:
                state.admit("person", 1, now=before)
            self.assertEqual(caught.exception.retry_after, 60)
            state = State(path, tz)
            state.admit("person", 1, now=after)
            with self.assertRaises(LimitReached):
                state.admit("person", 1, now=after)

    def test_example_config_uses_separate_keys_and_person_counters(self):
        people = load_people(Path(__file__).resolve().parents[1] / "people.example.json")
        self.assertEqual({person.name: person.daily_limit for person in people.values()}, {
            "admin": None, "person-b": 100,
        })
