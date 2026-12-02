"""Serve synthetic Cinemeta, IMDb, Prowlarr and NNTP responses."""

from collections import Counter
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import socketserver
from threading import Lock, Thread
from urllib.parse import parse_qs, urlencode, urlsplit
import xml.etree.ElementTree as ET
import zlib

from media import EPISODE, MEDIA, PACK, SEASON, SERIES, YEAR, release_title


NEWZNAB = "http://www.newznab.com/DTD/2010/feeds/attributes/"
ET.register_namespace("newznab", NEWZNAB)
GROUP = "alt.binaries.fixture"
PUBLISHED = 1735603200
UPSTREAM_KEY = os.environ["FIXTURE_PROWLARR_KEY"]
events = Counter()
events_lock = Lock()


def record(event):
    with events_lock:
        events[event] += 1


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


def newznab_feed(indexer, items):
    root = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = "Fixture"
    ET.SubElement(channel, f"{{{NEWZNAB}}}response", {"offset": "0", "total": str(len(items))})
    for media, variant in items:
        imdb, _, kind = media
        query = urlencode({"id": imdb, "release": variant, "apikey": UPSTREAM_KEY})
        url = f"http://fixture:8080/{indexer}/download?{query}"
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = release_title(media, variant)
        ET.SubElement(item, "guid").text = f"{indexer}:{imdb}:{variant}"
        ET.SubElement(item, "link").text = url
        ET.SubElement(item, "pubDate").text = formatdate(PUBLISHED, usegmt=True)
        ET.SubElement(item, "prowlarrindexer").text = f"Fixture {indexer}"
        ET.SubElement(item, "enclosure", {"url": url, "type": "application/x-nzb", "length": "500000000"})
        for key, value in (("category", "2000" if kind == "movie" else "5000"), ("imdb", imdb[2:])):
            ET.SubElement(item, f"{{{NEWZNAB}}}attr", {"name": key, "value": value})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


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


def nzb(variant):
    root = ET.Element("nzb", {"xmlns": "http://www.newzbin.com/DTD/2003/nzb"})
    files = PACK if variant == "pack" else PACK[1:]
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
        if self.headers.get("X-Api-Key") != UPSTREAM_KEY:
            self.send_error(401)
            return
        indexer, operation = match.groups()
        if operation == "download":
            variant = params.get("release")
            if params.get("id") != SERIES[0] or variant not in ("pack", "episode"):
                self.send_error(404)
                return
            record(f"{variant}_download")
            self.reply(nzb(variant), "application/x-nzb")
            return
        media = MEDIA.get(f"tt{params.get('imdbid', '')}")
        items = []
        if media and media[2] == "movie" and params.get("t") == "movie":
            record(f"movie:{indexer}:{media[0]}")
            items.append((media, "movie"))
        if media == SERIES and params.get("t") == "tvsearch" and params.get("season") == str(SEASON):
            if params.get("ep") == str(EPISODE):
                record(f"episode:{indexer}")
                items.append((media, "episode"))
            if "ep" not in params:
                record(f"season:{indexer}")
                items.append((media, "pack"))
        self.reply(newznab_feed(indexer, items), "application/rss+xml")

    def log_message(self, _format, *_args):
        pass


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
    with socketserver.ThreadingTCPServer(("0.0.0.0", 1119), FixtureNntp) as nntp:
        Thread(target=nntp.serve_forever, daemon=True).start()
        ThreadingHTTPServer(("0.0.0.0", 8080), FixtureHttp).serve_forever()
