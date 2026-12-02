import hashlib
import re
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from unicodedata import normalize
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree.ElementTree import Element, ElementTree, SubElement, parse, register_namespace
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

SOURCE_URL = "https://www.tec-lab.pref.gunma.jp/"
BASE_URL = "https://www.tec-lab.pref.gunma.jp/"
OUTPUT_FILE = "gunma-tec-news.xml"

MAX_ITEMS = 30
HISTORY_NS = "https://es-worktools.github.io/jnet21-rss/gunma-tec-history"
SEEN_TAG = f"{{{HISTORY_NS}}}seen"
DEADLINE_TAG = f"{{{HISTORY_NS}}}deadline"
register_namespace("gunma", HISTORY_NS)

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
    "公募",
    "募集",
    "参加企業",
    "支援",
    "受付開始",
    "申込受付",
    "補助金",
    "補助事業",
]

EXCLUDE_KEYWORDS = [
    "入札",
    "採用",
    "職員",
    "インターンシップ",
    "利用受付停止",
    "予約停止",
    "復旧",
]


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


def url_id(url):
    return hashlib.sha256("\0".join(url_key(url)).encode("utf-8")).hexdigest()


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

# A rolling publication window is used only if the site gives no usable deadline.
RECENT_DAYS = 30
POST_DATE = re.compile(r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})|"
                       r"(令和(?:元|\d+)年|\d{4}年)\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
DEADLINE_DATE = re.compile(
    r"(?<!\d)(?:(令和(?:元|\d+)年|\d{4}年)\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日"
    r"|(?<![\d./-])(?:(\d{4})[./-])?(\d{1,2})[./-](\d{1,2})(?![\d./-])"
)
DEADLINE_LABEL = re.compile(r"(?:応募|申込(?:み)?|申請|募集|受付|受付申込)(?:期間|締切(?:日|り)?|期限|〆切)")
FISCAL_YEAR = re.compile(r"((?:令和(?:元|\d+)|20\d{2})年)\s*度")
REISSUED = re.compile(r"再募集|(?:募集|応募|申込(?:み)?|受付)(?:を|の)?再開|(?:締切(?:日|り)?|期限|募集期間)(?:を|の)?延長")
CLOSED = re.compile(r"(?:募集|応募|申込(?:み)?|受付)(?:を|は)?(?:終了(?:しました)?|締め切りました)|募集停止")


def year_number(value):
    if value.startswith("令和"):
        number = value[2:-1]
        return 2019 if number == "元" else 2018 + int(number)
    return int(value.rstrip("年"))


def publication_date(text):
    match = POST_DATE.fullmatch(normalized(text))
    if not match:
        raise ValueError(f"Unexpected Gunma news publication date: {text}")
    year, month, day = match.groups()[:3] if match.group(1) else match.groups()[3:]
    return date(year_number(year), int(month), int(day))


def deadline_in(text, published):
    text = normalized(text)
    matches = list(DEADLINE_DATE.finditer(text))
    dates = []
    for index, match in enumerate(matches):
        explicit_year, month, day = match.groups()[:3] if match.group(2) else match.groups()[3:]
        month, day = int(month), int(day)
        if explicit_year:
            year = year_number(explicit_year)
        elif index == 0 and len(matches) > 1 and (month, day) == (published.month, published.day):
            year = published.year
        elif index and dates:
            connector = re.sub(r"\([^)]*\)", "", text[matches[index - 1].end():match.start()])
            if not re.fullmatch(r"\s*[~〜～−–—-]\s*(?:翌年\s*)?", connector):
                return None
            start = dates[-1]
            if month == start.month and day < start.day and "翌年" not in connector:
                return None
            year = start.year + ("翌年" in connector or month < start.month)
        else:
            return None
        try:
            dates.append(date(year, month, day))
        except ValueError:
            return None
    return max(dates, default=None)


def recruitment_details(html, published):
    soup = BeautifulSoup(html, "html.parser")
    deadlines = []
    unresolved = False
    closed = False
    for label in soup.select("h2, h3, h4, th, dt"):
        title = normalized(clean_text(label)).rstrip(":").strip()
        if not DEADLINE_LABEL.fullmatch(title):
            continue
        if label.name in ("th", "dt"):
            value = label.find_next_sibling(["td", "dd"])
        else:
            value = next(
                (node for node in label.next_siblings
                 if getattr(node, "name", None) and node.name != "img"),
                None,
            )
            if value and value.name in ("h2", "h3", "h4"):
                value = None
        if value is None:
            continue
        text = normalized(clean_text(value))
        closed |= bool(CLOSED.search(text) or re.match(r"^(?:終了|締切済)", text))
        deadline = deadline_in(text, published)
        if deadline is None:
            unresolved = True
        else:
            deadlines.append(deadline)

    heading = soup.select_one(".post_contents_thumbnail h1")
    if heading is not None:
        closed |= bool(CLOSED.search(normalized(clean_text(heading))))
    return closed, None if unresolved else max(deadlines, default=None)


def candidates(html, today, fetch, known):
    soup = BeautifulSoup(html, "html.parser")
    section = soup.select_one(".information > .information__row")
    if section is None:
        raise ValueError("Gunma news: missing Information list")
    rows = section.find_all("a", recursive=False)
    if rows and len(rows) != len(section.find_all(recursive=False)):
        raise ValueError("Gunma news: unexpected Information list children")
    if not rows and not re.fullmatch(r"(?:現在、?)?お知らせは(?:ございません|ありません)。?", clean_text(section)):
        raise ValueError("Gunma news: unconfirmed empty Information list")

    entries = []
    for anchor in rows:
        fields = [anchor.select_one(f".information__row__contents__{part}")
                  for part in ("date", "category", "sentense")]
        if any(field is None or not clean_text(field) for field in fields):
            raise ValueError("Gunma news: incomplete Information row")
        for banner in fields[2].select(".popup_new"):
            banner.decompose()
        published = publication_date(clean_text(fields[0]))
        category = clean_text(fields[1])
        title = clean_text(fields[2])
        if not title:
            raise ValueError("Gunma news: missing article title")
        if not anchor.has_attr("href"):
            raise ValueError("Gunma news: missing Information link")
        entries.append((anchor, published, category, title))

    # Dated featured notices also met the former homepage-wide filter.
    for anchor in soup.select(".pickup > .pickup__row .pickup__row__contents__wrapper > a[href]"):
        posted = anchor.select_one(".pickup__row__contents__wrapper__date")
        headline = anchor.select_one(".pickup__row__contents__wrapper__title")
        if posted is None or headline is None or not clean_text(posted) or not clean_text(headline):
            continue
        try:
            published = publication_date(clean_text(posted))
        except ValueError:
            print(f"Gunma news: unrecognized featured publication date {clean_text(posted)}")
            continue
        entries.append((anchor, published, "", clean_text(headline)))

    eligible = {}
    for anchor, published, category, title in entries:
        url = article_url(anchor)
        if not url or "/seminar/" in urlsplit(url).path or category == "研修・セミナー":
            continue
        label = f"{category} {title}"
        if not any(word in label for word in KEYWORDS) or any(word in label for word in EXCLUDE_KEYWORDS):
            continue
        if published > today or CLOSED.search(normalized(title)):
            continue
        key = url_id(url)
        previous = known.get(key)
        fields = None
        update = None
        if key not in known or previous is not None:
            try:
                closed, deadline = recruitment_details(fetch(url), published)
            except (requests.RequestException, ValueError) as exc:
                print(f"Gunma news: deferred notice after detail error {url}: {exc}")
                continue
            recent = (today - published).days <= RECENT_DAYS
            if deadline is None and not closed and recent:
                print(f"Gunma news: deadline unconfirmed; using {RECENT_DAYS}-day publication window {url}")
            if closed or (deadline is not None and deadline < today):
                print(f"Gunma news: skipped closed notice {url}")
                continue
            if deadline is None and not recent:
                print(f"Gunma news: deadline unconfirmed; outside publication window, review if still listed {url}")
                continue
            if previous is not None:
                update = important_update(previous, published, title, deadline)
                if not update and deadline and not previous.findtext(DEADLINE_TAG):
                    print(f"Gunma news: current deadline {deadline}; no delivered deadline for comparison {url}")
            if previous is None or update:
                fields = {DEADLINE_TAG: deadline.isoformat()} if deadline else {}
        display = clean_text(anchor).replace("open_in_new", "").strip()
        if update:
            display = f"{display}［{update}］"
        eligible.setdefault(key, (display, url, fields))

    featured = len(entries) - len(rows)
    print(f"Gunma news: {len(rows)} official rows, {featured} dated featured, "
          f"{len(eligible)} eligible or archived")
    return list(eligible.values())


def important_update(previous, published, title, deadline):
    previous_title = previous.findtext("title")
    previous_deadline = previous.findtext(DEADLINE_TAG)
    if previous_deadline and deadline and deadline > date.fromisoformat(previous_deadline):
        return f"募集期限更新 {deadline.isoformat()}"
    old_fiscal = FISCAL_YEAR.search(normalized(previous_title))
    new_fiscal = FISCAL_YEAR.search(normalized(title))
    new_year = old_fiscal and new_fiscal and year_number(new_fiscal[1]) > year_number(old_fiscal[1])
    if not new_year and not REISSUED.search(normalized(title)):
        return None
    previous_posted = POST_DATE.search(normalized(previous_title))
    if previous_posted and publication_date(previous_posted[0]) < published:
        return "新年度募集" if new_year else "募集情報更新"
    return None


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

    known = {}
    for item in old:
        known.setdefault(url_id(item.findtext("link")), item)
    archived = set(channel.findtext(SEEN_TAG, "").split()) if path.exists() else set()
    for key in archived:
        known.setdefault(key, None)

    fresh = []
    selected = {}
    for title, url, fields in pick(fetch(SOURCE_URL), today, fetch, known):
        key = url_id(url)
        selected[key] = len(selected)
        if fields is None:
            continue
        previous = known.get(key)
        item = Element("item")
        SubElement(item, "title").text = title
        SubElement(item, "link").text = url
        identity = f"{title}|{url}" if previous is None else f"{previous.findtext('guid')}|{title}|{url}"
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        SubElement(item, "guid").text = f"urn:gunma-tec-news:{digest}"
        for field, value in fields.items():
            SubElement(item, field).text = value
        fresh.append(item)

    print(f"{path.name}: {len(fresh)} new, {len(old)} previous, {len(archived)} archived URLs")
    if len(fresh) > MAX_ITEMS:
        raise ValueError(f"{path.name}: {len(fresh)} new items exceed RSS capacity; review official list")
    if not fresh:
        return

    rss = Element("rss", version="2.0")
    channel = SubElement(rss, "channel")
    SubElement(channel, "title").text = channel_title
    SubElement(channel, "link").text = SOURCE_URL
    SubElement(channel, "description").text = description
    if len(fresh) + len(old) > MAX_ITEMS:
        # Retain listed items before unlisted items, keeping the newest revision per URL first.
        ranked = sorted(old, key=lambda item: selected.get(url_id(item.findtext("link")), len(selected)))
        keep = set(ranked[:MAX_ITEMS - len(fresh)])
        archived.update(url_id(item.findtext("link")) for item in old if item not in keep)
        old = [item for item in old if item in keep]
    attached = fresh + old
    archived.difference_update(url_id(item.findtext("link")) for item in attached)
    if archived:
        SubElement(channel, SEEN_TAG).text = " ".join(sorted(archived))
    channel.extend(attached)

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
        "群馬県立産業技術センター 公募・募集・支援情報",
        "群馬県立産業技術センターの公募・募集・支援等の情報",
        candidates,
        datetime.now(ZoneInfo("Asia/Tokyo")).date(),
        fetch_html,
    )
