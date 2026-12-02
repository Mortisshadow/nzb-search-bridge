"""Metadata and distinguishable article bytes used by the smoke test."""

MOVIE = ("tt99000001", "Amber Harbor", "movie")
SERIES = ("tt99000002", "Copper Valley", "series")
AFTER_LIMIT = ("tt99000003", "Silver Orchard", "movie")
MEDIA = {item[0]: item for item in (MOVIE, SERIES, AFTER_LIMIT)}
YEAR = 2024
SEASON = 2
EPISODE = 7
PACK_TITLE = f"Copper.Valley.S{SEASON:02d}.COMPLETE.1080p.WEB-DL.H264-GROUP"
EPISODE_TITLE = f"Copper.Valley.S{SEASON:02d}E{EPISODE:02d}.1080p.WEB-DL.H264-GROUP"
EARLIER_FILE = f"Copper.Valley.S{SEASON:02d}E06.mkv"
EPISODE_FILE = f"Copper.Valley.S{SEASON:02d}E{EPISODE:02d}.mkv"
EARLIER_BYTES = b"Earlier episode article\n" * 8192
EPISODE_BYTES = b"Requested episode article\n" * 4096
PACK = (
    ("episode6@fixture.invalid", EARLIER_FILE, EARLIER_BYTES),
    ("episode7@fixture.invalid", EPISODE_FILE, EPISODE_BYTES),
)


def release_title(media, variant):
    if media == SERIES:
        return PACK_TITLE if variant == "pack" else EPISODE_TITLE
    return f"{media[1].replace(' ', '.')}.{YEAR}.1080p.WEB-DL.H264-GROUP"
