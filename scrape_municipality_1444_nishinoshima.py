import json, re, time
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from urllib.request import Request, build_opener, HTTPCookieProcessor, HTTPRedirectHandler
from http.cookiejar import CookieJar
from urllib.parse import urljoin, urlparse
from xml.etree.ElementTree import parse, Element, SubElement, ElementTree
from pathlib import Path
from lxml import html

SOURCE_URL = 'https://www.town.nishinoshima.shimane.jp/news/'
DATA_URL = 'https://www.town.nishinoshima.shimane.jp/news/'
OUTPUT_FILE = 'municipality-1444-nishinoshima.xml'
CHANNEL_TITLE = '1444_島根県西ノ島町'
ALLOWED_DOMAIN = urlparse(SOURCE_URL).netloc
MAX_ITEMS = 30
JST = timezone(timedelta(hours=9))
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = build_opener(NoRedirect(), HTTPCookieProcessor(CookieJar()))

def normalize(text):
    return re.sub(r"\s+", " ", (text or "").replace("\u00ad", "")).strip()

def fetch(url):
    for attempt in range(4):
        try:
            request = Request(url, headers={"User-Agent":"Mozilla/5.0", "Accept":"application/json,text/html;q=0.9,*/*;q=0.8", "Referer":SOURCE_URL})
            with OPENER.open(request, timeout=60) as response:
                if response.status != 200 or response.url != url:
                    raise RuntimeError("Unexpected HTTP status or final URL")
                return response.read().decode("utf-8-sig")
        except Exception:
            if attempt == 3: raise
            time.sleep(2 ** attempt)

def one(node, xpath):
    nodes = node.xpath(xpath)
    if len(nodes) != 1: raise RuntimeError("Official news structure changed: " + xpath)
    return nodes[0]

def official_date(text):
    match = re.fullmatch(r"(20\d{2})年\s*(\d{1,2})月\s*(\d{1,2})日", normalize(text))
    if not match: raise RuntimeError("Official date missing: " + text)
    return datetime(*map(int, match.groups()), tzinfo=JST)

def add(items, title, href, date, description=""):
    title = normalize(title)
    if not title or not href: raise RuntimeError("Missing article title or URL")
    url = urljoin(SOURCE_URL, href)
    if urlparse(url).scheme not in {"http","https"} or urlparse(url).netloc != ALLOWED_DOMAIN:
        raise RuntimeError("Unexpected article URL: " + url)
    if date is not None and (date.tzinfo is None or date > datetime.now(JST)):
        raise RuntimeError("Invalid publication date")
    if url not in items: items[url] = (date, title, url, description)

def article_url(href):
    if not re.fullmatch(r"(?:/news/|" + re.escape(SOURCE_URL) + r")[1-9][0-9]*", href or ""):
        raise RuntimeError("Missing or invalid article URL")
    return urljoin(SOURCE_URL, href)


def detail_title(url, day):
    doc = html.fromstring(fetch(url).encode("utf-8"))
    crumb = one(doc, '//*[@id="breadCrumb"]/div/p[not(@class)]')
    if article_url(one(crumb, './a[last()]').get('href')) != url:
        raise RuntimeError("Article identity mismatch")
    for link in doc.xpath('//link[@rel="canonical"]'):
        if article_url(link.get('href')) != url:
            raise RuntimeError("Canonical mismatch")
    box = one(doc, '//*[@id="mainInner"]/header[@class="contentHeader"]/div[@class="contentTitle clearfix"]')
    heading = one(box, './h1')
    if heading is not one(doc, '//h1') or len(heading):
        raise RuntimeError("Ambiguous article title")
    if official_date(one(box, './p[@class="date"]').text_content()) != day:
        raise RuntimeError("Article date mismatch")
    title = normalize(heading.text)
    if not title or "\ufffd" in title:
        raise RuntimeError("Empty or invalid article title")
    return title


def read_rows(text):
    doc = html.fromstring(text.encode("utf-8"))
    if not re.search(r"</ul\s*>", text, re.I) or not re.search(r"</html\s*>", text, re.I):
        raise RuntimeError("Incomplete news page")
    listing = one(doc, '//*[@id="mainInner"]/div[@class="contentBody"]/ul[@class="pageList p-def-tree-list"]')
    nodes = doc.xpath('//li[contains(concat(" ",normalize-space(@class)," ")," pagelist-item ")]')
    if not nodes or nodes != listing.xpath('./*') or listing.xpath('./text()[normalize-space()]'):
        raise RuntimeError("Official news rows missing or ambiguous")
    rows = {}
    for node in nodes:
        a = one(one(node, './span[@class="title"]'), './a')
        day = official_date(one(node, './span[@class="date"]').text_content())
        url = article_url(a.get('href'))
        if day > datetime.now(JST):
            raise RuntimeError("Invalid publication date")
        title = normalize(a.text_content())
        if url in rows and rows[url] != (title, day):
            raise RuntimeError("Inconsistent duplicate article")
        rows[url] = (title, day)
    return doc, rows


def pager(doc, number):
    navs = doc.xpath('//nav[contains(concat(" ",normalize-space(@class)," ")," pagination ")]')
    if not navs and number == 1:
        if doc.xpath('//a[@rel="next" or @rel="prev" or contains(@href,"?page=")] | //span[contains(concat(" ",normalize-space(@class)," ")," current ")]'):
            raise RuntimeError("Unrecognized pagination")
        return False
    if len(navs) != 1:
        raise RuntimeError("Missing or ambiguous pagination")
    nav = navs[0]
    current = one(nav, './/span[contains(concat(" ",normalize-space(@class)," ")," current ")]')
    if normalize(current.text_content()) != str(number):
        raise RuntimeError("Wrong page")
    if number == 1 and nav.xpath('.//a[@rel="prev" or @href="/news/" or @href="/news/?page=1"]'):
        raise RuntimeError("Unexpected previous page")
    for a in nav.xpath('.//a'):
        href = a.get('href', '')
        if href == '/news/' and number == 2:
            target = 1
        elif re.fullmatch(r'/news/[?]page=[1-9][0-9]*', href):
            target = int(href.split('=')[1])
        else:
            raise RuntimeError("Unexpected pagination URL")
        label = normalize(a.text_content())
        if target == number or (label.isdecimal() and int(label) != target):
            raise RuntimeError("Contradictory page link")
        if a.get('rel') == 'prev' and target != number - 1:
            raise RuntimeError("Wrong previous link")
    links = nav.xpath('.//a[@rel="next"]')
    if any(a.get('href') != f"/news/?page={number + 1}" for a in links):
        raise RuntimeError("Unexpected pagination URL")
    if not links and (number == 1 or any(int(url.split('=')[1]) > number
            for url in nav.xpath('.//a[contains(@href,"?page=")]/@href'))):
        raise RuntimeError("Missing next link")
    return bool(links)


def verify_change(doc, rows):
    more = pager(doc, 1)
    path = Path(OUTPUT_FILE)
    if not path.exists():
        return
    channel = parse(path).getroot().find('channel')
    if channel is None or channel.findtext('link') != SOURCE_URL:
        raise RuntimeError("Unexpected baseline channel")
    previous = [item.findtext('guid') for item in channel.findall('item')]
    if not previous or not all(previous) or len(set(previous)) != len(previous):
        raise RuntimeError("Invalid baseline GUIDs")
    prior = set(previous)
    new = list(rows)[:MAX_ITEMS]
    removed = prior.difference(new)
    if len(new) >= len(previous) and len(removed) * 2 <= len(previous):
        return
    check_doc, check = read_rows(fetch(DATA_URL))
    if list(check.items()) != list(rows.items()) or pager(check_doc, 1) != more:
        raise RuntimeError("List changed during verification")
    if len(new) >= len(previous):
        return
    if not more:
        if len(removed) * 2 >= len(previous):
            raise RuntimeError("Large loss without pagination evidence")
        return
    # Compare page sizes only when page 2 is also a non-final page.
    second_doc, second = read_rows(fetch(SOURCE_URL + "?page=2"))
    continuing = pager(second_doc, 2)
    if set(rows).intersection(second):
        raise RuntimeError("Overlapping pages")
    if len(second) > len(rows) or (continuing and len(second) != len(rows)):
        raise RuntimeError("Inconsistent page sizes")
    if len(removed) * 2 >= len(previous):
        # A middle page has limited capacity. A final page has no later
        # page to explain additional missing items.
        capacity = min(len(rows), len(removed)) if continuing else len(removed)
        required = max(2, (capacity + 1) // 2)
        moved = len(removed.intersection(second))
        if moved < required:
            raise RuntimeError(f"Insufficient displaced articles: {moved}/{required}")


def parse_source(text, items):
    doc, rows = read_rows(text)
    verify_change(doc, rows)
    for url, (title, day) in rows.items():
        add(items, title or detail_title(url, day), url, day)


def main():
    if DATA_URL != SOURCE_URL: fetch(SOURCE_URL)
    items = {}
    parse_source(fetch(DATA_URL), items)
    if not items: raise RuntimeError("No articles found; existing RSS preserved")
    # Preserve the official list order, including entries with no usable date.
    rows = list(items.values())[:MAX_ITEMS]
    rss = Element("rss", version="2.0")
    channel = SubElement(rss, "channel")
    SubElement(channel, "title").text = CHANNEL_TITLE
    SubElement(channel, "link").text = SOURCE_URL
    SubElement(channel, "description").text = CHANNEL_TITLE + " GitHub generated RSS"
    for date, title, url, description in rows:
        item = SubElement(channel, "item")
        SubElement(item, "title").text = title
        SubElement(item, "link").text = url
        SubElement(item, "guid", isPermaLink="true").text = url
        if date is not None: SubElement(item, "pubDate").text = format_datetime(date)
        if description: SubElement(item, "description").text = description
    temp = Path(OUTPUT_FILE + ".tmp")
    ElementTree(rss).write(temp, encoding="utf-8", xml_declaration=True)
    temp.replace(OUTPUT_FILE)
    print(OUTPUT_FILE, len(rows))

if __name__ == "__main__": main()
