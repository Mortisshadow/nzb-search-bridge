"""Register one disposable Newznab fixture in a fresh Prowlarr instance."""
import json
import os
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from check import STATS, wait_ready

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
