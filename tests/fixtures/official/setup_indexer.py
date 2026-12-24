"""Register one disposable Newznab fixture in a fresh Prowlarr instance."""
import json
import os
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from check import STATS, request, wait_ready
from media import SERIES

ROOT = "http://prowlarr:9696/api/v1/"


def api(path, body=None):
    req = Request(ROOT + path, headers={"X-Api-Key": sys.argv[1], "Content-Type": "application/json"},
                  data=json.dumps(body).encode() if body is not None else None)
    try:
        with urlopen(req, timeout=30) as response:
            return json.load(response)
    except HTTPError as exc:
        # Never dump the submitted configuration, URLs or response body.
        raise RuntimeError(f"Prowlarr {path} returned {exc.code}") from None


wait_ready(STATS)
deadline = time.monotonic() + 90
while True:
    try:
        status = api("system/status")
        break
    except (TimeoutError, URLError, RuntimeError):
        if time.monotonic() >= deadline:
            raise TimeoutError("Prowlarr was not ready")
        time.sleep(1)
print("BENCH Prowlarr version=" + status["version"], flush=True)
assert api("indexer") == [], "Expected an empty Prowlarr instance"
schema = api("indexer/schema")
item = next(entry for entry in schema if entry["implementation"] == "Newznab"
            and "Generic Newznab" in (entry.get("name"), entry.get("definitionName")))
values = {"baseUrl": "http://fixture:8080/1", "apiPath": "/api", "apiKey": os.environ["FIXTURE_INDEXER_KEY"]}
for field in item["fields"]:
    if field["name"] in values:
        field["value"] = values.pop(field["name"])
assert not values, "Missing Newznab settings"
item.update(name="Fixture", enable=True, appProfileId=api("appprofile")[0]["id"], priority=25)
saved = api("indexer", item)
assert saved["id"] == 1 and saved["enable"] and saved["implementation"] == "Newznab"

# Check the exact first hop before measuring either client. Do not follow it.
tickets = json.loads(os.environ["FIXTURE_TICKETS"])
if tickets:
    wait_ready("http://files:8080/stats")
    expected = "http://files:8080/nzb?ticket=" + tickets["episode"]
else:
    expected = "http://fixture:8080/1/download?" + urlencode({
        "id": SERIES[0], "release": "episode", "apikey": os.environ["FIXTURE_INDEXER_KEY"],
    })
base = os.environ["INDEXER_BASE"]
auth = {"X-Api-Key": sys.argv[1]}
_, feed = request(base + "/api?t=search&cat=5000", headers=auth)
link = ET.fromstring(feed).findtext("./channel/item/link")
assert link and link.startswith(base + "/download?")
headers, _ = request(link, headers=auth, status=301)
assert headers.get("Location") == expected, "Prowlarr changed the NZB destination"
print("BENCH Prowlarr redirect=301 location_matches_feed=true", flush=True)
