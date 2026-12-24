"""Measure one interactive lookup and one explicit grab at the mock boundary."""
from collections import Counter
import json
import os
import sys
import time
from urllib.parse import urlencode

from check import (
    AIOSTREAMS, GATEWAY, STATS, add_user,
    get_json, lookup, play_episode, request, wait_ready,
)
from media import SERIES, EPISODE_TITLE, PACK

key, auth, upstream, sonarr_key, sab_key, mode = sys.argv[1:]
base = os.environ["INDEXER_BASE"]
scenario = os.environ["EPISODE_BACKEND"]
separate = scenario in ("files", "expired")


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
    stats = Counter(get_json(STATS))
    if separate:
        files = get_json("http://files:8080/stats")
        assert not stats["checked:grab"], "Download reached the API origin"
        stats.update(files)
    return stats


def totals(events):
    return (events.get("search:1", 0), events.get("episode_download", 0), events.get("caps:1", 0),
            sum(v for k, v in events.items() if k.endswith("_download")))


def report(name, before, middle, outcome):
    after = counts()
    delta = {k: v - before.get(k, 0) for k, v in after.items()}
    searches, downloads, caps, total = totals(delta)
    assert searches and downloads and downloads == total, (before, middle, after)
    assert delta.get("checked:search") == searches and delta.get("checked:grab") == downloads
    flags = ("unexpected_host", "private_header", "internal_header_key", "internal_url_key", "unauthorized",
             "unexpected_body", "unexpected_method", "unexpected_target", "ticket_in_header", "internal_metadata")
    violations = [field for field in flags if after.get(field)]
    assert not violations, violations
    assert delta.get("expected_episode", 0) > 0, "Missing extended S02E07 query by series ID"
    assert delta.get("expected_series", 0) == searches, "Search unrelated to fixture series"
    print(f"BENCH {name} host_ok=true private_headers=false internal_keys=false "
          "episode_fields_ok=true all_searches_for_fixture_series=true", flush=True)
    for phase, count in (("search", searches), ("grab", downloads)):
        keyed = delta.get(f"authorized_query:{phase}", 0) == count
        header = delta.get(f"key_header:{phase}", 0) > 0
        print(f"BENCH {name} {phase} indexer_query_key_on_all={keyed} x_api_key_present={header}", flush=True)
        if separate and phase == "grab":
            assert not keyed and not header
            assert delta.get("ticket_only") == downloads
            assert delta.get("expired_ticket", 0) == (downloads if scenario == "expired" else 0)
            print(f"BENCH {name} file_origin=ticket_only extra_parameters=false request_body=false "
                  "internal_metadata=false", flush=True)
        elif scenario != "fixture":
            assert keyed and not header, "Unexpected authentication at the mock indexer"
    initial = totals(before)
    selected = totals(middle)
    print(f"BENCH {name} searches={searches} episode_grabs={downloads} caps={caps} "
          f"searches_before_selection={selected[0]-initial[0]} grabs_before_selection={selected[1]-initial[1]} "
          f"outcome={outcome}", flush=True)


def check_missing_article(url):
    # The pinned release redirects to a static error clip. Do not fetch it.
    headers, _ = request(url, status=307)
    assert headers.get("Location") == "/static/download_failed.mp4"
    stats = get_json(STATS)
    article = PACK[1][0]
    assert stats.get(f"missing:{article}", 0) > 0, "The provider never received the request"
    assert stats.get(f"body:{article}", 0) == 0, "The provider served the missing article"


def delivered_articles():
    return get_json(STATS).get(f"body:{PACK[1][0]}", 0)


def complete_job(job_id, initial):
    assert sab("resume")["status"]
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        for job in sab("history")["history"]["slots"]:
            if job["nzo_id"] == job_id and job["status"] in ("Completed", "Failed"):
                assert job["status"] == "Completed", job.get("fail_message")
                assert delivered_articles() > initial, "No new article delivered to SABnzbd"
                return
        time.sleep(1)
    queue = sab("queue")["queue"]
    raise TimeoutError(f"SABnzbd timeout: paused={queue['paused']} queued={len(queue['slots'])} "
                       f"articles={delivered_articles() - initial}")


wait_ready(GATEWAY + "/healthz")
if mode in ("direct", "bridge"):
    wait_ready(AIOSTREAMS + "/api/v1/health")
    profile = (add_user(upstream, auth, "direct", endpoint=base + "/api")
               if mode == "direct" else add_user(key, auth, "benchmark"))
    before = counts()
    releases = lookup(profile, SERIES)
    assert EPISODE_TITLE in releases, (len(releases), before, counts())
    url = releases[EPISODE_TITLE]
    middle = counts()
    if scenario == "expired":
        headers, _ = request(url, status=307)
        assert headers.get("Location") == "/static/download_failed.mp4", "Expected a download error"
        assert not delivered_articles()
        report("AIOStreams+" + mode, before, middle, "expired_no_article")
    elif os.environ["FIXTURE_MISSING_ARTICLE"] == "1":
        check_missing_article(url)
        report("AIOStreams+" + mode, before, middle, "missing_article")
    else:
        play_episode(url)
        assert delivered_articles() > 0
        report("AIOStreams+" + mode, before, middle, "verified_64_bytes")
    sys.exit(0)

assert mode == "sonarr"
print("Sonarr", sonarr("system/status")["version"], "SABnzbd", sab("version"))
sab("set_config", section="misc", keyword="complete_dir", value="/config/fixture-complete")
sab("set_config", section="servers", keyword="fixture", host="fixture", port=1119,
    enable=1, connections=1, ssl=0, priority=0)
assert sab("pause")["status"]
sab("set_config", section="categories", keyword="tv", name="tv", dir="tv")
categories = sab("get_cats")["categories"]
assert "tv" in categories, categories
configure("downloadclient", "Sabnzbd", dict(host="sab", port=8080, apiKey=sab_key,
          tvCategory="tv", useSsl=False), enable=True, priority=1)
configure("indexer", "Newznab", dict(baseUrl=base, apiPath="/api",
          apiKey=upstream, categories=[5000]), enableRss=False, enableAutomaticSearch=False,
          enableInteractiveSearch=True, priority=25)
initial_articles = delivered_articles()
before = counts()
releases = sonarr("release?episodeId=1")
middle = counts()
assert any(r["title"] == EPISODE_TITLE for r in releases), (len(releases), before, middle)
release = next(r for r in releases if r["title"] == EPISODE_TITLE)
selection = {"guid": release["guid"], "indexerId": release["indexerId"]}
if scenario == "expired":
    request("http://sonarr:8989/api/v3/release", headers={"X-Api-Key": sonarr_key}, data=selection, status=409)
    assert not sab("queue")["queue"]["slots"]
    assert not delivered_articles()
    report("Sonarr+SABnzbd", before, middle, "expired_no_job")
    sys.exit(0)
sonarr("release", selection)
queued = sab("queue")["queue"]
assert queued["paused"]
job_id, = [job["nzo_id"] for job in queued["slots"] if EPISODE_TITLE in job["filename"]]
assert delivered_articles() == initial_articles, "Article delivered while SABnzbd was paused"
report("Sonarr+SABnzbd", before, middle, "queued_paused")
complete_job(job_id, initial_articles)
report("Sonarr+SABnzbd", before, middle, "job_completed")
