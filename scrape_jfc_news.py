import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as ET

import requests
from bs4 import BeautifulSoup


BASE_URL = "https://www.jfc.go.jp/n/news/"
OUTPUT_FILE = Path("jfc-news.xml")
HEADERS = {"User-Agent": "Mozilla/5.0"}
JST = timezone(timedelta(hours=9))
LIMIT = 30
FEED_TITLE = "日本政策金融公庫 ニュースリリース・お知らせ"
GUID_PREFIX = "urn:jfc-news:"
TABS = {
    "release": "ニュースリリース",
    "info": "お知らせ",
}

# The 2026-11-27 PDF was already published with a GUID based on the preceding
# article's event date. Key by the corrected date, exact title and URL hash.
# Keep this mapping even when the article rolls out of the latest 30.
PUBLISHED_CORRECTIONS = {
    GUID_PREFIX + "978f9c918012cb012961df61dc0dde29c5c3859c67a49dad734178293be67ed7":
        GUID_PREFIX + "5950668953450647830bfcaf3a424af2cf7cec0f38ac09a231701e89cdb47695",
}


class SourceError(RuntimeError):
    pass


@dataclass(frozen=True)
class Article:
    published: date
    title: str
    url: str

    @property
    def canonical_guid(self):
        text = f"{self.published:%Y年%m月%d日}|{self.title}|{self.url}"
        return GUID_PREFIX + hashlib.sha256(text.encode("utf-8")).hexdigest()

    @property
    def guid(self):
        canonical = self.canonical_guid
        return PUBLISHED_CORRECTIONS.get(canonical, canonical)


@dataclass(frozen=True)
class YearPage:
    articles: list[Article]
    archive_links: set[str]


def page_url(year):
    return f"{BASE_URL}{year}/"


def parse_year(html, year):
    source = page_url(year)
    soup = BeautifulSoup(html, "html.parser")
    sections = soup.select("main .p-page-news")
    if len(sections) != 1 or not any(
        re.search(rf"（\s*{year}\s*年\s*）", heading.get_text())
        for heading in soup.select("h1")
    ):
        raise SourceError(f"{source}: expected annual news page")

    section = sections[0]
    archive_links = {
        urljoin(source, anchor["href"])
        for anchor in section.select(".p-anchor-link a[href]")
    }
    if source not in archive_links:
        raise SourceError(f"{source}: annual navigation missing")
    tabs = section.select(".p-page-news-content")
    if sorted(tab.get("data-tab", "") for tab in tabs) != sorted(TABS):
        raise SourceError(f"{source}: expected release and info tabs")

    articles = []
    for tab in tabs:
        name = TABS[tab["data-tab"]]
        rows = tab.select("li.p-information-list-item")
        if not rows:
            lists = tab.select("ul.p-information-list")
            empty_list = lists and all(
                not node.get_text(strip=True) and not node.find() for node in lists
            )
            empty_message = re.fullmatch(
                rf"(?:現在[、は]?)?{name}はありません[。.]?",
                tab.get_text(strip=True),
            )
            if not (empty_list or empty_message):
                raise SourceError(f"{source}: {name} tab has no rows or recognizable empty state")
        for row in rows:
            dates = row.select(".p-information-list-meta time")
            if len(dates) != 1:
                raise SourceError(f"{source}: article row must have one publication date")
            try:
                published = date.fromisoformat(dates[0]["datetime"])
                visible = re.fullmatch(
                    r"(20\d\d)年(\d{1,2})月(\d{1,2})日", dates[0].get_text(strip=True)
                )
                if not visible or date(*map(int, visible.groups())) != published:
                    raise ValueError("visible date disagrees with the time element")
            except (KeyError, ValueError) as error:
                raise SourceError(f"{source}: invalid publication date: {error}") from error

            anchors = row.select(".p-information-list-item-inner > .link a[href]")
            if not anchors or anchors != row.select("a[href]"):
                raise SourceError(f"{source}: article row has an unexpected link layout")
            for anchor in anchors:
                title = re.sub(r"\s+", " ", anchor.get_text(" ", strip=True)).strip()
                href = anchor["href"].strip()
                url = urljoin(source, href)
                link = urlsplit(url)
                if (
                    not title or not href or href.startswith("#")
                    or link.scheme not in {"http", "https"} or not link.hostname
                ):
                    raise SourceError(f"{source}: article row has an invalid title or link")
                articles.append(Article(published, title, url))
    return YearPage(articles, archive_links)


def fetch_year(year, get):
    source = page_url(year)
    response = get(source, headers=HEADERS, timeout=60, allow_redirects=False)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    if response.status_code != 200:
        raise SourceError(f"{source}: unexpected HTTP {response.status_code}")
    return parse_year(response.content, year)


def read_previous(output):
    if not output.exists():
        return "", {}
    channel = ET.parse(output).getroot().find("channel")
    if channel is None or channel.findtext("title") != FEED_TITLE:
        raise SourceError(f"{output}: existing JFC feed channel is invalid")

    entries = {}
    for item in channel.findall("item"):
        guid = item.findtext("guid", "")
        title = item.findtext("title", "")
        url = item.findtext("link", "")
        if (
            not re.fullmatch(rf"{GUID_PREFIX}[0-9a-f]{{64}}", guid)
            or guid in entries or not title or not url
        ):
            raise SourceError(f"{output}: existing JFC item is invalid or duplicated")
        entries[guid] = (title, url)
    return channel.findtext("link", ""), entries


def retain_previous(articles, previous, today):
    """Keep items removed from the source while they still belong in the top 30."""
    known = {article.guid: (article.title, article.url) for article in articles}
    for guid, (title, url) in previous.items():
        if guid in known:
            if known[guid] != (title, url):
                raise SourceError(f"Existing GUID has conflicting identity: {guid}")
            continue

        # The feed has no pubDate. Recover dates only by verifying the exact GUID
        # against the original date/title/URL formula within the rollover window.
        published = date(today.year - 2, 1, 1)
        while published <= today:
            article = Article(published, title, url)
            if article.guid == guid:
                articles.append(article)
                break
            published += timedelta(days=1)
        else:
            raise SourceError(f"Cannot verify the date of existing GUID: {guid}")


def select_articles(*groups):
    unique = dict.fromkeys(article for group in groups for article in group)
    return sorted(unique, key=lambda article: article.published, reverse=True)[:LIMIT]


def render_rss(articles, channel_link):
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = FEED_TITLE
    ET.SubElement(channel, "link").text = channel_link
    ET.SubElement(channel, "description").text = FEED_TITLE
    for article in articles:
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = article.title
        ET.SubElement(item, "link").text = article.url
        ET.SubElement(item, "guid").text = article.guid
    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)


def generate(output=OUTPUT_FILE, *, now=None, get=requests.get):
    today = (datetime.now(JST) if now is None else now.astimezone(JST)).date()
    year = today.year
    current_url = page_url(year)
    last_url, previous = read_previous(output)
    current_was_populated = last_url == current_url and bool(previous)
    previous_year = fetch_year(year - 1, get)
    if previous_year is None or not previous_year.articles:
        raise SourceError(f"{page_url(year - 1)}: required previous archive is missing or empty")

    current_year = fetch_year(year, get)
    if current_year is None:
        if current_url in previous_year.archive_links or current_was_populated:
            raise SourceError(f"{current_url}: HTTP 404 for an announced or previously used page")
        print(f"{current_url}: HTTP 404, current year absent from prior archive navigation")
    elif not current_year.articles:
        if current_was_populated:
            raise SourceError(f"{current_url}: previously populated page now reports zero articles")
        print(f"{current_url}: recognized empty page")
    current = current_year.articles if current_year else []
    articles = current + previous_year.articles
    retain_previous(articles, previous, today)
    retained_count = len(articles) - len(current) - len(previous_year.articles)
    selected = select_articles(articles)
    feed = render_rss(selected, current_url if current else page_url(year - 1))

    # Replace only after both source responses and the previous feed are validated.
    if not output.exists() or output.read_bytes() != feed:
        with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as temporary:
            temp_path = Path(temporary.name)
            try:
                temporary.write(feed)
                temporary.close()
                os.replace(temp_path, output)
            finally:
                temp_path.unlink(missing_ok=True)
    print(
        f"{output}: {len(selected)} items "
        f"(current={len(current)}, previous={len(previous_year.articles)}, retained={retained_count})"
    )
    return selected


if __name__ == "__main__":
    generate()
