import json, re, time
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime, parsedate_to_datetime
from urllib.request import Request, urlopen
from urllib.parse import urljoin, urlparse
from xml.etree.ElementTree import Element, SubElement, ElementTree
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from lxml import html

SOURCES = ['https://www.city.murayama.lg.jp/', 'https://www.city.murayama.lg.jp/allNewsList.html']
SOURCE_URL = SOURCES[0]
OUTPUT_FILE = 'municipality-0335-murayama.xml'
CHANNEL_TITLE = '0335_山形県村山市'
ALLOWED_DOMAIN = urlparse(SOURCE_URL).netloc
MAX_ITEMS = 30
JST = timezone(timedelta(hours=9))

ALLOWED_ARTICLE_DOMAINS = {ALLOWED_DOMAIN}

def normalize(text):
    return re.sub(r"\s+", " ", (text or "").replace("\u00ad", "")).strip()

def fetch(url):
    for attempt in range(4):
        try:
            with urlopen(Request(url, headers={"User-Agent":"Mozilla/5.0"}), timeout=60) as response:
                if urlparse(response.url).netloc != ALLOWED_DOMAIN:
                    raise RuntimeError("Unexpected redirect domain")
                return response.read().decode("utf-8")
        except Exception:
            if attempt == 3: raise
            time.sleep(2 ** attempt)

def official_date(text):
    text = normalize(text)
    jp = re.search(r"(令和|平成)?(元|\d{1,4})年\s*(\d{1,2})月\s*(\d{1,2})日", text)
    numeric = re.fullmatch(r"(20\d{2})[./-](\d{1,2})[./-](\d{1,2})", text)
    if jp:
        era,y,m,d = jp.groups()
        y = 1 if y == "元" else int(y)
        y += {"令和":2018,"平成":1988,None:0}[era]
        return datetime(y,int(m),int(d),tzinfo=JST)
    if numeric: return datetime(*map(int,numeric.groups()),tzinfo=JST)
    raise RuntimeError("Official article date not found")

def add(items, title, href, date, source_url):
    title = normalize(title)
    url = urljoin(source_url,href)
    if not title or not href: raise RuntimeError("Missing article title or URL")
    if urlparse(url).scheme not in {"http","https"} or urlparse(url).netloc not in ALLOWED_ARTICLE_DOMAINS:
        raise RuntimeError("Unexpected article URL")
    if date.date() > datetime.now(JST).date(): return
    if url not in items or items[url][0] < date: items[url] = (date,title,url)

def one(node, xpath):
    found = node.xpath(xpath)
    if len(found)!=1: raise RuntimeError("Official news structure changed")
    return found[0]

def is_empty_news_list(tree):
    sections = tree.xpath('//div[@id="main-nosub"]')
    return len(sections) == 1 and bool(sections[0].xpath(
        'self::div[count(*)=4 and not(text()[normalize-space(.)])]'
        '[div[@class="guidance"]/a[@id="CONT"]]'
        '[div[@class="h1bg"]/div/h1[normalize-space(.)="新着情報一覧"]]'
        '[div[@class="guidance"]/img[@alt="本文ここまで"]]'
        '/p[not(*) and normalize-space(.)="新着情報はありません。"]'
    ))

def parse_source(text,source_url,items):
    tree=html.fromstring(text.encode("utf-8"))
    if source_url==SOURCE_URL:
        # The official top-page news panel has titles/links but no listed dates.
        anchors=tree.xpath('//div[@id="tab02"]/div[@class="top-info"]/a[@href]')
        if not anchors: raise RuntimeError("Official top-page news panel not found")
        pending=[]
        for a in anchors:
            title=normalize(a.text_content())
            url=urljoin(source_url,a.get('href'))
            if not title or urlparse(url).scheme not in {'http','https'} or urlparse(url).netloc!=ALLOWED_DOMAIN:
                raise RuntimeError("Unexpected official article link")
            pending.append((title,url))
        def dated_article(row):
            title,url=row
            article=html.fromstring(fetch(url).encode("utf-8"))
            stamp=one(article,'//div[contains(concat(" ",normalize-space(@class)," ")," update ")]/p')
            if not normalize(stamp.text_content()).startswith('更新日：'): raise RuntimeError("Official article update date not found")
            return title,url,official_date(stamp.text_content())
        with ThreadPoolExecutor(max_workers=5) as executor:
            dated=list(executor.map(dated_article,pending))
        for title,url,date in dated: add(items,title,url,date,source_url)
    else:
        nodes=tree.xpath('//div[@id="main-nosub"]/ul[@class="info-list clearfix"]/li')
        if not nodes:
            if source_url == SOURCES[1] and is_empty_news_list(tree):
                return True
            raise RuntimeError("Official dated news list not found")
        for node in nodes:
            a=one(node,'./span/a[@href]')
            date=official_date(one(node,'./span[@class="date"]').text_content())
            add(items,a.text_content(),a.get('href'),date,source_url)
    return False

def carry_forward_published_items(items):
    previous = Path(OUTPUT_FILE)
    if not previous.exists():
        return items
    root = ElementTree(file=previous).getroot()
    if root.tag != "rss":
        raise RuntimeError("Unexpected existing RSS root")
    channels = root.findall("channel")
    if len(channels) != 1:
        raise RuntimeError("Expected exactly one existing RSS channel")
    channel = channels[0]
    if channel.findtext("title") != CHANNEL_TITLE or channel.findtext("link") != SOURCE_URL:
        raise RuntimeError("Unexpected existing RSS channel title or link")
    entries = channel.findall("item")
    if not entries:
        raise RuntimeError("Existing RSS channel has no items")

    published = {}
    for item in entries:
        url = item.findtext("link")
        title = item.findtext("title")
        stamp = item.findtext("pubDate")
        if not url or not normalize(title) or not stamp or item.findtext("guid") != url:
            raise RuntimeError("Unexpected existing RSS item")
        parsed_url = urlparse(url)
        if not parsed_url.scheme or not parsed_url.netloc or any(char.isspace() for char in url):
            raise RuntimeError("Invalid existing RSS item link")
        try:
            date = parsedate_to_datetime(stamp)
        except ValueError as exc:
            raise RuntimeError("Invalid existing RSS item pubDate") from exc
        if date.tzinfo is None:
            raise RuntimeError("Invalid existing RSS item pubDate")
        add(published, title, url, date, SOURCE_URL)
    published.update(items)
    return published

def main():
    items={}
    top_url, list_url = SOURCES
    parse_source(fetch(top_url), top_url, items)
    empty_list = parse_source(fetch(list_url), list_url, items)
    if not items: raise RuntimeError("No dated articles found; existing RSS preserved")
    if empty_list:
        # The top panel omits some articles that are still in the published feed.
        items = carry_forward_published_items(items)
    rows=sorted(items.values(),key=lambda row:row[0],reverse=True)[:MAX_ITEMS]
    rss=Element("rss",version="2.0")
    channel=SubElement(rss,"channel")
    SubElement(channel,"title").text=CHANNEL_TITLE
    SubElement(channel,"link").text=SOURCE_URL
    SubElement(channel,"description").text=CHANNEL_TITLE+" GitHub generated RSS"
    for date,title,url in rows:
        item=SubElement(channel,"item")
        SubElement(item,"title").text=title
        SubElement(item,"link").text=url
        SubElement(item,"guid",isPermaLink="true").text=url
        SubElement(item,"pubDate").text=format_datetime(date)
    temp=Path(OUTPUT_FILE+".tmp")
    ElementTree(rss).write(temp,encoding="utf-8",xml_declaration=True)
    temp.replace(OUTPUT_FILE)
    print(OUTPUT_FILE,len(rows))

if __name__ == "__main__": main()

