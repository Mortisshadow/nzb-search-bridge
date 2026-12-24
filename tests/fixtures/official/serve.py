"""Serve synthetic Cinemeta, IMDb, Prowlarr and NNTP responses."""

from collections import Counter
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import socketserver
import sys
from threading import Lock, Thread
from urllib.parse import parse_qs, unquote, urlencode, urlsplit
import xml.etree.ElementTree as ET
import zlib

from media import EPISODE, EPISODE_TITLE, MEDIA, PACK, SEASON, SERIES, YEAR, release_title


NEWZNAB = "http://www.newznab.com/DTD/2010/feeds/attributes/"
ET.register_namespace("newznab", NEWZNAB)
GROUP = "alt.binaries.fixture"
PUBLISHED = 1735603200
UPSTREAM_KEY = os.environ["FIXTURE_INDEXER_KEY"]
PRIVATE = json.loads(os.environ["FIXTURE_PRIVATE"])
TICKETS = json.loads(os.environ["FIXTURE_TICKETS"])
RELEASE_SIZES = {"alternate_episode": "450000000", "pack": "1000000000", "german_pack": "1100000000"}
events = Counter()
events_lock = Lock()


def record(event):
    with events_lock:
        events[event] += 1


def check_boundary(request, headers, operation, params, *, files=False):
    """Keep only contract checks. Never store traffic, user agents, or key values."""
    phase = "grab" if operation == "download" else "caps" if params.get("t") == "caps" else "search"
    record(f"checked:{phase}")
    if headers.get("Host") != ("files:8080" if files else "fixture:8080"):
        record("unexpected_host")
    if any(field in headers for field in ("Cookie", "Authorization", "Proxy-Authorization",
                                          "Forwarded", "X-Forwarded-For", "X-Real-IP", "Referer",
                                          "X-Forwarded-Host", "X-Forwarded-Proto", "Origin")):
        record("private_header")
    if headers.get("Content-Length", "0") != "0" or "Transfer-Encoding" in headers:
        record("unexpected_body")
    protected = [*PRIVATE, UPSTREAM_KEY] if files else PRIVATE
    header_values = [unquote(value) for _, value in headers.items()]
    target = unquote(request.geturl())
    if any(token in value for value in header_values for token in protected):
        record("internal_header_key")
    if any(token in target for token in protected):
        record("internal_url_key")
    if files:
        markers = (SERIES[0][2:], SERIES[1], EPISODE_TITLE, PACK[1][0], PACK[1][1],
                   "http://prowlarr:", "http://gateway:", "http://sonarr:", "http://sab:", "http://aiostreams:")
        if any(marker.casefold() in value.casefold() for value in header_values for marker in markers):
            record("internal_metadata")
    if any(ticket in value for value in header_values for ticket in TICKETS.values()):
        record("ticket_in_header")
    if "X-Api-Key" in headers:
        record(f"key_header:{phase}")
    if params.get("apikey") == UPSTREAM_KEY:
        record(f"authorized_query:{phase}")
    if phase == "search":
        series_id = params.get("imdbid", "").removeprefix("tt")
        title = " ".join(re.findall(r"\w+", params.get("q", "").casefold()))
        if series_id == SERIES[0][2:] or SERIES[1].casefold() in title:
            record("expected_series")
        if (params.get("t") == "tvsearch" and series_id == SERIES[0][2:]
                and params.get("season") == str(SEASON) and params.get("ep") == str(EPISODE)
                and params.get("extended") == "1"):
            record("expected_episode")


def metadata(media):
    imdb, name, kind = media
    result = {"id": imdb, "name": name, "type": kind, "year": YEAR, "releaseInfo": str(YEAR)}
    if kind == "series":
        result["videos"] = [
            {"id": f"{imdb}:{season}:{episode}", "season": season, "episode": episode,
             "released": f"{YEAR}-0{season + 1}-{episode:02d}T00:00:00.000Z"}
            for season in range(1, SEASON + 1)
            for episode in range(1, EPISODE + 1)
        ]
    return result


def newznab_caps(indexer):
    root = ET.Element("caps")
    ET.SubElement(root, "server", title=f"Fixture {indexer}")
    ET.SubElement(root, "limits", max="100", default="50")
    searching = ET.SubElement(root, "searching")
    ET.SubElement(searching, "search", available="yes", supportedParams="q")
    movie, tv = "q,imdbid,year", "q,imdbid,season,ep"
    if indexer == "2":
        movie += ",tmdbid"
        tv += ",tmdbid,tvdbid"
    ET.SubElement(searching, "movie-search", available="yes", supportedParams=movie)
    ET.SubElement(searching, "tv-search", available="yes", supportedParams=tv)
    categories = ET.SubElement(root, "categories")
    ET.SubElement(categories, "category", id="2000", name="Movies")
    ET.SubElement(categories, "category", id="5000", name="TV")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def newznab_feed(indexer, items):
    root = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = "Fixture"
    ET.SubElement(channel, f"{{{NEWZNAB}}}response", {"offset": "0", "total": str(len(items))})
    for media, variant in items:
        imdb, _, kind = media
        if TICKETS:
            url = f"http://files:8080/nzb?ticket={TICKETS[variant]}"
        else:
            query = urlencode({"id": imdb, "release": variant, "apikey": UPSTREAM_KEY})
            url = f"http://fixture:8080/{indexer}/download?{query}"
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = release_title(media, variant)
        ET.SubElement(item, "guid").text = f"{indexer}:{imdb}:{variant}"
        ET.SubElement(item, "link").text = url
        ET.SubElement(item, "pubDate").text = formatdate(PUBLISHED, usegmt=True)
        ET.SubElement(item, "prowlarrindexer").text = f"Fixture {indexer}"
        ET.SubElement(
            item, "enclosure", url=url, type="application/x-nzb", length=RELEASE_SIZES.get(variant, "500000000"),
        )
        ET.SubElement(item, f"{{{NEWZNAB}}}attr", name="category", value="2000" if kind == "movie" else "5000")
        if variant not in ("alternate_episode", "german_pack"):
            ET.SubElement(item, f"{{{NEWZNAB}}}attr", name="imdb", value=imdb[2:])
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def search_releases(indexer, params):
    record(f"search:{indexer}")
    function = params.get("t")
    if function in ("search", "tvsearch") and not any(
        params.get(field) for field in ("q", "imdbid", "season", "ep", "tvdbid")
    ):
        return [(SERIES, "episode")]
    if function == "search":
        query = " ".join(re.findall(r"\w+", params.get("q", "").casefold()))
        title = SERIES[1].casefold()
        season = f"s{SEASON:02d}"
        if query == f"{title} {season}e{EPISODE:02d}":
            return [(SERIES, "episode")]
        if query in (title, f"{title} {season}", f"{title} {season} complete", f"{title} season {SEASON}"):
            return [(SERIES, "pack"), (SERIES, "german_pack")]
        if query == f"{title} {season} german":
            return [(SERIES, "german_pack")]
        return []

    if params.get("extended") != "1" or "q" in params:
        return []
    media = MEDIA.get(f"tt{params.get('imdbid', '').removeprefix('tt')}")
    if function == "movie" and media and media[2] == "movie" and params.get("year") == str(YEAR):
        record(f"movie:{indexer}:{media[0]}")
        return [(media, "movie")]
    if function == "tvsearch" and media == SERIES and params.get("season") == str(SEASON):
        if params.get("ep") == str(EPISODE):
            record(f"episode:{indexer}")
            return [(SERIES, "episode"), (SERIES, "alternate_episode")]
        if "ep" not in params:
            return [(SERIES, "pack")]
    return []


def yenc(filename, raw):
    encoded = bytearray()
    for byte in raw:
        byte = (byte + 42) % 256
        if byte in (0, 10, 13, 61):
            encoded.append(61)
            byte = (byte + 64) % 256
        encoded.append(byte)
    lines = []
    for start in range(0, len(encoded), 120):
        line = bytes(encoded[start:start + 120])
        lines.append(b"." + line if line.startswith(b".") else line)
    size = len(raw)
    return b"\r\n".join((
        f"=ybegin line=120 size={size} name={filename}".encode(),
        *lines,
        f"=yend size={size} crc32={zlib.crc32(raw):08x}".encode(),
        b".",
        b"",
    ))


ARTICLES = {message_id: yenc(filename, raw) for message_id, filename, raw in PACK}
# Keep the NZB intact even when the provider no longer has the episode.
MISSING_ID = PACK[1][0] if os.environ.get("FIXTURE_MISSING_ARTICLE") == "1" else None


def nzb(variant):
    root = ET.Element("nzb", {"xmlns": "http://www.newzbin.com/DTD/2003/nzb"})
    files = PACK if variant in ("pack", "german_pack") else PACK[1:]
    for message_id, filename, _ in files:
        file = ET.SubElement(root, "file", {
            "poster": "CI fixture",
            "date": str(PUBLISHED),
            "subject": f'"{filename}" yEnc (1/1)',
        })
        ET.SubElement(ET.SubElement(file, "groups"), "group").text = GROUP
        segments = ET.SubElement(file, "segments")
        ET.SubElement(segments, "segment", {
            "bytes": str(len(ARTICLES[message_id])),
            "number": "1",
        }).text = message_id
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


class FixtureHttp(BaseHTTPRequestHandler):
    def reply(self, body, content_type):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data):
        self.reply(json.dumps(data).encode(), "application/json")

    def do_GET(self):
        request = urlsplit(self.path)
        params = {name: values[0] for name, values in parse_qs(request.query).items()}
        path = request.path
        if path == "/stats":
            with events_lock:
                self.send_json(dict(events))
            return
        if path == "/api/collections/entries/records":
            self.send_json({"page": 1, "totalPages": 1, "items": []})
            return
        match = re.fullmatch(r"/(meta/(movie|series)|suggestion/a)/(tt\d+)\.json", path)
        if match and (media := MEDIA.get(match[3])):
            if match[2] == media[2]:
                self.send_json({"meta": metadata(media)})
            elif match[1] == "suggestion/a":
                self.send_json({"d": [{"id": media[0], "l": media[1], "s": "", "y": YEAR}], "q": media[0], "v": 1})
            else:
                self.send_error(404)
            return
        match = re.fullmatch(r"/([12])/(api|download)", path)
        if not match:
            self.send_error(404)
            return
        indexer, operation = match.groups()
        check_boundary(request, self.headers, operation, params)
        if UPSTREAM_KEY not in (self.headers.get("X-Api-Key"), params.get("apikey")):
            record("unauthorized")
            self.send_error(401)
            return
        if operation == "download":
            variant = params.get("release")
            if params.get("id") != SERIES[0] or variant not in ("pack", "german_pack", "episode", "alternate_episode"):
                self.send_error(404)
                return
            if os.environ["EPISODE_BACKEND"] == "prowlarr":
                expected = urlencode({"id": SERIES[0], "release": variant, "apikey": UPSTREAM_KEY})
                if request.query != expected:
                    record("unexpected_target")
            record(f"{variant}_download")
            self.reply(nzb(variant), "application/x-nzb")
            return
        if params.get("t") == "caps":
            record(f"caps:{indexer}")
            self.reply(newznab_caps(indexer), "application/xml")
            return
        self.reply(newznab_feed(indexer, search_releases(indexer, params)), "application/rss+xml")

    def log_message(self, _format, *_args):
        pass


class FileHttp(FixtureHttp):
    """A separate origin where only the per-release download ticket belongs."""

    def parse_request(self):
        parsed = super().parse_request()
        if parsed and self.command != "GET":
            record("unexpected_method")
        return parsed

    def do_GET(self):
        if self.path == "/stats":
            return super().do_GET()
        request = urlsplit(self.path)
        check_boundary(request, self.headers, "download", {}, files=True)
        variant = next((name for name, ticket in TICKETS.items()
                        if self.path == f"/nzb?ticket={ticket}"), None)
        if variant is None:
            record("unexpected_target")
            self.send_error(403)
            return
        record("ticket_only")
        record(f"{variant}_download")
        if os.environ["EPISODE_BACKEND"] == "expired":
            record("expired_ticket")
            self.send_error(410)
            return
        self.reply(nzb(variant), "application/x-nzb")


class FixtureNntp(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"200 fixture NNTP ready\r\n")
        for line in self.rfile:
            command, _, target = line.decode("ascii").strip().partition(" ")
            message_id = target.removeprefix("<").removesuffix(">")
            if command == "QUIT":
                self.wfile.write(b"205 closing connection\r\n")
                return
            if command == "DATE":
                self.wfile.write(b"111 20250101000000\r\n")
            elif command == "GROUP":
                self.wfile.write(f"211 2 1 2 {GROUP}\r\n".encode())
            elif command in ("BODY", "STAT") and message_id == MISSING_ID:
                record(f"missing:{message_id}")
                self.wfile.write(b"430 no such article\r\n")
            elif command in ("BODY", "STAT") and message_id in ARTICLES:
                if command == "BODY":
                    record(f"body:{message_id}")
                    self.wfile.write(f"222 0 {target}\r\n".encode() + ARTICLES[message_id])
                else:
                    self.wfile.write(f"223 0 {target}\r\n".encode())
            elif command in ("BODY", "STAT"):
                self.wfile.write(b"430 no such article\r\n")
            else:
                self.wfile.write(b"500 unrecognised fixture command\r\n")


if __name__ == "__main__":
    if sys.argv[1:] == ["files"]:
        ThreadingHTTPServer(("0.0.0.0", 8080), FileHttp).serve_forever()
        sys.exit(0)
    with socketserver.ThreadingTCPServer(("0.0.0.0", 1119), FixtureNntp) as nntp:
        Thread(target=nntp.serve_forever, daemon=True).start()
        ThreadingHTTPServer(("0.0.0.0", 8080), FixtureHttp).serve_forever()
