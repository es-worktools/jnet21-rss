import re
from pathlib import Path
from time import time_ns
from urllib.parse import urljoin
from xml.etree.ElementTree import Element, SubElement, ElementTree, parse

import requests
from bs4 import BeautifulSoup

SOURCE_URL = "https://www.jcci.or.jp/news/"
FIRST_PAGE_URL = SOURCE_URL + "?page=1"
OUTPUT_FILE = "jcci-news.xml"

HEADERS = {
    "User-Agent": "Mozilla/5.0"
}


class IncompleteResponse(RuntimeError):
    """The JCCI news page could not be read in full."""


def fetch_html(url):
    response = requests.get(url, headers=HEADERS, timeout=60)
    response.raise_for_status()
    body = response.content
    headers = response.headers
    content_type = headers.get("Content-Type", "absent")
    content_length = headers.get("Content-Length")
    content_encoding = headers.get("Content-Encoding", "identity").strip().lower()
    transfer_encoding = headers.get("Transfer-Encoding", "absent")
    details = (
        f"HTTP {response.status_code}, {len(body)} response bytes, "
        f"Content-Type: {content_type}, Content-Length: {content_length}, "
        f"Content-Encoding: {content_encoding}, Transfer-Encoding: {transfer_encoding}"
    )

    if response.status_code != 200 or "Content-Range" in headers:
        raise IncompleteResponse(f"Expected a complete JCCI response ({details})")

    # requests decodes compressed bodies, so compare lengths only for identity encoding.
    if content_encoding == "identity" and content_length is not None:
        declared_length = content_length.strip().lstrip("0") or "0"
        if declared_length != str(len(body)):
            raise IncompleteResponse(f"JCCI Content-Length mismatch ({details})")

    try:
        # Both JCCI's HTTP and HTML charset declarations specify UTF-8.
        html = body.decode("utf-8").removeprefix("\ufeff")
    except UnicodeDecodeError as exc:
        raise IncompleteResponse(f"Invalid JCCI UTF-8 at byte {exc.start} ({details})") from exc

    # A compliant transport can still return a shortened HTML document.
    if not re.search(r"</body\s*>\s*</html\s*>\s*\Z", html, re.IGNORECASE):
        raise IncompleteResponse(f"JCCI HTML is missing its closing tags ({details})")

    print(f"JCCI fetched {url} ({details})")
    return response, html


try:
    response, html = fetch_html(SOURCE_URL)
except (
    IncompleteResponse,
    requests.exceptions.ChunkedEncodingError,
    requests.exceptions.ContentDecodingError,
) as exc:
    print(f"JCCI response incomplete at {SOURCE_URL}: {exc}. Trying {FIRST_PAGE_URL}")
    # A fixed first-page URL can return the same truncated representation.
    response, html = fetch_html(f"{FIRST_PAGE_URL}&_={time_ns()}")

soup = BeautifulSoup(html, "html.parser")

rss = Element("rss", version="2.0")
channel = SubElement(rss, "channel")

SubElement(channel, "title").text = "日本商工会議所 ニュース"
SubElement(channel, "link").text = SOURCE_URL
SubElement(channel, "description").text = "日本商工会議所 ニュース"

seen = set()
count = 0

for a in soup.find_all("a", href=True):
    title = a.get_text(" ", strip=True)

    if not title:
        continue

    href = a.get("href", "")
    url = urljoin(SOURCE_URL, href)

    # 個別ニュース記事らしいURLだけ取得
    if "/news/" not in url:
        continue

    # 一覧・カテゴリページを除外
    if url.endswith("/index.html"):
        continue

    if url.rstrip("/") == SOURCE_URL.rstrip("/"):
        continue

    # タイトル周辺に日付がある記事だけ対象
    parent = a.parent
    if parent is None:
        continue

    text = parent.get_text(" ", strip=True)

    if not re.search(
        r"20\d{2}年\d{1,2}月\d{1,2}日",
        text
    ):
        continue

    if url in seen:
        continue

    seen.add(url)

    item = SubElement(channel, "item")
    SubElement(item, "title").text = title
    SubElement(item, "link").text = url
    SubElement(item, "guid").text = url

    count += 1

    if count >= 30:
        break

if count == 0:
    raise RuntimeError(
        f"No JCCI news items extracted (HTTP {response.status_code}, "
        f"{len(response.content)} response bytes)"
    )

if Path(OUTPUT_FILE).exists():
    previous_count = len(parse(OUTPUT_FILE).findall("./channel/item"))
    # Hold large drops for review even if the HTML appears complete.
    if count * 2 <= previous_count:
        raise RuntimeError(
            f"JCCI item count dropped from {previous_count} to {count}; preserving existing RSS"
        )

ElementTree(rss).write(
    OUTPUT_FILE,
    encoding="utf-8",
    xml_declaration=True,
)

print(OUTPUT_FILE, count)
