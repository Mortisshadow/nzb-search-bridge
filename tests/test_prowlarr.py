import http.server
import threading
import unittest

from nzb_search.prowlarr import Prowlarr, UpstreamError


class ProwlarrTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server_state = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                state = type(self).state
                state["paths"].append(self.path)
                state["keys"].append(self.headers.get("X-Api-Key"))
                if state["redirect"] and "/download?" in self.path:
                    self.send_response(302)
                    self.send_header("Location", state["redirect"])
                    self.end_headers()
                    return
                self.send_response(state["status"])
                self.send_header("Content-Length", str(len(state["body"])))
                self.end_headers()
                self.wfile.write(state["body"])

            def log_message(self, *_args):
                pass

        Handler.state = cls.server_state
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}/base"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join(timeout=2)
        cls.server.server_close()

    def setUp(self):
        self.server_state.update(paths=[], keys=[], redirect=None, body=b"", status=200)

    def test_capabilities_uses_indexer_api_credentials_and_reports_supported_searches(self):
        self.server_state["body"] = b'''<caps xmlns="urn:newznab">
          <limits default="25" max="100"/>
          <searching>
            <search available="yes" supportedParams="Q,q"/>
            <movie-search available="yes" supportedParams=" q, IMDBID, spaced token, "/>
            <tv-search available="no" supportedParams="q,season,ep"/>
            <music-search available="yes" supportedParams="q"/>
          </searching>
          <categories><tv-search available="yes" supportedParams="tvdbid"/></categories>
        </caps>'''
        client = Prowlarr(self.base_url, "secret", timeout=2)
        searches, max_results = client.capabilities(12)
        self.assertEqual(searches, {"search": frozenset({"q"}), "movie": frozenset({"q", "imdbid"})})
        self.assertEqual(max_results, 100)
        self.assertEqual(self.server_state["paths"], ["/base/12/api?t=caps"])
        self.assertEqual(self.server_state["keys"], ["secret"])

    def test_capabilities_maps_tv_search_without_positive_page_limit(self):
        self.server_state["body"] = b'''<caps><limits default="25" max="0"/>
          <searching><tv-search available="yes" supportedParams="TVDBID,season,ep"/></searching>
        </caps>'''
        client = Prowlarr(self.base_url, "secret", timeout=2)
        self.assertEqual(client.capabilities(12), ({"tvsearch": frozenset({"tvdbid", "season", "ep"})}, None))

    def test_invalid_capabilities_are_sanitized(self):
        client = Prowlarr(self.base_url, "secret", timeout=2)
        bodies = (
            b'<error description="secret"/>',
            b'<caps>secret',
            b'<?xml version="1.0" encoding="secret"?><caps/>',
            '<!DOCTYPE caps SYSTEM "secret"><caps/>'.encode("utf-16"),
        )
        for body in bodies:
            with self.subTest(body=body):
                self.server_state["body"] = body
                with self.assertRaisesRegex(UpstreamError, "^Invalid Prowlarr capabilities$"):
                    client.capabilities(12)

    def test_search_uses_indexer_api_credentials_and_returns_page_count(self):
        self.server_state["body"] = b'''<rss xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/">
          <channel><newznab:response total="9"/><item>
            <title>Example 2025</title><guid>opaque-guid</guid>
            <link>/base/12/download?token=abc</link><pubDate>Tue, 02 Dec 2025 12:00:00 GMT</pubDate>
            <prowlarrindexer id="12">Test Indexer</prowlarrindexer><size>1234</size>
            <newznab:attr name="language" value="de"/><newznab:attr name="subs" value="en"/>
            <newznab:attr name="imdb" value="tt1234567"/><newznab:attr name="tmdbid" value="42"/>
            <newznab:attr name="tvdbid" value="84"/>
          </item><item><title>unusable</title><link>https://evil.invalid/file</link></item></channel>
        </rss>'''
        client = Prowlarr(self.base_url, "secret", timeout=2)
        page = client.search(12, {"t": "search", "q": "Example"}, offset=20, limit=10)
        self.assertEqual(page.total, 9)
        self.assertEqual(page.count, 2)
        self.assertEqual(len(page.releases), 1)
        self.assertEqual(page.releases[0].title, "Example 2025")
        self.assertEqual(page.releases[0].size, 1234)
        self.assertEqual(page.releases[0].indexer, "Test Indexer")
        self.assertEqual(page.releases[0].audio_languages, ("de",))
        self.assertEqual(page.releases[0].subtitle_languages, ("en",))
        self.assertEqual(page.releases[0].imdb_id, "tt1234567")
        self.assertEqual(page.releases[0].tmdb_id, "42")
        self.assertEqual(page.releases[0].tvdb_id, "84")
        self.assertIn("/base/12/api?", self.server_state["paths"][0])
        self.assertEqual(self.server_state["keys"][0], "secret")
        self.assertNotIn("secret", self.server_state["paths"][0])
        self.assertIn("offset=20", self.server_state["paths"][0])

    def test_download_accepts_generated_path_and_validates_nzb(self):
        self.server_state["body"] = b'''<?xml version="1.0"?><nzb xmlns="http://www.newzbin.com/DTD/2003/nzb"><file subject="x"/></nzb>'''
        client = Prowlarr(self.base_url, "secret", timeout=2)
        payload = client.download(f"{self.base_url}/12/download?token=abc", 12)
        self.assertIn(b"<nzb", payload)
        self.assertEqual(self.server_state["keys"][0], "secret")

    def test_download_rejects_foreign_url_and_wrong_indexer_path(self):
        client = Prowlarr(self.base_url, "secret", timeout=2)
        with self.assertRaises(UpstreamError):
            client.download("https://evil.invalid/12/download", 12)
        with self.assertRaises(UpstreamError):
            client.download(f"{self.base_url}/13/download", 12)
        self.assertEqual(self.server_state["paths"], [])

    def test_redirect_to_unconfigured_host_fails_without_exposing_location(self):
        self.server_state["redirect"] = "https://evil.invalid/collect"
        client = Prowlarr(self.base_url, "secret", timeout=2)
        with self.assertRaises(UpstreamError) as caught:
            client.download(f"{self.base_url}/12/download?token=abc", 12)
        self.assertNotIn("evil.invalid", str(caught.exception))

    def test_allowed_redirect_preserves_indexer_signature_and_hides_prowlarr_key(self):
        with http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), self.server.RequestHandlerClass,
        ) as indexer:
            worker = threading.Thread(target=indexer.serve_forever, daemon=True)
            worker.start()
            try:
                origin = f"http://127.0.0.1:{indexer.server_port}"
                self.server_state["redirect"] = origin + "/grab?apikey=indexer-token&sig=a%2Bb"
                self.server_state["body"] = b"<nzb><file/></nzb>"
                client = Prowlarr(self.base_url, "secret", timeout=2, redirect_hosts=(origin,))
                client.download(f"{self.base_url}/12/download?link=abc", 12)
                self.assertEqual(self.server_state["keys"], ["secret", None])
                self.assertEqual(self.server_state["paths"][-1], "/grab?apikey=indexer-token&sig=a%2Bb")
            finally:
                indexer.shutdown()
                worker.join(timeout=2)

    def test_allowed_host_never_receives_redirect_containing_prowlarr_key(self):
        with http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), self.server.RequestHandlerClass,
        ) as indexer:
            worker = threading.Thread(target=indexer.serve_forever, daemon=True)
            worker.start()
            try:
                origin = f"http://127.0.0.1:{indexer.server_port}"
                client = Prowlarr(self.base_url, "secret", timeout=2, redirect_hosts=(origin,))
                for value in ("secret", "s%65cret"):
                    with self.subTest(value=value):
                        self.server_state["paths"].clear()
                        self.server_state["redirect"] = f"{origin}/grab?ticket={value}"
                        with self.assertRaises(UpstreamError) as caught:
                            client.download(f"{self.base_url}/12/download?link=abc&apikey=secret", 12)
                        self.assertEqual(self.server_state["paths"], ["/base/12/download?link=abc"])
                        self.assertNotIn(value, str(caught.exception))
                        self.assertNotIn("secret", str(caught.exception))
            finally:
                indexer.shutdown()
                worker.join(timeout=2)

    def test_bad_upstream_status_is_sanitized(self):
        self.server_state.update(status=503, body=b"private key leaked in body")
        client = Prowlarr(self.base_url, "secret", timeout=2)
        with self.assertRaises(UpstreamError) as caught:
            client.search(12, {}, 0, 5)
        self.assertNotIn("private", str(caught.exception))
        self.assertNotIn("secret", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
