import re
import hashlib
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin
from xml.etree.ElementTree import Element, SubElement
from ogb_rss_guard import official_event_row, validate_response, write_guarded_rss

SOURCE_URL = "https://www.ogb.go.jp/keisan"
BASE_URL = "https://www.ogb.go.jp/"
OUTPUT_FILE = "ogb-event.xml"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/139.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,image/apng,*/*;q=0.8"
    ),
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}

KEYWORDS = [
    "セミナー",
    "説明会",
    "相談会",
    "フォーラム",
    "イベント",
    "講座",
    "研修",
    "シンポジウム",
    "交流会",
    "ワークショップ",
    "フェア",
    "ピッチ",
]

EXCLUDE_KEYWORDS = [
    "採用",
    "職員",
    "非常勤",
    "期間業務",
    "官庁訪問",
    "募集終了",
    "中止について",
    "開催しました",
]

response = requests.get(
    SOURCE_URL,
    headers=HEADERS,
    timeout=60,
)
response.raise_for_status()
validate_response(response, SOURCE_URL)

response.encoding = response.apparent_encoding
soup = BeautifulSoup(response.text, "html.parser")

items = []
seen = set()

for a in soup.find_all("a", href=True):
    title = a.get_text(" ", strip=True)
    title = re.sub(r"\s+", " ", title).strip()

    if not title:
        continue

    if title == "イベント情報":
        continue
    
    if not any(keyword in title for keyword in KEYWORDS) and not official_event_row(a, SOURCE_URL):
        continue

    if any(keyword in title for keyword in EXCLUDE_KEYWORDS):
        continue

    href = a.get("href", "").strip()

    if not href:
        continue

    if href.startswith("#"):
        continue

    if href.startswith("javascript:"):
        continue

    url = urljoin(SOURCE_URL, href)

    if not url.startswith(BASE_URL):
        continue

    if url.lower().endswith((
        ".pdf",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
    )):
        continue

    if title in {
        "イベント",
        "セミナー",
        "説明会",
        "相談会",
    }:
        continue

    key = (title, url)

    if key in seen:
        continue

    seen.add(key)
    items.append((title, url))

rss = Element("rss", version="2.0")
channel = SubElement(rss, "channel")

SubElement(channel, "title").text = "沖縄総合事務局 イベント・セミナー情報"
SubElement(channel, "link").text = SOURCE_URL
SubElement(channel, "description").text = (
    "内閣府沖縄総合事務局 経済産業部の"
    "セミナー・説明会・相談会・イベント等の情報"
)

for title, url in items[:30]:
    item = SubElement(channel, "item")

    SubElement(item, "title").text = title
    SubElement(item, "link").text = url

    unique_text = f"{title}|{url}"

    unique_id = hashlib.sha256(
        unique_text.encode("utf-8")
    ).hexdigest()

    SubElement(item, "guid").text = (
        f"urn:ogb-event:{unique_id}"
    )

write_guarded_rss(rss, OUTPUT_FILE)

print(
    OUTPUT_FILE,
    len(items[:30])
)
