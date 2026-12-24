"""Run the official AIOStreams image against the gateway on an isolated Docker network."""

import json
import os
from pathlib import Path
import secrets
import subprocess
from tempfile import TemporaryDirectory

from fixtures.official.media import EPISODE_BYTES


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "official"
FIXTURE_URL = "http://fixture:8080"
GATEWAY_URL = "http://gateway:8080"
AIOSTREAMS_URL = "http://aiostreams:3000"


def docker(*args, **kwargs):
    result = subprocess.run(("docker", *args), text=True, **kwargs)
    if result.returncode:
        raise RuntimeError(f"docker {args[0]} exited with status {result.returncode}")
    return result


def run(container, network, alias, image, *, env=None, mounts=(), command=()):
    args = [
        "run", "--detach", "--pull", "never", "--name", container,
        "--network", network, "--network-alias", alias,
    ]
    for key, value in (env or {}).items():
        args.extend(("--env", f"{key}={value}"))
    for source, target in mounts:
        args.extend(("--mount", f"type=bind,src={source},dst={target},readonly"))
    docker(*args, image, *command, stdout=subprocess.DEVNULL)


def main():
    benchmark = os.environ.get("EPISODE_BENCH") == "1"
    missing = benchmark and os.environ.get("FIXTURE_MISSING_ARTICLE") == "1"
    aiostreams_image = os.environ["AIOSTREAMS_IMAGE"]
    gateway_image = os.environ.get("GATEWAY_IMAGE", "nzb-search:local")
    suffix = secrets.token_hex(4)
    network = f"nzb-smoke-{suffix}"
    fixture = f"{network}-fixture"
    gateway = f"{network}-gateway"
    aiostreams = f"{network}-aiostreams"
    people = {
        "unlimited": {"api_key": secrets.token_hex(24), "daily_limit": None},
        "limited": {"api_key": secrets.token_hex(24), "daily_limit": 2},
    }
    prowlarr_key = secrets.token_hex(24)
    playback_auth = f"fixture:{secrets.token_hex(24)}"
    metadata_origins = (
        "https://v3-cinemeta.strem.io",
        "https://v3.sg.media-imdb.com",
        "https://releases.moe",
    )
    providers = [{
        "id": "fixture",
        "host": "fixture",
        "port": 1119,
        "tls": False,
        "maxConnections": 2,
        "priority": 0,
    }]
    with TemporaryDirectory(prefix="nzb-official-smoke-") as directory:
        people_path = Path(directory) / "people.json"
        people_path.write_text(json.dumps(people), encoding="utf-8")
        people_path.chmod(0o644)  # The gateway container runs as UID 10001.
        docker("network", "create", "--internal", network, stdout=subprocess.DEVNULL)
        try:
            run(
                fixture, network, "fixture", gateway_image,
                env={"FIXTURE_PROWLARR_KEY": prowlarr_key, "FIXTURE_MISSING_ARTICLE": "1" if missing else "0"},
                mounts=((FIXTURES, "/fixture"),),
                command=("python", "/fixture/serve.py"),
            )
            run(gateway, network, "gateway", gateway_image, env={
                "PROWLARR_URL": FIXTURE_URL,
                "PROWLARR_API_KEY": prowlarr_key,
                "PROWLARR_INDEXER_IDS": "1" if benchmark else "1,2",
                "NZB_GRAB_URL": GATEWAY_URL,
                "NZB_PEOPLE": "/config/people.json",
                "NZB_DB": "/data/nzb-search.sqlite3",
                "NZB_METADATA_URL": FIXTURE_URL,
                "NZB_TIMEZONE": "UTC",
            }, mounts=((people_path, "/config/people.json"),))
            run(aiostreams, network, "aiostreams", aiostreams_image, env={
                "BASE_URL": AIOSTREAMS_URL,
                "INTERNAL_URL": "http://127.0.0.1:3000",
                "SECRET_KEY": secrets.token_hex(32),
                "AIOSTREAMS_AUTH": playback_auth,
                "AIOSTREAMS_AUTH_REQUIRED": "false",
                "ALLOW_PRIVATE_URLS": "true",
                "ANIME_DB_LEVEL_OF_DETAIL": "none",
                "ID_MAPPINGS_ENABLED": "false",
                "SCENE_MAPPINGS_ENABLED": "false",
                "FETCH_TRAKT_ALIASES": "false",
                "REQUEST_URL_MAPPINGS": json.dumps(dict.fromkeys(metadata_origins, FIXTURE_URL)),
                "USENET_PROVIDERS": json.dumps(providers),
                "USENET_VERIFY_MODE": "none",
                "USENET_VERIFY_CONTENT": "false",
                "USENET_MATROSKA_HOLE_FILL": "false",
            })
            if benchmark:
                mode = os.environ["EPISODE_MODE"]
                services = ("sonarr", "sab") if mode == "bridge" and not missing else ()
                connected = []
                try:
                    for service in services:
                        docker("network", "connect", network, service)
                        connected.append(service)
                    docker("exec", fixture, "python", "/fixture/episode.py",
                           people["unlimited"]["api_key"], playback_auth, prowlarr_key,
                           os.environ["SONARR_KEY"] if services else "",
                           os.environ["SAB_KEY"] if services else "", mode)
                    if services:
                        completed = Path(directory) / "complete"
                        docker("cp", "sab:/config/fixture-complete", str(completed))
                        episode, = completed.rglob("*.mkv")
                        assert episode.read_bytes() == EPISODE_BYTES, "SABnzbd file differs from fixture"
                        print(f"BENCH SABnzbd verified_file_bytes={len(EPISODE_BYTES)}", flush=True)
                finally:
                    for service in connected:
                        docker("network", "disconnect", network, service)
                return
            docker(
                "exec", fixture, "python", "/fixture/check.py",
                people["limited"]["api_key"], people["unlimited"]["api_key"], playback_auth, prowlarr_key,
            )
            result = docker(
                "exec", gateway, "python", "-c",
                """import json, os, sqlite3
with sqlite3.connect(os.environ["NZB_DB"]) as db:
    print(json.dumps(db.execute(
        "SELECT person, COUNT(*), SUM(charged) FROM operations GROUP BY person ORDER BY person"
    ).fetchall()))""",
                capture_output=True,
            )
            actual = json.loads(result.stdout)
            expected = [["limited", 2, 2]]
            if actual != expected:
                raise AssertionError(f"Unexpected gateway admissions: {actual!r}, expected {expected!r}")
            print("Gateway recorded two charged searches for the limited person.", flush=True)
        except BaseException:
            for container in (fixture, gateway, aiostreams):
                subprocess.run(("docker", "logs", "--tail", "100", container), check=False)
            raise
        finally:
            subprocess.run(
                ("docker", "rm", "--force", fixture, gateway, aiostreams),
                check=False, stdout=subprocess.DEVNULL,
            )
            subprocess.run(
                ("docker", "network", "rm", network), check=False, stdout=subprocess.DEVNULL,
            )


if __name__ == "__main__":
    main()
