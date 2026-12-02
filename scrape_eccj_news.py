import re
import hashlib
import tempfile
import unicodedata
from calendar import monthrange
from datetime import date, timedelta
from pathlib import Path
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin
from xml.etree.ElementTree import Element, SubElement, ElementTree, parse

SOURCE_URL = "https://www.eccj.or.jp/whatsnewj/"
OUTPUT_FILE = "eccj-news.xml"

HEADERS = {
    "User-Agent": "Mozilla/5.0"
}

response = requests.get(
    SOURCE_URL,
    headers=HEADERS,
    timeout=60,
)
response.raise_for_status()

response.encoding = response.apparent_encoding
soup = BeautifulSoup(response.text, "html.parser")

date_pattern = re.compile(r"\[(\d{1,2})\s*[/\-]\s*(\d{1,2})\]")
caption_pattern = re.compile(
    r"(?:(?:令和\s*(?P<reiwa>元|\d{1,2})\s*年)"
    r"(?:\s*\(\s*(?P<western>20\d{2})\s*年?\s*\))?"
    r"|(?P<western_only>20\d{2})\s*年)"
    r"\s*(?P<month>\d{1,2})\s*月\s*(?:の\s*)?新着情報"
)


def normalize(text):
    return unicodedata.normalize("NFKC", text).strip()


def section_month(table):
    caption = table.find("caption", recursive=False)
    text = normalize(caption.get_text(" ", strip=True)) if caption else ""
    match = caption_pattern.fullmatch(text)
    if match is None:
        raise ValueError(f"月見出しを認識できません: {text!r}")
    era = match["reiwa"]
    western = match["western"] or match["western_only"]
    reiwa_year = 2018 + (1 if era == "元" else int(era)) if era else None
    if reiwa_year is not None and western and reiwa_year != int(western):
        raise ValueError(f"月見出しの西暦と和暦が一致しません: {text}")
    year = int(western) if western else reiwa_year
    return date(year, int(match["month"]), 1)


def dated_rows(soup):
    sections = []
    result = []
    for table in soup.find_all("table", class_="whnew"):
        section = section_month(table)
        if sections and section >= sections[-1]:
            raise ValueError(f"月セクションの順序または重複が異常です: {section}")
        sections.append(section)
        rows = table.find_all("tr")
        if not rows:
            raise ValueError(f"月セクションに記事行がありません: {section}")
        for row in rows:
            cells = row.find_all("td", recursive=False)
            if len(cells) != 2:
                raise ValueError(f"記事行の列構成を認識できません: {section}")
            tag, article = cells
            text = normalize(tag.get_text(" ", strip=True))
            match = date_pattern.fullmatch(text)
            if match is None or int(match[1]) != section.month:
                raise ValueError(f"月見出しと記事日付が不一致または日付形式が不明: {section} / {text!r}")
            article_date = date(section.year, section.month, int(match[2]))
            anchor = tag.find("a", id=True)
            anchor_id = anchor["id"] if anchor else ""
            if (
                re.fullmatch(r"\d{6}[a-z]?", anchor_id)
                and anchor_id[:6] != article_date.strftime("%y%m%d")
            ):
                raise ValueError(f"記事日付と日付アンカーが一致しません: {article_date} / {anchor_id}")
            heading = article.find(["h1", "h2", "h3", "h4"])
            if heading is None:
                raise ValueError(f"記事行の見出しがありません: {article_date}")
            result.append((article_date, row, heading))
    # 公式一覧は直近3か月分の月別表を公開している。
    if len(sections) != 3:
        raise ValueError(f"月セクション数が想定外です: {len(sections)}")
    return sections, result


sections, rows = dated_rows(soup)
items = []
seen = set()

for article_date, row, heading in rows:
    current_year, month, day = article_date.year, article_date.month, article_date.day

    title = heading.get_text(
        " ",
        strip=True
    )

    title = re.sub(
        r"\s+",
        " ",
        title
    ).strip()

    if not title:
        continue

    # 見出し内にリンクがあればそれを使用
    a = heading.find(
        "a",
        href=True
    )

    # 見出し自体にリンクがない場合は、
    # その見出しの直後にある最初のリンクを取得
    if a is None:
        a = heading.find_next("a", href=True)
        if a is not None and a.find_parent("tr") is not row:
            a = None

    if a is None:
        continue

    href = a.get("href", "")

    if not href or href.startswith("#"):
        continue

    url = urljoin(
        SOURCE_URL,
        href
    )

    # 補助リンクを記事として拾わない
    link_title = a.get_text(
        " ",
        strip=True
    )

    if link_title in {
        "ホームページ",
        "こちら",
        "ホームページをご覧ください。",
        "人材公募のページ",
        "新着情報トップ",
    }:
        continue

    date_text = f"{current_year}/{month:02d}/{day:02d}"

    key = (
        date_text,
        title,
        url,
    )

    if key in seen:
        continue

    seen.add(key)

    items.append((article_date, title, url))


def item_guid(article_date, title, url):
    unique_text = f"{article_date:%Y/%m/%d}|{title}|{url}"
    return "urn:eccj-news:" + hashlib.sha256(unique_text.encode("utf-8")).hexdigest()


def recover_date(guid, title, url, last_date):
    # 既存RSSのGUIDは掲載日を含むが、RSS自体には掲載日がない。
    # 直近3か月の運用範囲より広い1年分で照合し、不明なら公開を止める。
    for offset in range(367):
        candidate = last_date - timedelta(days=offset)
        if item_guid(candidate, title, url) == guid:
            return candidate
    raise ValueError(f"既存記事の掲載日をGUIDから確認できません: {title}")


def preserve_recent_items(output, items, sections):
    if not items:
        raise ValueError("RSSの取得件数が0件です")
    if not output.exists():
        return

    root = parse(output).getroot()
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise ValueError("既存RSSの形式を確認できません")
    previous = channel.findall("item")
    known = {item_guid(*item): item for item in items}
    oldest_month = sections[-1]
    newest_month = sections[0]
    year, month = newest_month.year, newest_month.month
    last_day = date(year, month, monthrange(year, month)[1])
    previous_dates = []
    for entry in previous:
        guid, title, url = (entry.findtext(field) for field in ("guid", "title", "link"))
        if not all((guid, title, url)):
            raise ValueError("既存RSSにGUID・タイトル・URLの欠落があります")
        if guid in known:
            previous_dates.append(known[guid][0])
            continue
        article_date = recover_date(guid, title, url, last_day)
        previous_dates.append(article_date)
        if article_date >= oldest_month:
            items.append((article_date, title, url))
            known[guid] = items[-1]
            print(f"現行期間内の未掲載記事を保全: {article_date} {title}")
        else:
            print(f"公式一覧の掲載期間を過ぎた記事: {article_date} {title}")

    if previous_dates and max(previous_dates) < oldest_month:
        raise ValueError("前回のRSSと今回の掲載期間が連続していません")


output = Path(OUTPUT_FILE)
preserve_recent_items(output, items, sections)
items.sort(key=lambda item: item[0], reverse=True)

rss = Element(
    "rss",
    version="2.0"
)

channel = SubElement(
    rss,
    "channel"
)

SubElement(
    channel,
    "title"
).text = "省エネルギーセンター 新着情報"

SubElement(
    channel,
    "link"
).text = SOURCE_URL

SubElement(
    channel,
    "description"
).text = "一般財団法人省エネルギーセンター 新着情報"

for article_date, title, url in items[:30]:
    item = SubElement(channel, "item")
    SubElement(item, "title").text = title
    SubElement(item, "link").text = url
    SubElement(item, "guid").text = item_guid(article_date, title, url)

with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as temp:
    staging = Path(temp.name)
try:
    ElementTree(rss).write(staging, encoding="utf-8", xml_declaration=True)
    staging.replace(output)
finally:
    staging.unlink(missing_ok=True)

print(OUTPUT_FILE, len(items[:30]))
