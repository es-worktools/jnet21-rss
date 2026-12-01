"""Generate a feed from the dated main list on Hamatonbetsu's official site."""

import argparse
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import xml.etree.ElementTree as ET

from lxml import html


SOURCE_URL = "http://www.town.hamatonbetsu.hokkaido.jp/news/"
JST = timezone(timedelta(hours=9))
MAX_HTML_BYTES = 1_000_000
ARTICLE_ID = re.compile(r"news=([1-9][0-9]*)")
LIST_DATE = re.compile(r"\(([0-9]{4})\.([0-9]{2})\.([0-9]{2})\)")
SOURCE = urlsplit(SOURCE_URL)


@dataclass(frozen=True)
class Article:
    news_id: str
    title: str
    published: date
    url: str


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def download_list():
    request = Request(SOURCE_URL, headers={"User-Agent": "J-Net21 RSS monitor", "Accept": "text/html"})
    try:
        with build_opener(RejectRedirects).open(request, timeout=20) as response:
            print(f"HTTP {response.status} {response.url} ({response.headers.get_content_type()})")
            if response.status != 200 or response.headers.get_content_type() != "text/html":
                raise ValueError("Expected HTTP 200 with text/html")
            data = response.read(MAX_HTML_BYTES + 1)
    except HTTPError as error:
        location = error.headers.get("Location")
        redirect = f", Location: {location}" if location else ""
        raise ValueError(f"HTTP {error.code} fetching {SOURCE_URL}{redirect}") from error
    except URLError as error:
        raise ValueError(f"Could not fetch {SOURCE_URL}: {error.reason}") from error

    if len(data) > MAX_HTML_BYTES:
        raise ValueError("News list exceeds the response size limit")
    return data


def text_of(element):
    return re.sub(r"[ \t\r\n]+", " ", element.text_content()).strip()


def parse_list(data):
    source = data.decode("utf-8-sig")
    if not source.strip():
        raise ValueError("The news page is empty")
    if re.search(r"max_user_connections|SQLSTATE\[|mysqli_(?:connect|query)\(", source, re.I):
        raise ValueError("Database error in the news list")

    document = html.fromstring(source)
    main = document.xpath("//article//div[" + has_class("container_left") + "]")
    if len(main) != 1 or "新着情報一覧" not in [text_of(node) for node in main[0].xpath(".//h3")]:
        raise ValueError("The official news heading is missing or ambiguous")
    lists = main[0].xpath(".//ul[" + has_class("c-newsList") + "]")
    if len(lists) != 1 or not len(lists[0]):
        raise ValueError("The dated news list is missing, ambiguous, or empty")
    pager_links = main[0].xpath(".//div[" + has_class("pager") + "]//a/@href")
    if any(urljoin(SOURCE_URL, link) != urljoin(SOURCE_URL, "index.php?page=1") for link in pager_links):
        raise ValueError("The news list spans more than its first page")

    articles = {}
    for row in lists[0]:
        if not isinstance(row.tag, str):
            continue
        bodies = row.xpath("./div[" + has_class("c-newsList_item_body") + "]")
        if row.tag != "li" or len(bodies) != 1:
            raise ValueError("Unexpected markup in the news list")
        links = bodies[0].xpath("./a")
        if len(links) != 1 or not links[0].get("href"):
            raise ValueError("A news row must contain one article link")
        link = links[0]
        title = text_of(link)
        if not title or re.match(r"https?://", title, re.I):
            raise ValueError("A news row has no readable title")
        date_text = " ".join(bodies[0].xpath("./text()")).strip()
        match = LIST_DATE.fullmatch(date_text)
        if not match:
            raise ValueError(f"Invalid publication date for {title!r}: {date_text!r}")
        published = date(*(int(part) for part in match.groups()))
        url = urlsplit(urljoin(SOURCE_URL, link.get("href")))
        news_id = ARTICLE_ID.fullmatch(url.query)
        if (
            url.scheme not in {"http", "https"}
            or url.netloc != SOURCE.netloc
            or url.path != "/news/detail.php"
            or news_id is None
        ):
            raise ValueError(f"Unexpected article URL for {title!r}: {link.get('href')!r}")

        identifier = news_id[1]
        article = Article(identifier, title, published, url._replace(fragment="").geturl())
        if identifier in articles and articles[identifier] != article:
            raise ValueError(f"Conflicting rows for news ID {identifier}")
        articles[identifier] = article

    if not articles:
        raise ValueError("The news list contains no articles")
    return list(articles.values())


def has_class(name):
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


def render_rss(articles):
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = "北海道浜頓別町 新着情報"
    ET.SubElement(channel, "link").text = SOURCE_URL
    ET.SubElement(channel, "description").text = "浜頓別町公式サイトの新着情報一覧"
    ET.SubElement(channel, "language").text = "ja"
    for article in articles:
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = article.title
        ET.SubElement(item, "link").text = article.url
        ET.SubElement(item, "guid", isPermaLink="false").text = f"hamatonbetsu:news:{article.news_id}"
        ET.SubElement(item, "pubDate").text = format_datetime(
            datetime.combine(article.published, time.min, JST)
        )
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"


def write_rss(data, destination):
    articles = parse_list(data)
    xml = render_rss(articles)
    with NamedTemporaryFile(dir=destination.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(xml)
        except OSError:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"Generated {len(articles)} items at {destination}")
    return articles


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-html", type=Path, help="Validate a saved copy of the official list")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        data = args.input_html.read_bytes() if args.input_html else download_list()
        write_rss(data, args.output)
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
