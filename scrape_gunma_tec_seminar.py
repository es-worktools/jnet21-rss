import hashlib
import re
from calendar import monthrange
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from unicodedata import normalize
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree.ElementTree import Element, ElementTree, SubElement, parse
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

SOURCE_URL = "https://www.tec-lab.pref.gunma.jp/seminar-list/"
BASE_URL = "https://www.tec-lab.pref.gunma.jp/"
OUTPUT_FILE = "gunma-tec-seminar.xml"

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


def fetch_html(url):
    response = requests.get(url, headers=HEADERS, timeout=60)
    response.raise_for_status()
    if urlsplit(response.url).netloc != urlsplit(BASE_URL).netloc:
        raise ValueError(f"Unexpected redirect: {response.url}")
    response.encoding = response.apparent_encoding
    return response.text


def clean_text(node):
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()


def url_key(url):
    parts = urlsplit(url)
    return unquote(parts.path).rstrip("/"), parts.query


def article_url(anchor):
    href = anchor.get("href", "").strip()
    if not href or href.startswith(("#", "javascript:")):
        return None
    url = urljoin(SOURCE_URL, href)
    if not url.startswith(BASE_URL):
        return None
    if urlsplit(url).path.lower().endswith((
        ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    )):
        return None
    return url


def normalized(value):
    return normalize("NFKC", value)

# Only the official 開催日 field determines the last session. An explicit 年度
# in the article title can resolve yearless dates within that fiscal year.
FISCAL_YEAR = re.compile(r"(?:(令和)(元|\d+)|(20\d{2}))年\s*度")
EVENT_DATE = re.compile(
    r"(?<![\d.])(?:(令和\s*(?:元|\d+)\s*年|20\d{2}\s*年)\s*)?"
    r"(\d{1,2})\s*月(?:\s*(\d{1,2})\s*日)?"
    r"|(?<![\d/])(?:(20\d{2})/)?(\d{1,2})/(\d{1,2})(?![\d/])"
)
CLOSED = re.compile(r"開催\s*(?:終了|中止)|(?:募集|受付|申込(?:み)?)(?:を|は)?終了|終了しました|中止になりました")


def event_end(schedule, headline):
    fiscal = FISCAL_YEAR.search(normalized(headline))
    fiscal_year = None
    if fiscal:
        era, era_year, western = fiscal.groups()
        fiscal_year = (2019 if era_year == "元" else 2018 + int(era_year)) if era else int(western)

    dates = set()
    month_ends = []
    year = None
    previous_month = None
    for match in EVENT_DATE.finditer(normalized(schedule)):
        explicit_year, month, day = match.groups()[:3] if match.group(2) else match.groups()[3:]
        month = int(month)
        if explicit_year:
            value = re.sub(r"\s+", "", explicit_year).rstrip("年")
            if value.startswith("令和"):
                era_year = value[2:]
                year = 2019 if era_year == "元" else 2018 + int(era_year)
            else:
                year = int(value)
        elif year is not None and previous_month in (10, 11, 12) and month <= 3:
            year += 1
        elif year is None and fiscal_year is not None:
            year = fiscal_year + (month <= 3)
        if year is None:
            continue
        if day is None:
            month_ends.append(date(year, month, monthrange(year, month)[1]))
        else:
            dates.add(date(year, month, int(day)))
        previous_month = month
    # Detailed sessions take precedence over the site's approximate month range.
    return max(dates or month_ends, default=None)


def candidates(html, today, _fetch, known):
    soup = BeautifulSoup(html, "html.parser")
    section = soup.select_one(".seminar_container")
    if section is None:
        raise ValueError("Gunma seminar: missing seminar list")
    cards = section.find_all("section", recursive=False)
    if cards and len(cards) != len(section.find_all(recursive=False)):
        raise ValueError("Gunma seminar: unexpected seminar list children")
    if not cards and not re.fullmatch(r"(?:現在、?)?(?:開催予定の)?(?:研修・セミナー|セミナー)は(?:ございません|ありません)。?", clean_text(section)):
        raise ValueError("Gunma seminar: unconfirmed empty seminar list")

    eligible = {}
    for card in cards:
        anchor = card.find("a", recursive=False)
        if "category_card" not in card.get("class", []) or anchor is None or not anchor.has_attr("href"):
            raise ValueError("Gunma seminar: incomplete seminar card")
        title = anchor.select_one(".category_card_box_ttl")
        dates = next(
            (label.find_next_sibling("dd") for label in anchor.select("dl > dt")
             if clean_text(label) == "開催日"),
            None,
        )
        if title is None or not clean_text(title) or dates is None or not clean_text(dates):
            raise ValueError("Gunma seminar: missing title or 開催日")
        url = article_url(anchor)
        if not url or not urlsplit(url).path.startswith("/seminar/") or urlsplit(url).path.rstrip("/") == "/seminar":
            continue
        headline = clean_text(title)
        status = anchor.select_one(".category_card_box_period")
        if CLOSED.search(normalized(headline)) or (
            status is not None and CLOSED.search(normalized(clean_text(status)))
        ):
            continue
        if url_key(url) not in known:
            end = event_end(clean_text(dates), headline)
            if end is None:
                print(f"Gunma seminar: unknown event year, skipped {url}")
                continue
            if end < today:
                continue
        display = clean_text(anchor).replace("open_in_new", "").strip()
        if len(display) >= 8:
            eligible.setdefault(url_key(url), (display, url))

    print(f"Gunma seminar: {len(cards)} official cards, {len(eligible)} eligible or already delivered")
    return list(eligible.values())[:30]

def write_feed(path, channel_title, description, pick, today, fetch):
    path = Path(path)
    old = []
    if path.exists():
        root = parse(path).getroot()
        channel = root.find("channel")
        if root.tag != "rss" or channel is None or channel.findtext("link") != SOURCE_URL:
            raise ValueError(f"Unexpected previous RSS: {path}")
        old = channel.findall("item")
        if any(not all(item.findtext(field) for field in ("title", "link", "guid")) for item in old):
            raise ValueError(f"Incomplete previous RSS item: {path}")

    known = {url_key(item.findtext("link")) for item in old}
    fresh = []
    selected = set()
    for title, url in pick(fetch(SOURCE_URL), today, fetch, known):
        key = url_key(url)
        selected.add(key)
        if key in known:
            continue
        known.add(key)
        item = Element("item")
        SubElement(item, "title").text = title
        SubElement(item, "link").text = url
        digest = hashlib.sha256(f"{title}|{url}".encode("utf-8")).hexdigest()
        SubElement(item, "guid").text = f"urn:gunma-tec-seminar:{digest}"
        fresh.append(item)

    print(f"{path.name}: {len(fresh)} new, {len(old)} previous")
    if not fresh:
        return

    rss = Element("rss", version="2.0")
    channel = SubElement(rss, "channel")
    SubElement(channel, "title").text = channel_title
    SubElement(channel, "link").text = SOURCE_URL
    SubElement(channel, "description").text = description
    # Keep previously delivered rows still inside the official 30-item window.
    # Otherwise an official reordering can reintroduce an evicted row on the next run.
    if len(fresh) + len(old) > 30:
        ranked = sorted(old, key=lambda item: url_key(item.findtext("link")) not in selected)
        keep = set(ranked[:30 - len(fresh)])
        old = [item for item in old if item in keep]
    channel.extend(fresh + old)

    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp_path = Path(temp.name)
        try:
            ElementTree(rss).write(temp, encoding="utf-8", xml_declaration=True)
            temp.close()
            temp_path.replace(path)
        finally:
            temp_path.unlink(missing_ok=True)


if __name__ == "__main__":
    write_feed(
        OUTPUT_FILE,
        "群馬県立産業技術センター 研修・セミナー情報",
        "群馬県立産業技術センターの研修・セミナー・講演会情報",
        candidates,
        datetime.now(ZoneInfo("Asia/Tokyo")).date(),
        fetch_html,
    )
