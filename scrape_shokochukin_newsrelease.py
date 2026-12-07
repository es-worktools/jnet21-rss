import hashlib
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as ET

import requests
from bs4 import BeautifulSoup, Comment


BASE_URL = "https://www.shokochukin.co.jp/newsrelease/"
OUTPUT_FILE = Path("shokochukin-newsrelease.xml")
FEED_TITLE = "商工中金 ニュースリリース"
GUID_PREFIX = "urn:shokochukin-newsrelease:"
LIST_TITLE = "ニュースリリース一覧"
LIST_SELECTOR = "section .news-compo.is-newsrelease > div"
JST = timezone(timedelta(hours=9))
LIMIT = 30
HEADERS = {"User-Agent": "Mozilla/5.0"}
DATE_PATTERN = re.compile(r"(20\d{2})年(\d{1,2})月(\d{1,2})日")
NOT_FOUND_TITLE = "お探しのページが見つかりませんでした | 商工中金"
RETENTION_COMMENT = "shokochukin-retained "


@dataclass(frozen=True)
class Article:
    published: date
    title: str
    url: str

    @property
    def guid(self):
        # The existing official date text is zero-padded. Keep those GUID bytes
        # even if the list starts omitting the padding for the same date.
        date_text = f"{self.published.year}年{self.published.month:02d}月{self.published.day:02d}日"
        key = f"{date_text}|{self.title}|{self.url}"
        return GUID_PREFIX + hashlib.sha256(key.encode("utf-8")).hexdigest()


def parse_annual_page(soup, year, source_url):
    main = soup.select_one("main#main")
    if main is None:
        raise ValueError(f"{source_url}: missing main content")

    heading = main.select_one("h1.heading_title")
    year_heading = main.select_one("h2.heading_title")
    lists = main.select(LIST_SELECTOR)
    if (
        heading is None or heading.get_text(strip=True) != LIST_TITLE
        or year_heading is None or year_heading.get_text(strip=True) != f"{year}年"
        or len(lists) != 1
    ):
        raise ValueError(f"{source_url}: unexpected annual list")

    listing = lists[0]
    if any(text.strip() for text in listing.find_all(string=True, recursive=False) if not isinstance(text, Comment)):
        raise ValueError(f"{source_url}: unexpected text in annual list")

    articles = []
    for row in listing.find_all(recursive=False):
        if row.name == "p" and "js-news-sort__noitem" in row.get("class", []):
            continue
        if row.name != "article" or "news_article" not in row.get("class", []):
            raise ValueError(f"{source_url}: unexpected list entry")
        dates = row.select(".news_property .news_date")
        links = row.select("a[href]")
        if len(dates) != 1 or not links or not row.select_one(".news_title"):
            raise ValueError(f"{source_url}: incomplete article")
        date_node = dates[0]
        match = DATE_PATTERN.fullmatch(date_node.get_text(strip=True))
        if match is None:
            raise ValueError(f"{source_url}: unexpected publication date")
        published = date(*map(int, match.groups()))

        for anchor in links:
            href = anchor["href"]
            url = urljoin(source_url, href)
            parts = urlsplit(url)
            # Keep category labels and PDF sizes from the anchor as in the
            # existing RSS. Remove only the dedicated publication-date node.
            text_parts = (
                value.strip() for value in anchor.strings
                if not any(parent is date_node for parent in value.parents)
            )
            title = re.sub(r"\s+", " ", " ".join(text_parts)).strip()
            if (
                not title or not href or href.startswith("#")
                or parts.scheme not in ("http", "https") or not parts.netloc
            ):
                raise ValueError(f"{source_url}: invalid article link")
            articles.append(Article(published, title, url))

    return articles


def fetch_annual_page(year, get, *, allow_unpublished=False):
    source_url = f"{BASE_URL}{year}/"
    response = get(source_url, headers=HEADERS, timeout=60)
    if response.url != source_url:
        raise ValueError(f"{source_url}: unexpected redirect to {response.url}")
    if response.status_code == 404 and allow_unpublished:
        soup = BeautifulSoup(response.content, "html.parser", from_encoding="utf-8")
        heading = soup.select_one("main#main h1.heading_title")
        if (
            soup.title and soup.title.get_text(strip=True) == NOT_FOUND_TITLE
            and heading and "-Page Not Found-" in heading.get_text(" ", strip=True)
        ):
            return [], soup
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError(f"{source_url}: unexpected HTTP {response.status_code}")
    soup = BeautifulSoup(response.content, "html.parser", from_encoding="utf-8")
    articles = parse_annual_page(soup, year, source_url)
    if not articles and not allow_unpublished:
        raise ValueError(f"{source_url}: published annual list is empty")
    return articles, soup


def recover_article(guid, title, url, years):
    # RSS has no pubDate. Check the original date/title/URL hash before
    # using a missing item's publication date for ranking or replacement.
    for year in years:
        day = date(year, 1, 1)
        while day.year == year:
            article = Article(day, title, url)
            if article.guid == guid:
                return article
            day += timedelta(days=1)
    raise ValueError(f"Cannot verify publication date of existing GUID: {guid}")


def select_articles(articles, existing_items, previously_retained, year, source_year):
    official = {article.guid: article for article in articles}
    old_guids = {item.findtext("guid", "") for item in existing_items}
    if len(old_guids) != len(existing_items):
        raise ValueError("Existing RSS contains duplicate GUIDs")

    years = sorted({year - 1, year, source_year - 1, source_year})
    old = []
    for item in existing_items:
        guid = item.findtext("guid", "")
        title = item.findtext("title", "")
        url = item.findtext("link", "")
        if not title or not url or not re.fullmatch(GUID_PREFIX + r"[0-9a-f]{64}", guid):
            raise ValueError(f"Invalid existing RSS item: {guid}")
        article = official.get(guid)
        if article is None:
            article = recover_article(guid, title, url, years)
        elif (article.title, article.url) != (title, url):
            raise ValueError(f"Existing GUID has conflicting identity: {guid}")
        old.append((guid, article))

    missing = [(guid, article) for guid, article in old if guid not in official]
    missing_at = Counter((a.published, a.url) for _, a in missing)
    new_at = Counter(
        (article.published, article.url) for guid, article in official.items() if guid not in old_guids
    )
    ranked = list(official.values())
    retained = set()
    for index, (guid, article) in enumerate(old):
        if guid in official or guid in previously_retained or article.published.year < year - 1:
            continue
        identity = article.published, article.url
        if missing_at[identity] == new_at[identity] == 1:
            # A same-date, same-URL one-to-one update replaces the old title.
            continue

        # Keep the old same-day order where the next live item provides
        # an anchor, while preserving the relative order of live entries.
        following = next(
            (later for key, later in old[index + 1:] if key in official and later.published == article.published),
            None,
        )
        position = len(ranked) if following is None else ranked.index(following)
        ranked.insert(position, article)
        retained.add(guid)

    selected = sorted(ranked, key=lambda article: article.published, reverse=True)[:LIMIT]
    return selected, [article.guid for article in selected if article.guid in retained]


def render_rss(articles, source_url, retained=()):
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = FEED_TITLE
    ET.SubElement(channel, "link").text = source_url
    ET.SubElement(channel, "description").text = FEED_TITLE
    if retained:
        # Persist one observation in the feed itself, without adding RSS items
        # or requiring the existing workflow to publish a separate state file.
        channel.append(ET.Comment(RETENTION_COMMENT + " ".join(retained)))
    for article in articles:
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = article.title
        ET.SubElement(item, "link").text = article.url
        ET.SubElement(item, "guid").text = article.guid
    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)


def generate(output=OUTPUT_FILE, *, now=None, get=None):
    now = datetime.now(JST) if now is None else now
    if now.utcoffset() is None:
        raise ValueError("The reference time must include a time zone")
    year = now.astimezone(JST).year
    get = requests.get if get is None else get
    current_url = f"{BASE_URL}{year}/"
    previous_url = f"{BASE_URL}{year - 1}/"

    existing = output.read_bytes() if output.exists() else None
    existing_source = ""
    existing_items = []
    previously_retained = set()
    source_year = year
    if existing is not None:
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        rss = ET.fromstring(existing, parser=parser)
        existing_source = rss.findtext("./channel/link", "")
        existing_items = rss.findall("./channel/item")
        initial_empty_feed = existing_source == BASE_URL and not existing_items
        if not initial_empty_feed and not re.fullmatch(re.escape(BASE_URL) + r"20\d{2}/", existing_source):
            raise ValueError(f"{output}: existing feed has an unexpected annual URL")
        if not initial_empty_feed:
            source_year = int(existing_source.removeprefix(BASE_URL).rstrip("/"))
        for child in rss.findall("./channel/*"):
            if child.tag is ET.Comment and child.text and child.text.startswith(RETENTION_COMMENT):
                previously_retained.update(child.text.removeprefix(RETENTION_COMMENT).split())

    previous, previous_page = fetch_annual_page(year - 1, get)
    advertised = any(
        urljoin(previous_url, link["href"]) == current_url
        for link in previous_page.select("main#main .pulldown_list a[href]")
    )
    # The channel link records the last annual page used with articles.
    # Keep it on the previous year during a verified unpublished/empty state.
    published_before = advertised or existing_source == current_url
    current, _ = fetch_annual_page(year, get, allow_unpublished=not published_before)
    source_url = current_url if current else previous_url

    selected, retained = select_articles(current + previous, existing_items, previously_retained, year, source_year)
    data = render_rss(selected, source_url, retained)
    if data != existing:
        with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as handle:
            temporary = Path(handle.name)
        try:
            temporary.write_bytes(data)
            os.replace(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)
    print(
        f"{output}: {year}={len(current)}, {year - 1}={len(previous)}, "
        f"RSS={len(selected)}, retained={len(retained)} [{source_url}]"
    )


if __name__ == "__main__":
    generate()
