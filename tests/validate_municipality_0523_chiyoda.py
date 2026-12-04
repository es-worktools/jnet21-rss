import hashlib
import importlib.util
import os
import re
import unittest
from collections import Counter, defaultdict
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urljoin
from xml.etree import ElementTree as ET

from lxml import html
import scrape_municipality_0523_chiyoda as scraper


RSS = Path(scraper.OUTPUT_FILE).resolve()
RECRUITMENT = {
    "post-902.html": "なかさと展示販売施設における入居事業者の募集について",
    "post-895.html": "調整池を活用した再生可能エネルギー導入事業者の募集について",
}


def make_list(*rows):
    links = [
        f'<li><a href="{escape(link, quote=True)}">{escape(date)}　{escape(title)}</a></li>'
        for link, title, date in rows
    ]
    return '<ul class="list-index">' + "".join(links) + "</ul>"


def entries(path):
    return ET.parse(path).findall("./channel/item")


def guid(item):
    return item.findtext("guid")


class RSSValidation(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.output = Path(directory) / RSS.name
        self.baseline = RSS.read_bytes()
        self.output.write_bytes(self.baseline)
        self.enterContext(patch.object(scraper, "OUTPUT_FILE", str(self.output)))

    def generate(self, source):
        with patch.object(scraper, "fetch", return_value=source):
            scraper.main()
        return entries(self.output)

    def check_preserved(self):
        self.assertEqual(self.output.read_bytes(), self.baseline)
        self.assertFalse(self.output.with_suffix(".xml.tmp").exists())


class DuplicateURLTests(RSSValidation):
    def test_multiple_duplicates_and_limit(self):
        unique = [(f"/news/{i}.html", f"記事{i}", "12月02日") for i in range(31)]
        first_absolute = (urljoin(scraper.SOURCE_URL, unique[0][0]), *unique[0][1:])
        contents = make_list(first_absolute, unique[1], unique[0], unique[1], *unique[2:])
        items = self.generate(contents)
        self.assertEqual([item.findtext("title") for item in items],
                         [title for _, title, _ in unique[:30]])
        self.assertEqual(len({guid(item) for item in items}), 30)
        self.assertEqual(guid(items[0]), first_absolute[0])
        self.assertIsNone(items[0].find("pubDate"))
        self.assertIn("年の記載なし", items[0].findtext("description"))
        first_run = self.output.read_bytes()
        self.generate(contents)
        self.assertEqual(self.output.read_bytes(), first_run)

    def test_normal_addition_displaces_only_the_previous_last_item(self):
        previous = entries(RSS)
        records = [
            (item.findtext("link"), item.findtext("title"),
             re.search(r"\d{2}月\d{2}日", item.findtext("description")).group())
            for item in previous
        ]
        new = self.generate(make_list(("/news/new.html", "通常の新着", "12月04日"), *records))
        self.assertEqual(len(new), 30)
        self.assertEqual(new[0].findtext("title"), "通常の新着")
        self.assertEqual(list(map(ET.tostring, new[1:])), list(map(ET.tostring, previous[:29])))
        self.assertNotIn(guid(previous[-1]), set(map(guid, new)))

    def test_conflicting_title_or_date_preserves_rss_even_after_cutoff(self):
        prefix = [(f"/news/{i}.html", f"記事{i}", "12月02日") for i in range(30)]
        for title, date in [("別のタイトル", "12月01日"), ("記事", "11月30日")]:
            with self.subTest(title=title, date=date):
                source = make_list(*prefix, ("/a", "記事", "12月01日"), ("/a", title, date))
                with self.assertRaisesRegex(RuntimeError, "Conflicting article title or date"):
                    self.generate(source)
                self.check_preserved()

    def test_http_failure_and_wrong_redirect_preserve_rss(self):
        error = HTTPError(scraper.SOURCE_URL, 503, "Service Unavailable", None, None)
        with patch.object(scraper, "urlopen", side_effect=error) as request:
            with patch.object(scraper.time, "sleep"):
                with self.assertRaises(HTTPError):
                    scraper.main()
        self.assertEqual(request.call_count, 4)
        self.check_preserved()
        with patch.object(scraper, "urlopen") as request, patch.object(scraper.time, "sleep"):
            request.return_value.__enter__.return_value.url = "https://example.invalid/"
            with self.assertRaisesRegex(RuntimeError, "Unexpected redirect domain"):
                scraper.main()
        self.check_preserved()

    def test_bad_structure_url_date_and_empty_list_preserve_rss(self):
        examples = [
            ('<ul class="changed"><li><a href="/a">12月01日 記事</a></li></ul>',
             RuntimeError, "Official news list not found"),
            (make_list(("https://example.invalid/a", "記事", "12月01日")),
             RuntimeError, "Unexpected article URL"),
            (make_list(("ftp://www.town.chiyoda.gunma.jp/a", "記事", "12月01日")),
             RuntimeError, "Unexpected article URL"),
            (make_list(("/a", "記事", "2026-12-01")),
             RuntimeError, "Official month/day and title missing"),
            (make_list(("/a", "記事", "02月30日")), ValueError, "day is out of range"),
            (make_list(), RuntimeError, "Official news list not found"),
        ]
        for source, error, message in examples:
            with self.subTest(source=source):
                with self.assertRaisesRegex(error, message):
                    self.generate(source)
                self.check_preserved()


class OfficialListTests(RSSValidation):
    def test_same_official_html_on_main_and_candidate(self):
        source = os.environ.get("CHIYODA_SOURCE_HTML")
        contents = (Path(source).read_bytes() if source
                    else scraper.fetch(scraper.SOURCE_URL).encode("utf-8"))
        print(f"Official URL: {scraper.SOURCE_URL}")
        print(f"Official HTML SHA-256: {hashlib.sha256(contents).hexdigest()}")
        source_text = contents.decode("utf-8")
        nodes = html.fromstring(source_text).xpath('//ul[@class="list-index"]/li/a[@href]')
        appearances = defaultdict(list)
        for position, node in enumerate(nodes, start=1):
            link = urljoin(scraper.SOURCE_URL, node.get("href").strip())
            appearances[link].append((position, scraper.normalize(node.text_content())))
        print(f"Official list: {len(nodes)} rows, {len(appearances)} unique URLs")
        for link, rows in appearances.items():
            if len(rows) > 1:
                print(f"Official duplicate: {link} {rows}")
        venue = urljoin(scraper.SOURCE_URL, "/kensetsu/kigyoyuchi/post-902.html")
        self.assertGreaterEqual(len(appearances[venue]), 2)
        self.assertEqual(len({text for _, text in appearances[venue]}), 1)

        main_spec = importlib.util.spec_from_file_location("main_scraper", os.environ["CHIYODA_MAIN_SCRAPER"])
        main_scraper = importlib.util.module_from_spec(main_spec)
        main_spec.loader.exec_module(main_scraper)
        with patch.object(main_scraper, "OUTPUT_FILE", str(self.output)):
            with patch.object(main_scraper, "fetch", return_value=source_text):
                with self.assertRaisesRegex(RuntimeError, "^Duplicate article URL in official list$"):
                    main_scraper.main()
        self.check_preserved()
        print("Main: duplicate URL reproduced and baseline RSS preserved byte-for-byte")

        result = self.generate(source_text)
        counts = Counter(map(guid, result))
        self.assertEqual(list(counts), list(appearances)[:30])
        self.assertEqual(len(result), 30)
        self.assertEqual(sum(count - 1 for count in counts.values()), 0)
        for index, item in enumerate(result, start=1):
            self.assertEqual(item.findtext("link"), guid(item))
            self.assertEqual(item.find("guid").get("isPermaLink"), "true")
            self.assertIsNone(item.find("pubDate"))
            if guid(item).rsplit("/", 1)[-1] in RECRUITMENT:
                print(f"Recruitment item #{index}: {guid(item)} {item.findtext('title')}")
        for name, title in RECRUITMENT.items():
            link = urljoin(scraper.SOURCE_URL, f"/kensetsu/kigyoyuchi/{name}")
            self.assertEqual(counts[link], 1)
            self.assertEqual(next(item.findtext("title") for item in result if guid(item) == link), title)

        candidate_bytes = self.output.read_bytes()
        self.generate(source_text)
        self.assertEqual(self.output.read_bytes(), candidate_bytes)
        old = {guid(item): item for item in entries(RSS)}
        new = {guid(item): item for item in result}
        self.assertEqual(len(old), 30)
        added, removed, changed = [], [], []
        for index, (link, item) in enumerate(new.items(), start=1):
            if link not in old:
                added.append(link)
                print(f"Added #{index}: {item.findtext('title')} | {link}")
            elif ET.tostring(item) != ET.tostring(old[link]):
                changed.append(link)
                print(f"Changed with same GUID: {old[link].findtext('title')} -> {item.findtext('title')} | {link}")
        for index, (link, item) in enumerate(old.items(), start=1):
            if link not in new:
                removed.append(link)
                reason = "outside RSS limit" if link in appearances else "absent from official list"
                print(f"Removed old #{index} ({reason}): {item.findtext('title')} | {link}")
        print(f"RSS diff: {len(old)} -> {len(new)}, added={len(added)}, changed={len(changed)}, "
              f"removed={len(removed)}, retained GUIDs={len(old.keys() & new.keys())}, duplicate GUIDs=0")
        print("Candidate: official order, unchanged GUID format and byte-identical rerun verified")


if __name__ == "__main__":
    unittest.main(verbosity=2)
