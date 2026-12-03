import unittest
from xml.etree import ElementTree as ET

from nzb_search.newznab import (
    CAPS, XML_NAMESPACE, NewznabError, error_xml, parse_request, render_caps, rss,
)


NS = {"newznab": XML_NAMESPACE}


class NewznabTests(unittest.TestCase):
    def test_caps_and_connection_probe(self):
        caps = ET.fromstring(CAPS)
        self.assertEqual(parse_request("t=caps").kind, "caps")
        self.assertEqual(caps.find("limits").get("max"), "500")
        self.assertEqual(caps.find("searching/search").attrib, {"available": "yes", "supportedParams": "q"})
        self.assertEqual(
            set(caps.find("searching/movie-search").get("supportedParams").split(",")),
            {"q", "imdbid", "tmdbid", "year"},
        )
        self.assertEqual(
            set(caps.find("searching/tv-search").get("supportedParams").split(",")),
            {"q", "imdbid", "tmdbid", "tvdbid", "season", "ep", "year"},
        )

        probe = parse_request("t=search&limit=1&apikey=account-key")
        self.assertEqual((probe.kind, probe.limit, probe.key), ("probe", 1, "account-key"))
        self.assertIsNone(probe.query)
        self.assertNotIn("account-key", repr(probe))

    def test_caps_reports_only_supported_upstream_searches(self):
        caps = ET.fromstring(render_caps({
            "search": frozenset({"q"}),
            "movie": frozenset({"imdbid", "rid"}),
            "tvsearch": frozenset({"rid"}),
        }, maximum=30))
        self.assertEqual(caps.find("limits").attrib, {"max": "30", "default": "30"})
        self.assertEqual(caps.find("searching/search").attrib, {"available": "yes", "supportedParams": "q"})
        self.assertEqual(caps.find("searching/movie-search").attrib, {
            "available": "yes", "supportedParams": "imdbid",
        })
        self.assertEqual(caps.find("searching/tv-search").attrib, {"available": "no", "supportedParams": ""})

    def test_film_and_tv_requests_and_pagination(self):
        movie = parse_request(
            "t=movie&imdbid=tt0133093&tmdbid=00603&year=1999&extended=1&limit=1000&offset=2",
        )
        self.assertEqual(movie.kind, "movie")
        self.assertEqual(movie.ids, {"imdbid": "0133093", "tmdbid": "603"})
        self.assertEqual((movie.limit, movie.offset), (500, 2))
        self.assertEqual(movie.upstream_params, {
            "t": "movie", "imdbid": "tt0133093", "tmdbid": "00603", "year": "1999", "extended": "1",
        })

        series = parse_request("t=tvsearch&tmdbid=101&season=02&ep=07")
        self.assertEqual((series.kind, series.season, series.episode), ("series", "02", "07"))
        self.assertEqual((series.limit, series.offset, series.air_date), (50, 0, None))
        pack = parse_request("t=tvsearch&imdbid=1000000&season=2")
        self.assertEqual((pack.season, pack.episode), ("2", None))

    def test_native_title_and_tvdb_searches(self):
        general = parse_request("t=SEARCH&q=+B%C3%A4r+%26+Sohn+&cat=5000,5040&apikey=account-key&o=XML&limit=3")
        self.assertEqual((general.kind, general.query, general.limit), ("query", "Bär & Sohn", 3))
        self.assertEqual(general.upstream_params, {"t": "search", "q": "Bär & Sohn", "cat": "5000,5040"})
        self.assertEqual(parse_request("t=search&q=").kind, "probe")

        movie = parse_request("t=movie&q=Example+Film&year=2025")
        self.assertEqual((movie.kind, movie.query, movie.ids), ("movie", "Example Film", {}))

        series = parse_request("t=tvsearch&tvdbid=00123&q=Example+Series&season=02&ep=07")
        self.assertEqual((series.kind, series.query, series.ids), ("series", "Example Series", {"tvdbid": "123"}))
        self.assertEqual(series.upstream_params, {
            "t": "tvsearch", "tvdbid": "00123", "q": "Example Series", "season": "02", "ep": "07",
        })

    def test_daily_air_date_and_invalid_requests(self):
        series = parse_request("t=tvsearch&tmdbid=101&season=2024&ep=02%2F29")
        self.assertEqual((series.season, series.episode, series.air_date), ("2024", "02/29", "2024-02-29"))

        for query in (
            "t=search&q=%00opaque-value", "t=movie&imdbid=ttopaque-value",
            "t=movie&tmdbid=000", "t=movie", "t=movie&tmdbid=101&season=1",
            "t=tvsearch&tmdbid=101&season=2025&ep=02/29",
            "t=tvsearch&tmdbid=101&ep=7", "t=movie&tmdbid=101&limit=0",
            "t=movie&tmdbid=101&offset=10001", "t=caps&T=movie",
            "t=search&apikey=first&apikey=second", "t=caps&o=json",
            "t=search&q=Example&unknown=value", "t=movie&q=Example&year=20xx",
            "t=search&q=Example&cat=5000,bad", "t=search&q=Example&extended=2",
        ):
            with self.subTest(query=query), self.assertRaises(NewznabError) as raised:
                parse_request(query)
            self.assertNotIn("opaque-value", str(raised.exception))

    def test_feed_and_error_xml_escape_values(self):
        title = 'Example & Film <"Release">'
        url = "https://nzb.example/opaque.nzb?a=1&b=2"
        indexer = 'Indexer & "Partner"'
        body = rss([{
            "title": title, "url": url, "indexer": indexer, "size": 123,
            "published": "2025-01-02T03:04:05+00:00", "poster": "Poster <post@example.com>",
            "audioLanguages": ["English", "German"], "subtitleLanguages": ["German"],
        }], offset=3, total=9, category=2000)
        feed = ET.fromstring(body)
        self.assertEqual(feed.find("channel/newznab:response", NS).attrib, {"offset": "3", "total": "9"})
        item = feed.find("channel/item")
        self.assertEqual(item.findtext("title"), title)
        self.assertEqual(item.findtext("pubDate"), "Thu, 02 Jan 2025 03:04:05 GMT")
        self.assertEqual(item.find("enclosure").attrib, {
            "url": url, "length": "123", "type": "application/x-nzb",
        })
        attrs = [(node.get("name"), node.get("value")) for node in item.findall("newznab:attr", NS)]
        self.assertIn(("sourceIndexerName", indexer), attrs)
        self.assertIn(("poster", "Poster <post@example.com>"), attrs)
        self.assertIn(("category", "2000"), attrs)
        self.assertEqual([value for name, value in attrs if name == "language"], ["English", "German"])
        self.assertEqual([value for name, value in attrs if name == "subs"], ["German"])

        error = ET.fromstring(error_xml(100, 'Invalid & "expired" key'))
        self.assertEqual(error.attrib, {"code": "100", "description": 'Invalid & "expired" key'})
        empty = ET.fromstring(rss([])).find("channel/newznab:response", NS)
        self.assertEqual(empty.attrib, {"offset": "0", "total": "0"})
