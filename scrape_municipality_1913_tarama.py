import json
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urldefrag, urljoin, urlparse
from urllib.request import Request, urlopen
from xml.etree.ElementTree import Element, ElementTree, SubElement, parse

SOURCE_URL = 'https://www.vill.tarama.okinawa.jp/news/'
OUTPUT_FILE = 'municipality-1913-tarama.xml'
CHANNEL_TITLE = '1913_【GH】沖縄県多良間村 新着情報'
JST = timezone(timedelta(hours=9))
MAX_ITEMS = 30
YEARS_URL = "https://www.vill.tarama.okinawa.jp/common/json/news-years.json"
DATA_URL_TEMPLATE = "https://www.vill.tarama.okinawa.jp/common/json/news-{year}.json"


def fetch_url(url):
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=40) as response:
                if urlparse(response.url).netloc != urlparse(SOURCE_URL).netloc:
                    raise RuntimeError("Unexpected source redirect")
                return response.read()
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def latest_year():
    years = json.loads(fetch_url(YEARS_URL).decode("utf-8-sig"))
    if not isinstance(years, list) or not years or not all(re.fullmatch(r"[0-9]{4}", str(year)) for year in years):
        raise RuntimeError("Official year list changed")
    return max(int(year) for year in years)


def fetch_articles(year):
    url = DATA_URL_TEMPLATE.format(year=year)
    try:
        data = json.loads(fetch_url(url).decode("utf-8-sig"))
    except ValueError as error:
        raise RuntimeError(f"Invalid official JSON: {url}") from error
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"Empty or unexpected official article list: {url}")
    records = {}
    for index, article in enumerate(data, 1):
        if not isinstance(article, dict) or not all(
            isinstance(article.get(field), str) and article[field].strip()
            for field in ("title", "permalink", "date")
        ):
            raise RuntimeError(f"Missing or invalid fields in {url}, row {index}")
        title = re.sub(r"\s+", " ", article["title"]).strip()
        try:
            link = urldefrag(urljoin(SOURCE_URL, article["permalink"].strip())).url
            parsed = urlparse(link)
            published = datetime.strptime(article["date"], "%Y年%m月%d日").replace(tzinfo=JST)
        except ValueError as error:
            raise RuntimeError(f"Invalid article URL or date in {url}, row {index}") from error
        if (parsed.netloc != urlparse(SOURCE_URL).netloc or parsed.scheme not in ("https", "http")
                or (parsed.path.rstrip("/") in ("", "/news") and not parsed.query)):
            raise RuntimeError(f"Invalid article URL in {url}, row {index}")
        if link not in records or published > records[link][0]:
            records[link] = (published, title)
    return records


def read_existing(output):
    try:
        rss = parse(output).getroot()
    except FileNotFoundError:
        return {}
    channels = rss.findall("channel")
    if (rss.tag != "rss" or len(channels) != 1
            or channels[0].findtext("title") != CHANNEL_TITLE
            or channels[0].findtext("link") != SOURCE_URL):
        raise RuntimeError(f"Unexpected existing RSS channel: {output}")
    items = channels[0].findall("item")
    if not items:
        raise RuntimeError(f"No items in existing RSS: {output}")

    records = {}
    for item in items:
        link = item.findtext("link")
        if not link or item.findtext("guid") != link or link in records or not item.findtext("title"):
            raise RuntimeError(f"Missing or duplicate item identity in existing RSS: {output}")
        published = parsedate_to_datetime(item.findtext("pubDate", ""))
        if published.tzinfo is None:
            raise RuntimeError(f"Missing item timezone in existing RSS: {output}")
        records[link] = (published.astimezone(JST), item)
    return records


def check_latest_articles(year, latest, existing):
    current = {link: published for link, (published, _) in latest.items() if published.year == year}
    if not current:
        raise RuntimeError(f"Official {year} JSON has no articles dated in {year}")
    missing = [published for link, (published, _) in existing.items()
               if published.year == year and link not in current]
    if len(current) >= len(missing):
        return
    # A shorter recent window can advance while older items remain in the RSS.
    # A singleton or a gap within the window is insufficient evidence of normal turnover.
    if len(current) >= 2 and max(missing) < min(current.values()):
        print(f"Official {year} lists {len(current)} recent articles; retaining older items")
        return
    raise RuntimeError(f"Sharp drop in official {year} articles: {len(current)} received, "
                       f"{len(missing)} existing articles missing")


def main():
    output = Path(OUTPUT_FILE)
    existing = read_existing(output)
    existing_years = {published.year for published, _ in existing.values()}
    year = latest_year()
    if existing_years and year < max(existing_years):
        raise RuntimeError(f"Official year list moved backwards to {year}")

    articles = fetch_articles(year)
    check_latest_articles(year, articles, existing)
    # Fetch the preceding year when it is represented in the feed, even if the index drops it.
    # This keeps the current feed scope and avoids reintroducing older, unpublished history.
    if year - 1 in existing_years:
        try:
            for link, article in fetch_articles(year - 1).items():
                old = existing.get(link)
                if old and old[0].year == year and article[0].year < year:
                    continue
                articles.setdefault(link, article)
        except HTTPError as error:
            if error.code not in (404, 410):
                raise
            print(f"Official {year - 1} archive unavailable (HTTP {error.code}); retaining existing items")

    records = {}
    for link, (published, title) in articles.items():
        old = existing.get(link)
        if old is None:
            item = Element("item")
            SubElement(item, "title").text = title
            SubElement(item, "link").text = link
            SubElement(item, "guid", isPermaLink="true").text = link
            SubElement(item, "pubDate").text = format_datetime(published)
        else:
            old_date, item = old
            item.find("title").text = title
            if published != old_date:
                item.find("pubDate").text = format_datetime(published)
        records[link] = (published, item)
    for link, record in existing.items():
        records.setdefault(link, record)

    newest = sorted(records.values(), key=lambda record: record[0], reverse=True)[:MAX_ITEMS]
    rss = Element("rss", version="2.0")
    channel = SubElement(rss, "channel")
    SubElement(channel, "title").text = CHANNEL_TITLE
    SubElement(channel, "link").text = SOURCE_URL
    SubElement(channel, "description").text = CHANNEL_TITLE + " 公式新着情報（GitHub生成RSS）"
    channel.extend(item for _, item in newest)
    tmp = output.with_suffix(output.suffix + ".tmp")
    ElementTree(rss).write(tmp, encoding="utf-8", xml_declaration=True)
    tmp.replace(output)
    print(f"{output}: {len(newest)} articles")


if __name__ == "__main__":
    main()
