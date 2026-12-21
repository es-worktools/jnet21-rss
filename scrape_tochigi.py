import re
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse
from xml.etree.ElementTree import Element, SubElement, ElementTree

FEEDS = [
    {
        "name": "栃木県産業振興センター お知らせ",
        "url": "https://www.tochigi-iin.or.jp/home/10/",
        "article_pattern": re.compile(r"^/home/10/\d+\.html$"),
        "output": "tochigi-news.xml",
    },
    {
        "name": "栃木県産業振興センター 助成金",
        "url": "https://www.tochigi-iin.or.jp/home/11/",
        "article_pattern": re.compile(r"^/home/11/\d+\.html$"),
        "output": "tochigi-subsidy.xml",
    },
]

HEADERS = {
    "User-Agent": "Mozilla/5.0"
}

SITE_ROOT = "https://www.tochigi-iin.or.jp/"

# 2026-12-21時点でmainの初回作成から全31世代を照合した既発行35件。
# 実際に発行された旧形式GUIDのみを保全し、記事が再出現しても維持。
# 初回の混入リンクは対象外。未発行記事には正規URLをGUIDとして設定する。
LEGACY_NEWS_IDS = {
    "329", "2132", "3780", "3848", "4425", "4440",
    "4455", "4512", "4529", "4538", "4541", "4543",
    "4544", "4546", "4547", "4548", "4549", "4550",
    "4551", "4552", "4553", "4554", "4555", "4556",
    "4557", "4558", "4559", "4560", "4561", "4562",
    "4563", "4564", "4566", "4567", "4568",
}

# 両公式一覧の現在の先頭ページは各10件。急減時は公開を止める。
MIN_EXPECTED_ITEMS = 10


def create_feed(config):
    response = requests.get(
        config["url"],
        headers=HEADERS,
        timeout=60,
    )
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    rss = Element("rss", version="2.0")
    channel = SubElement(rss, "channel")

    SubElement(channel, "title").text = config["name"]
    SubElement(channel, "link").text = config["url"]
    SubElement(channel, "description").text = config["name"]

    seen = set()
    count = 0

    for link in soup.find_all("a", href=True):
        title = link.get_text(" ", strip=True)

        if not title:
            continue

        href = link["href"]

        # 両一覧のHTMLはサイトルートを <base> として指定している。
        # home/10/... と home/11/... はルート基準の相対URL。
        url = urljoin(SITE_ROOT, href)

        parsed = urlparse(url)

        if parsed.netloc != "www.tochigi-iin.or.jp":
            continue

        if config["output"] == "tochigi-news.xml" and parsed.scheme != "https":
            continue

        if not config["article_pattern"].match(parsed.path):
            continue

        url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"

        if url in seen:
            continue

        seen.add(url)

        item = SubElement(channel, "item")
        SubElement(item, "title").text = title
        SubElement(item, "link").text = url
        if (config["output"] == "tochigi-news.xml"
                and parsed.path.rsplit("/", 1)[-1][:-5] in LEGACY_NEWS_IDS):
            # 旧GUIDは404になるためパーマリンクとしては扱わない。
            # HTTPSの既発行GUIDを、リンク修正後も文字列として維持する。
            legacy_guid = SITE_ROOT + "home/10" + parsed.path
            SubElement(item, "guid", isPermaLink="false").text = legacy_guid
        else:
            SubElement(item, "guid").text = url

        count += 1

    if count < MIN_EXPECTED_ITEMS:
        raise RuntimeError(
            f"{config['output']}: unexpected item count {count}; "
            f"expected at least {MIN_EXPECTED_ITEMS}; existing RSS retained"
        )

    return config, rss, count


if __name__ == "__main__":
    # 両一覧の取得・解析・件数検証成功後にだけ書き出す。
    results = [create_feed(feed) for feed in FEEDS]
    for config, rss, count in results:
        ElementTree(rss).write(
            config["output"],
            encoding="utf-8",
            xml_declaration=True,
        )
        print(config["output"], count)
