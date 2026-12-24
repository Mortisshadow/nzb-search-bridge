"""Measure one interactive lookup and one explicit grab at the mock boundary."""
import json
import sys
from urllib.parse import urlencode

from check import AIOSTREAMS, DIRECT_INDEXER, GATEWAY, STATS, add_user, get_json, lookup, play_episode, request, wait_ready
from media import SERIES, EPISODE_TITLE

key, auth, upstream, sonarr_key, sab_key, mode = sys.argv[1:]


def sonarr(path, data=None):
    return json.loads(request("http://sonarr:8989/api/v3/" + path, headers={"X-Api-Key": sonarr_key},
                              data=data, status=201 if data and path != "release" else 200)[1])


def sab(mode, **params):
    return get_json("http://sab:8080/api?" + urlencode(dict(mode=mode, output="json", apikey=sab_key, **params)))


def configure(kind, implementation, values, **options):
    item = next(s for s in sonarr(kind + "/schema") if s["implementation"] == implementation)
    for field in item["fields"]:
        if field["name"] in values:
            field["value"] = values[field["name"]]
    sonarr(kind + "?forceSave=true", dict(item, name="Fixture", **options))


def counts():
    events = get_json(STATS)
    return (events.get("search:1", 0), events.get("episode_download", 0), events.get("caps:1", 0),
            sum(v for k, v in events.items() if k.endswith("_download")))


def report(name, before, middle):
    after = counts()
    searches, downloads, caps, total = [a-b for a, b in zip(after, before)]
    assert searches and downloads and downloads == total, (before, middle, after)
    print(f"BENCH {name} searches={searches} episode_grabs={downloads} caps={caps} "
          f"searches_before_selection={middle[0]-before[0]} grabs_before_selection={middle[1]-before[1]}", flush=True)


wait_ready(GATEWAY + "/healthz")
wait_ready(AIOSTREAMS + "/api/v1/health")
profile = (add_user(upstream, auth, "direct", endpoint=DIRECT_INDEXER)
           if mode == "direct" else add_user(key, auth, "benchmark"))
before = counts()
url = lookup(profile, SERIES)[EPISODE_TITLE]
middle = counts()
play_episode(url)
report("AIOStreams+" + mode, before, middle)
if mode == "direct":
    sys.exit(0)

print("Sonarr", sonarr("system/status")["version"], "SABnzbd", sab("version"))
assert sab("pause")["status"]
sab("set_config", section="categories", keyword="tv", name="tv", dir="tv")
categories = sab("get_cats")["categories"]
assert "tv" in categories, categories
configure("downloadclient", "Sabnzbd", dict(host="sab", port=8080, apiKey=sab_key,
          tvCategory="tv", useSsl=False), enable=True, priority=1)
configure("indexer", "Newznab", dict(baseUrl="http://fixture:8080/1", apiPath="/api",
          apiKey=upstream, categories=[5000]), enableRss=False, enableAutomaticSearch=False,
          enableInteractiveSearch=True, priority=25)
before = counts()
releases = sonarr("release?episodeId=1")
middle = counts()
assert any(r["title"] == EPISODE_TITLE for r in releases), (len(releases), before, middle)
release = next(r for r in releases if r["title"] == EPISODE_TITLE)
sonarr("release", {"guid": release["guid"], "indexerId": release["indexerId"]})
assert any(EPISODE_TITLE in job["filename"] for job in sab("queue")["queue"]["slots"])
report("Sonarr+SABnzbd", before, middle)
