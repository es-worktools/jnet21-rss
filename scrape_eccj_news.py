import hashlib
import re
import tempfile
import unicodedata
from collections import Counter
from datetime import date, datetime, time, timedelta
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urljoin
from xml.etree.ElementTree import Element, ElementTree, SubElement, parse
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

SOURCE_URL = "https://www.eccj.or.jp/whatsnewj/"
RECRUIT_URL = "https://www.eccj.or.jp/recruit/index.html"
OUTPUT_FILE = "eccj-news.xml"
HEADERS = {"User-Agent": "Mozilla/5.0"}
LIMIT = 30
JST = ZoneInfo("Asia/Tokyo")
GUID_PREFIX = "urn:eccj-news:"
DATE_PATTERN = re.compile(r"\[(\d{1,2})\s*[/\-]\s*(\d{1,2})\]")
CAPTION_PATTERN = re.compile(
    r"(?:(?:令和\s*(?P<reiwa>元|\d{1,2})\s*年)"
    r"(?:\s*\(\s*(?P<western>20\d{2})\s*年?\s*\))?"
    r"|(?P<western_only>20\d{2})\s*年)"
    r"\s*(?P<month>\d{1,2})\s*月\s*(?:の\s*)?新着情報"
)
AUXILIARY_LINKS = {"ホームページ", "こちら", "ホームページをご覧ください。", "新着情報トップ"}


class Article(NamedTuple):
    day: date
    title: str
    url: str
    guid: str

    @property
    def date_and_url(self):
        return self.day, self.url


def normalize(text):
    return unicodedata.normalize("NFKC", text).strip()


def section_month(table):
    caption = table.find("caption", recursive=False)
    text = normalize(caption.get_text(" ", strip=True)) if caption else ""
    match = CAPTION_PATTERN.fullmatch(text)
    if match is None:
        raise ValueError(f"月見出しを認識できません: {text!r}")
    era = match["reiwa"]
    western = match["western"] or match["western_only"]
    reiwa_year = 2018 + (1 if era == "元" else int(era)) if era else None
    if reiwa_year is not None and western and reiwa_year != int(western):
        raise ValueError(f"月見出しの西暦と和暦が一致しません: {text}")
    return date(int(western) if western else reiwa_year, int(match["month"]), 1)


def publication_window(soup, sections, today):
    # トップの月別リンクで、月表が欠けている月に月別ページがあるかを照合する。
    navigation = soup.select("table.year-month")
    if len(navigation) != 1 or not 1 <= len(sections) <= 3:
        raise ValueError(f"月別一覧の構成が異常です: 月表{len(sections)} / 索引{len(navigation)}")
    archive = set()
    for anchor in navigation[0].find_all("a", href=True):
        match = re.fullmatch(r"(\d{2})(0[1-9]|1[0-2])\.html", anchor["href"])
        if match:
            if normalize(anchor.get_text(strip=True)) != f"{int(match[2])}月":
                raise ValueError(f"月別リンクの月が一致しません: {anchor['href']}")
            archive.add(date(2000 + int(match[1]), int(match[2]), 1))

    newest = sections[0]
    if newest > today or not set(sections) <= archive or max(archive) != newest:
        raise ValueError(f"月表と月別リンクが一致しません: 最新月 {newest}")

    third_month = newest
    for _ in range(2):
        third_month = (third_month - timedelta(days=1)).replace(day=1)
    oldest = min(sections[-1], third_month)
    if missing := {month for month in archive - set(sections) if month >= oldest}:
        raise ValueError(f"月別リンクがある月の表がありません: {sorted(missing)}")
    month = newest
    while month >= oldest:
        if month not in archive:
            if month >= third_month:
                url = urljoin(SOURCE_URL, f"{month:%y%m}.html")
                response = requests.get(url, headers=HEADERS, timeout=60, allow_redirects=False)
                if response.status_code != 404:
                    raise ValueError(f"月別ページの未掲載を確認できません: {url} HTTP {response.status_code}")
            print(f"月別リンク・月表ともに掲載なし: {month:%Y/%m}")
        month = (month - timedelta(days=1)).replace(day=1)
    return oldest, newest


def item_guid(day, title, url):
    payload = f"{day:%Y/%m/%d}|{title}|{url}".encode("utf-8")
    return GUID_PREFIX + hashlib.sha256(payload).hexdigest()


def article_link(heading, row, anchor_id, day, title):
    link = heading.find("a", href=True)
    if link is None:
        link = heading.find_next("a", href=True)
        if link is not None and link.find_parent("tr") is not row:
            return None
    if link is None or not link["href"] or link["href"].startswith("#"):
        return None

    url = urljoin(SOURCE_URL, link["href"])
    label = link.get_text(" ", strip=True)
    if label in AUXILIARY_LINKS:
        return None

    # 公募本文の共通リンクは記事行のアンカーに置き換える。
    # 11/26の予告は、共通リンクが見出しに移動しても同じ記事URLを使う。
    if label == "人材公募のページ" or (anchor_id == "261126" and url == RECRUIT_URL):
        if (
            "エネルギー使用合理化専門員登録" in title
            and "公募" in title
            and url == RECRUIT_URL
            and re.fullmatch(rf"{day:%y%m%d}[a-z]?", anchor_id)
        ):
            return urljoin(SOURCE_URL, f"index.html#{anchor_id}")
        if label == "人材公募のページ":
            return None
    return url


def parse_source(html, today):
    soup = BeautifulSoup(html, "html.parser")
    sections = []
    articles = {}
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
            date_cell, article_cell = cells
            text = normalize(date_cell.get_text(" ", strip=True))
            match = DATE_PATTERN.fullmatch(text)
            if match is None or int(match[1]) != section.month:
                raise ValueError(f"月見出しと記事日付が不一致または日付形式が不明: {section} / {text!r}")
            day = date(section.year, section.month, int(match[2]))
            anchor = date_cell.find("a", id=True)
            anchor_id = anchor["id"] if anchor else ""
            if day > today or (
                re.fullmatch(r"\d{6}[a-z]?", anchor_id) and anchor_id[:6] != f"{day:%y%m%d}"
            ):
                raise ValueError(f"記事日付または日付アンカーが異常です: {day} / {anchor_id}")
            heading = article_cell.find(["h1", "h2", "h3", "h4"])
            title = re.sub(r"\s+", " ", heading.get_text(" ", strip=True)).strip() if heading else ""
            if not title:
                raise ValueError(f"記事行の見出しがありません: {day}")
            if url := article_link(heading, row, anchor_id, day, title):
                guid = item_guid(day, title, url)
                articles[guid] = Article(day, title, url, guid)

    oldest, newest = publication_window(soup, sections, today)
    if not articles:
        raise ValueError("RSSの取得件数が0件です")
    return list(articles.values()), sections, oldest, newest


def recover_date(entry, guid, title, url, today):
    if published := entry.findtext("pubDate"):
        try:
            day = parsedate_to_datetime(published).date()
        except (ValueError, AttributeError) as exc:
            raise ValueError(f"既存RSSの掲載日が不正です: {guid} / {title}") from exc
        if date(2000, 1, 1) <= day <= today:
            return day
        raise ValueError(f"既存RSSの掲載日が範囲外です: {guid} / {title}")

    # 旧形式に掲載日はない。西暦2桁の旧対応範囲まで照合し、
    # 長い休止を挟んだ記事も、日付を確認してから掲載期間を判定する。
    one_day = timedelta(days=1)
    day = today
    while day >= date(2000, 1, 1):
        if item_guid(day, title, url) == guid:
            return day
        day -= one_day
    raise ValueError(f"既存記事の掲載日をGUIDから確認できません: {guid} / {title}")


def previous_articles(output, current, today):
    if not output.exists():
        return []
    root = parse(output).getroot()
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise ValueError("既存RSSの形式を確認できません")
    known = {item.guid: item for item in current}
    previous = {}
    for entry in channel.findall("item"):
        guid, title, url = (entry.findtext(field) for field in ("guid", "title", "link"))
        if not title or not url or not guid or not re.fullmatch(r"urn:eccj-news:[0-9a-f]{64}", guid):
            raise ValueError(f"既存RSSのGUID・タイトル・URLが不正です: {guid} / {title}")
        if guid in previous:
            raise ValueError(f"既存RSSのGUIDが重複しています: {guid}")
        known_item = known.get(guid)
        if known_item and (known_item.title, known_item.url) == (title, url):
            day = known_item.day
        else:
            day = recover_date(entry, guid, title, url, today)
        previous[guid] = Article(day, title, url, guid)
    return list(previous.values())


def reconcile(current, previous, sections, oldest, newest):
    for item in previous:
        month = item.day.replace(day=1)
        if month > newest or (oldest <= month and month not in sections):
            raise ValueError(f"既存RSSに記事がある月の表がありません: {item.day} / {item.title}")

    # 同日・同一URLで双方が1件に特定できる表題訂正は既存GUIDを引き継ぐ。
    # 複数候補があるときは、別記事を誤って統合しないよう元のGUIDで照合する。
    current_counts = Counter(item.date_and_url for item in current)
    previous_counts = Counter(item.date_and_url for item in previous)
    by_date_and_url = {item.date_and_url: item for item in previous}
    previous_guids = {item.guid for item in previous}
    for index, item in enumerate(current):
        key = item.date_and_url
        if item.guid not in previous_guids and current_counts[key] == previous_counts[key] == 1:
            old = by_date_and_url[key]
            current[index] = item._replace(guid=old.guid)
            if old.title != item.title:
                print(f"同日・同一URLの表題訂正を同じGUIDで反映: {item.day} / {old.title} → {item.title}")

    current_guids = {item.guid for item in current}
    retained = []
    for item in previous:
        if item.guid in current_guids:
            continue
        if item.day >= oldest:
            retained.append(item)
            print(f"掲載期間内の未掲載記事を保全: {item.day} / {item.title}")
        else:
            print(f"公式一覧の掲載期間を過ぎた記事: {item.day} / {item.title}")

    # 枠が足りない場合は公式で現在確認できる記事を優先する。
    current.sort(key=lambda item: item.day, reverse=True)
    retained.sort(key=lambda item: item.day, reverse=True)
    if len(current) + len(retained) > LIMIT:
        print(f"RSS上限{LIMIT}件: 公式掲載 {len(current)}件 / 保全候補 {len(retained)}件")
    selected = (current + retained)[:LIMIT]
    return sorted(selected, key=lambda item: item.day, reverse=True)


def update_rss(html, output, today):
    current, sections, oldest, newest = parse_source(html, today)
    previous = previous_articles(output, current, today)
    articles = reconcile(current, previous, sections, oldest, newest)

    rss = Element("rss", version="2.0")
    channel = SubElement(rss, "channel")
    SubElement(channel, "title").text = "省エネルギーセンター 新着情報"
    SubElement(channel, "link").text = SOURCE_URL
    SubElement(channel, "description").text = "一般財団法人省エネルギーセンター 新着情報"
    for article in articles:
        item = SubElement(channel, "item")
        SubElement(item, "title").text = article.title
        SubElement(item, "link").text = article.url
        SubElement(item, "guid").text = article.guid
        # 訂正後の表題から旧GUIDを逆算できないため、その場合に限り掲載日を保存する。
        if article.guid != item_guid(article.day, article.title, article.url):
            midnight = datetime.combine(article.day, time.min, tzinfo=JST)
            SubElement(item, "pubDate").text = format_datetime(midnight)

    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as temp:
        staging = Path(temp.name)
    try:
        ElementTree(rss).write(staging, encoding="utf-8", xml_declaration=True)
        staging.replace(output)
    finally:
        staging.unlink(missing_ok=True)
    print(output.name, len(articles))


def main():
    response = requests.get(SOURCE_URL, headers=HEADERS, timeout=60)
    response.raise_for_status()
    response.encoding = response.apparent_encoding
    today = datetime.now(JST).date()
    update_rss(response.text, Path(OUTPUT_FILE), today)


if __name__ == "__main__":
    main()
