"""Use the public AIOStreams and Newznab endpoints as a client."""

import json
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import xml.etree.ElementTree as ET

from media import (
    AFTER_LIMIT, ALTERNATE_EPISODE_TITLE, EPISODE, EPISODE_BYTES, EPISODE_FILE, EPISODE_TITLE,
    GERMAN_PACK_TITLE, MOVIE, PACK, PACK_TITLE, SEASON, SERIES, release_title,
)


AIOSTREAMS = "http://aiostreams:3000"
GATEWAY = "http://gateway:8080"
DIRECT_INDEXER = "http://fixture:8080/1/api"
STATS = "http://127.0.0.1:8080/stats"
DEBRID_PLAYBACK = "/api/v1/debrid/playback/"
NATIVE_PLAYBACK = "/api/v1/usenet/stream/"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(url, *, data=None, headers=None, status=200, timeout=40):
    headers = {"User-Agent": "AIOStreams-gateway-smoke", **(headers or {})}
    if data is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(data).encode()
    request = Request(url, data=data, headers=headers)
    try:
        response = build_opener(NoRedirect()).open(request, timeout=timeout)
    except HTTPError as error:
        response = error
    with response:
        body = response.read()
        assert response.status == status, (
            f"{urlsplit(url).hostname} returned HTTP {response.status}, expected {status}: "
            f"{body[:600]!r}"
        )
        return response.headers, body


def wait_ready(url):
    deadline = time.monotonic() + 120
    while True:
        try:
            request(url, timeout=2)
            return
        except (URLError, TimeoutError, AssertionError) as error:
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Service failed to become ready at {url}") from error
            time.sleep(1)


def get_json(url, *, data=None, status=200):
    return json.loads(request(url, data=data, status=status)[1])


def add_user(key, auth, label, *, endpoint=f"{GATEWAY}/api"):
    config = {
        "formatter": {"id": "gdrive"},
        "sortCriteria": {"global": []},
        "presets": [{
            "type": "newznab",
            "instanceId": "fixture",
            "enabled": True,
            "options": {
                "name": f"Fixture {label}",
                "api": {"url": endpoint, "apiKey": key},
                "timeout": 30000,
                "services": ["aiostreams"],
                "searchMode": "auto",
                "seasonEpisodeStrategy": "episode",
                "paginate": False,
                "useMultipleInstances": False,
            },
        }],
        "services": [{
            "id": "aiostreams",
            "enabled": True,
            "credentials": {"aiostreamsAuth": auth},
        }],
        "precacheNextEpisode": False,
        "preloadStreams": {"enabled": False},
        "deduplicator": {"enabled": False},
        # Compare the releases sent to AIOStreams before its optional title filter.
        "titleMatching": {"enabled": False},
        "checkOwned": False,
    }
    user = get_json(
        f"{AIOSTREAMS}/api/v1/user", data={"config": config, "password": f"fixture-{label}"}, status=201,
    )["data"]
    uuid, password = (quote(user[field], safe="") for field in ("uuid", "encryptedPassword"))
    base = f"{AIOSTREAMS}/stremio/{uuid}/{password}"
    get_json(f"{base}/manifest.json")
    return base


def native_candidates(profile, media):
    imdb, _, kind = media
    identifier = f"{imdb}:{SEASON}:{EPISODE}" if kind == "series" else imdb
    payload = get_json(f"{profile}/stream/{kind}/{identifier}.json")
    candidates = []
    for stream in payload["streams"]:
        url = stream.get("url") or ""
        if url.startswith(f"{AIOSTREAMS}{DEBRID_PLAYBACK}"):
            candidates.append(url)
    return candidates, payload


def lookup(profile, media):
    candidates, payload = native_candidates(profile, media)
    releases = {unquote(urlsplit(url).path.rsplit("/", 1)[-1]): url for url in candidates}
    if media != SERIES:
        assert len(candidates) == 1 and releases.keys() == {release_title(media, "movie")}, (
            f"Expected one native stream with the original title for {media[1]}: {payload!r}"
        )
    return releases


def play_episode(url):
    headers, _ = request(url, status=307)
    native = headers.get("Location", "")
    assert native.startswith(f"{AIOSTREAMS}{NATIVE_PLAYBACK}"), f"Unexpected native playback redirect: {native!r}"
    headers, content = request(native, headers={"Range": "bytes=0-63"}, status=206)
    assert f'filename="{EPISODE_FILE}"' in headers["Content-Disposition"], "Native playback selected the wrong episode"
    assert headers["Content-Range"] == f"bytes 0-63/{len(EPISODE_BYTES)}"
    assert content == EPISODE_BYTES[:64], "Native playback returned bytes from a different NNTP article"


def gateway_probe(key, **params):
    url = f"{GATEWAY}/api?{urlencode({**params, 'apikey': key})}"
    return ET.fromstring(request(url)[1])


def main(limited_key, unlimited_key, auth, upstream_key):
    wait_ready(f"{GATEWAY}/healthz")
    wait_ready(f"{AIOSTREAMS}/api/v1/health")
    expected_capabilities = {
        "search": {"q"},
        "movie-search": {"q", "imdbid", "year"},
        "tv-search": {"q", "imdbid", "season", "ep"},
    }
    for key in (limited_key, unlimited_key):
        caps = gateway_probe(key, t="caps")
        assert caps.tag == "caps"
        for function, supported in expected_capabilities.items():
            node = caps.find(f"./searching/{function}")
            assert node is not None and node.get("available") == "yes", f"Missing {function} capabilities"
            assert set(node.get("supportedParams", "").split(",")) == supported, ET.tostring(node)
        assert gateway_probe(key, t="search", limit=1).tag == "rss"

    limited = add_user(limited_key, auth, "limited")
    unlimited = add_user(unlimited_key, auth, "unlimited")
    assert limited != unlimited

    lookup(limited, MOVIE)
    limited_episode = lookup(limited, SERIES)
    stats_before_block = get_json(STATS)
    denied, payload = native_candidates(limited, AFTER_LIMIT)
    assert not denied, f"Limited profile returned a native stream after two admissions: {payload!r}"
    query = urlencode({"t": "movie", "imdbid": AFTER_LIMIT[0], "apikey": limited_key})
    headers, error = request(f"{GATEWAY}/api?{query}", status=429)
    assert int(headers["Retry-After"]) > 0
    assert ET.fromstring(error).get("code") == "500"
    assert get_json(STATS) == stats_before_block, "The exhausted search reached an indexer"

    for indexer in (1, 2):
        assert stats_before_block[f"caps:{indexer}"] >= 1
        assert stats_before_block[f"movie:{indexer}:{MOVIE[0]}"] == 1
        assert stats_before_block[f"episode:{indexer}"] == 1
    lookup(unlimited, MOVIE)
    unlimited_episode = lookup(unlimited, SERIES)
    lookup(unlimited, AFTER_LIMIT)
    stats = get_json(STATS)
    for indexer in (1, 2):
        assert stats[f"movie:{indexer}:{MOVIE[0]}"] == 2
        assert stats[f"episode:{indexer}"] == 2
        assert stats[f"movie:{indexer}:{AFTER_LIMIT[0]}"] == 1

    direct = add_user(upstream_key, auth, "direct", endpoint=DIRECT_INDEXER)
    lookup(direct, MOVIE)
    direct_episode = lookup(direct, SERIES)
    assert direct_episode.keys() == {EPISODE_TITLE, ALTERNATE_EPISODE_TITLE}, (
        f"Unexpected native episode releases from the direct indexer: {list(direct_episode)}"
    )
    expected = direct_episode.keys() | {PACK_TITLE, GERMAN_PACK_TITLE}
    assert limited_episode.keys() == expected, f"Unexpected limited-profile releases: {list(limited_episode)}"
    assert unlimited_episode.keys() == expected, f"Unexpected unlimited-profile releases: {list(unlimited_episode)}"

    play_episode(limited_episode[PACK_TITLE])
    stats = get_json(STATS)
    assert stats["pack_download"] >= 1
    assert stats[f"body:{PACK[1][0]}"] >= 1
    print("Both AIOStreams profiles used their own Newznab keys.", flush=True)
    print("The gateway preserved the direct indexer's episode releases and added season packs.", flush=True)
    print("The limited profile exhausted its quota after one movie and one episode.", flush=True)
    print(f"Native playback selected {EPISODE_FILE} and served its bytes from NNTP.", flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:])
