"""Download only the official Mirasapo RSS; replace destination after validation."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

SOURCE = "https://mirasapo-plus.go.jp/category/infomation/feed/"
DESTINATION = Path("mirasapo.xml")
CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"


def text_of(element, tag):
    return (element.findtext(tag) or "").strip()


def official_url(value):
    url = urlsplit(value)
    return (url.scheme == "https" and url.hostname == "mirasapo-plus.go.jp"
            and url.username is None and url.password is None)


def validate_rss(path):
    root = ET.parse(path).getroot()
    if root.tag != "rss" or root.get("version") != "2.0":
        raise ValueError("Expected RSS 2.0 root")
    channels = root.findall("channel")
    if len(channels) != 1:
        raise ValueError("Expected exactly one channel")
    channel = channels[0]
    if not (text_of(channel, "title") and text_of(channel, "description")
            and official_url(text_of(channel, "link"))):
        raise ValueError("Missing or invalid Mirasapo channel metadata")
    items = channel.findall("item")
    if not items:
        raise ValueError("Empty RSS")
    guids = set()
    for index, item in enumerate(items, 1):
        guid = text_of(item, "guid")
        if (not guid or guid in guids or not text_of(item, "title")
                or not official_url(text_of(item, "link"))
                or not text_of(item, "pubDate")
                or not (text_of(item, "description") or text_of(item, CONTENT))):
            raise ValueError(f"Missing, invalid or duplicate item fields at item {index}")
        guids.add(guid)
    return len(items)


def update(destination=DESTINATION):
    # Same directory ensures os.replace is atomic; never parse/re-serialize the feed.
    destination = Path(destination)
    with tempfile.TemporaryDirectory(prefix=".mirasapo-", dir=destination.parent) as directory:
        candidate = Path(directory) / "candidate.xml"
        result = subprocess.run([
            "curl", "--location", "--fail", "--silent", "--show-error",
            "--proto", "=https", "--proto-redir", "=https",
            "--connect-timeout", "20", "--max-time", "90",
            "--output", str(candidate), "--write-out", "%{http_code}", SOURCE,
        ], check=True, capture_output=True, text=True)
        if result.stdout.strip() != "200":
            raise ValueError(f"Unexpected HTTP status: {result.stdout.strip()}")
        count = validate_rss(candidate)
        os.replace(candidate, destination)
    return count


def main():
    try:
        count = update()
    except (OSError, subprocess.SubprocessError, ET.ParseError, ValueError) as exc:
        print(f"Mirasapo RSS update failed; existing RSS preserved: {exc}", file=sys.stderr)
        return 1
    print(f"Mirasapo RSS validated and replaced: {count} items")
    return 0


if __name__ == "__main__":
    sys.exit(main())
