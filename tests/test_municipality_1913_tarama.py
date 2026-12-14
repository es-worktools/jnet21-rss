"""Exercise the Tarama entry point against the fixed December 2026 feed."""

import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from xml.etree import ElementTree

import scrape_municipality_1913_tarama as scraper


FIXTURES = Path(__file__).parent / "fixtures" / "tarama"
BASELINE = (FIXTURES / "rss-2026-baseline.xml").read_bytes()
OFFICIAL_2026 = (FIXTURES / "news-2026.json").read_bytes()
OLD_ARTICLES = json.loads(OFFICIAL_2026)
NEW_ARTICLE = {"permalink": "/news/vol1-test-2027/", "title": "2027年 模擬新着", "date": "2027年01月05日"}
NEW_GUID = "https://www.vill.tarama.okinawa.jp" + NEW_ARTICLE["permalink"]


def item_map(xml):
    return {item.findtext("guid"): ElementTree.tostring(item)
            for item in ElementTree.fromstring(xml).findall("channel/item")}


def http_error(year, status):
    return HTTPError(scraper.DATA_URL_TEMPLATE.format(year=year), status, "test response", {}, None)


class TaramaNewsTest(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = directory / scraper.OUTPUT_FILE
        self.output.write_bytes(BASELINE)
        self.enterContext(patch.object(scraper, "OUTPUT_FILE", str(self.output)))
        self.enterContext(patch.object(scraper.time, "sleep"))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def generate(self, years, sources):
        pages = {scraper.YEARS_URL: years}
        pages.update({scraper.DATA_URL_TEMPLATE.format(year=year): source
                      for year, source in sources.items()})

        def open_page(request, *, timeout):
            page = pages[request.full_url]
            if isinstance(page, Exception):
                raise page
            body = page if isinstance(page, bytes) else json.dumps(page, ensure_ascii=False).encode()
            response = io.BytesIO(body)
            response.url = request.full_url
            return response

        with patch.object(scraper, "urlopen", side_effect=open_page) as get:
            scraper.main()
        return [call.args[0].full_url for call in get.call_args_list]

    def items(self):
        return ElementTree.parse(self.output).findall("channel/item")

    def assert_preserved(self, original=BASELINE):
        self.assertEqual(self.output.read_bytes(), original)
        self.assertFalse(self.output.with_suffix(".xml.tmp").exists())

    def assert_old_items(self):
        old = item_map(BASELINE)
        current = item_map(self.output.read_bytes())
        self.assertEqual(len(old), 13)
        self.assertEqual({guid: current[guid] for guid in old}, old)

    def test_live_2026_snapshot_reproduces_13_items_and_exact_xml(self):
        urls = self.generate(["2026", "2025"], {2026: OFFICIAL_2026})
        self.assertEqual(urls, [scraper.YEARS_URL, scraper.DATA_URL_TEMPLATE.format(year=2026)])
        self.assert_old_items()
        self.assertEqual(len(self.items()), 13)
        self.assert_preserved()

    def test_bootstrap_with_no_existing_rss_uses_latest_year(self):
        self.output.unlink()
        self.generate(["2026", "2025"], {2026: OFFICIAL_2026})
        self.assert_preserved()

    def test_rollover_keeps_13_items_and_adds_unique_guid(self):
        urls = self.generate(["2026", "2027", "2025"], {2026: OFFICIAL_2026, 2027: [NEW_ARTICLE]})
        self.assertEqual(urls, [scraper.YEARS_URL, scraper.DATA_URL_TEMPLATE.format(year=2027),
                                scraper.DATA_URL_TEMPLATE.format(year=2026)])
        self.assert_old_items()
        guids = [item.findtext("guid") for item in self.items()]
        self.assertEqual(len(guids), 14)
        self.assertEqual(len(set(guids)), 14)
        self.assertEqual(guids[0], NEW_GUID)

    def test_previous_year_is_read_even_if_omitted_from_year_index(self):
        amended = [dict(OLD_ARTICLES[0], title="前年記事の訂正"), *OLD_ARTICLES[1:]]
        self.generate(["2027"], {2027: [NEW_ARTICLE], 2026: amended})
        self.assertEqual(len(self.items()), 14)
        guid = self.items()[1].findtext("guid")
        self.assertEqual(guid, "https://www.vill.tarama.okinawa.jp/news/6224/")
        self.assertEqual(self.items()[1].findtext("title"), "前年記事の訂正")

    def test_missing_previous_archive_uses_existing_history(self):
        for status in (404, 410):
            with self.subTest(status=status):
                self.output.write_bytes(BASELINE)
                self.generate(["2027"], {2027: [NEW_ARTICLE], 2026: http_error(2026, status)})
                self.assertEqual(len(self.items()), 14)
                self.assert_old_items()

    def test_partial_previous_archive_keeps_missing_articles(self):
        self.generate(["2027", "2026"], {2027: [NEW_ARTICLE], 2026: OLD_ARTICLES[-1:]})
        self.assertEqual(len(self.items()), 14)
        self.assert_old_items()

    def test_transient_or_invalid_previous_archive_preserves_xml(self):
        for source, error in ((http_error(2026, 503), HTTPError), ([], RuntimeError),
                              (b"[", RuntimeError)):
            with self.subTest(source=source), self.assertRaises(error):
                self.generate(["2027", "2026"], {2027: [NEW_ARTICLE], 2026: source})
            self.assert_preserved()

    def test_duplicates_across_years_and_metadata_corrections_keep_the_guid(self):
        guid = "https://www.vill.tarama.okinawa.jp/news/6224/"
        amended = dict(OLD_ARTICLES[0], permalink=guid + "#details", title="消防団員募集（訂正）",
                       date="2026年11月30日")
        self.generate(["2027", "2026"], {2027: [NEW_ARTICLE, amended], 2026: OFFICIAL_2026})
        current = self.items()
        matches = [item for item in current if item.findtext("guid") == guid]
        self.assertEqual(len(current), 14)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].findtext("link"), guid)
        self.assertEqual(matches[0].findtext("title"), "消防団員募集（訂正）")
        self.assertEqual(matches[0].findtext("pubDate"), "Mon, 30 Nov 2026 00:00:00 +0900")

    def test_duplicates_within_year_use_the_newer_publication(self):
        older_duplicate = dict(NEW_ARTICLE, title="旧版", date="2027年01月01日")
        self.generate(["2027", "2026"], {2027: [older_duplicate, NEW_ARTICLE], 2026: OFFICIAL_2026})
        self.assertEqual(len(self.items()), 14)
        self.assertEqual(self.items()[0].findtext("title"), NEW_ARTICLE["title"])

    def test_old_archive_cannot_revert_a_corrected_new_year_item(self):
        corrected = dict(OLD_ARTICLES[0], date="2027年01月02日", title="消防団員募集（更新）")
        self.generate(["2027", "2026"], {2027: [NEW_ARTICLE, corrected], 2026: OFFICIAL_2026})
        original = self.output.read_bytes()
        self.generate(["2027", "2026"], {2027: [NEW_ARTICLE], 2026: OFFICIAL_2026})
        self.assert_preserved(original)

    def test_30_item_limit_accepts_normal_turnover_and_keeps_newest_in_order(self):
        jan_first = datetime(2027, 1, 1)
        rows = [dict(NEW_ARTICLE, permalink=f"/news/vol1-bulk-{i}/",
                     date=(jan_first + timedelta(days=i)).strftime("%Y年%m月%d日")) for i in range(35)]
        self.generate(["2027", "2026"], {2027: rows[:20], 2026: OFFICIAL_2026})
        items = self.items()
        self.assertEqual(len(items), 30)
        self.assertEqual({item.findtext("guid") for item in items[20:]}, set(list(item_map(BASELINE))[:10]))
        self.generate(["2027", "2026"], {2027: rows[5:], 2026: OFFICIAL_2026})
        items = self.items()
        self.assertEqual(len(items), 30)
        dates = [parsedate_to_datetime(item.findtext("pubDate")) for item in items]
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertEqual([item.findtext("link").split("-")[-1] for item in items],
                         [f"{i}/" for i in range(34, 4, -1)])
        original = self.output.read_bytes()
        self.generate(["2027", "2026"], {2027: rows[5:]})
        self.assert_preserved(original)

    def test_invalid_or_empty_year_index_preserves_xml(self):
        for value in ([], b"[", {"years": ["2027"]}, ["2027", "unknown"], [None]):
            with self.subTest(value=value), self.assertRaises((RuntimeError, ValueError)):
                self.generate(value, {})
            self.assert_preserved()

    def test_older_index_after_rollover_preserves_rollover_rss(self):
        self.generate(["2027", "2026"], {2027: [NEW_ARTICLE], 2026: OFFICIAL_2026})
        original = self.output.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "moved backwards"):
            self.generate(["2026"], {})
        self.assert_preserved(original)

    def test_new_year_404_preserves_xml(self):
        with self.assertRaises(HTTPError) as caught:
            self.generate(["2027", "2026"], {2027: http_error(2027, 404)})
        self.assertEqual(caught.exception.code, 404)
        self.assert_preserved()

    def test_invalid_new_year_json_or_article_preserves_xml(self):
        invalid_rows = [None, {"title": "URLと日付なし"}, dict(NEW_ARTICLE, title=" "),
                        dict(NEW_ARTICLE, date="2027年02月30日"), dict(NEW_ARTICLE, permalink=" "),
                        dict(NEW_ARTICLE, permalink="#anchor"),
                        dict(NEW_ARTICLE, permalink="https://example.invalid/news/1/")]
        for value in (b"", b"[", [], {}, None, {"articles": [NEW_ARTICLE]},
                      [OLD_ARTICLES[0]], *([NEW_ARTICLE, row] for row in invalid_rows)):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                self.generate(["2027", "2026"], {2027: value})
            self.assert_preserved()

    def test_all_requests_fail_and_existing_feed_is_preserved(self):
        with self.assertRaises(URLError):
            self.generate(URLError("mock network unavailable"), {})
        self.assert_preserved()

    def test_latest_feed_request_failure_keeps_existing_xml(self):
        with self.assertRaises(URLError):
            self.generate(["2026"], {2026: URLError("mock network unavailable")})
        self.assert_preserved()

    def test_same_rollover_input_is_byte_identical_on_repeat(self):
        sources = {2027: [NEW_ARTICLE], 2026: OFFICIAL_2026}
        self.generate(["2027", "2026"], sources)
        original = self.output.read_bytes()
        self.generate(["2027", "2026"], sources)
        self.assert_preserved(original)

    def test_sharp_same_year_drop_stops_before_xml_write(self):
        for raw in (OLD_ARTICLES[:1], [*OLD_ARTICLES[:5], OLD_ARTICLES[-1]], [OLD_ARTICLES[0]] * 13,
                    [dict(NEW_ARTICLE, date="2026年12月20日")]):
            with self.subTest(count=len(raw)), self.assertRaisesRegex(RuntimeError, "Sharp drop"):
                self.generate(["2026", "2025"], {2026: raw})
            self.assert_preserved()

    def test_smaller_non_sharp_change_preserves_absent_history_and_accepts_new_article(self):
        december_news = dict(NEW_ARTICLE, date="2026年12月14日", permalink="/news/vol1-test-2026/")
        self.generate(["2026", "2025"], {2026: [december_news, *OLD_ARTICLES[:6]]})
        self.assertEqual(len(self.items()), 14)
        self.assert_old_items()
        original = self.output.read_bytes()
        self.generate(["2026", "2025"], {2026: [december_news, *OLD_ARTICLES[:6]]})
        self.assert_preserved(original)

    def test_short_rolling_window_advances_without_removing_existing_items(self):
        newer = [dict(NEW_ARTICLE, date=f"2026年12月{day}日", permalink=f"/news/vol1-{day}/")
                 for day in (13, 14)]
        self.generate(["2026"], {2026: newer})
        self.assertEqual(len(self.items()), 15)
        self.assert_old_items()
        original = self.output.read_bytes()
        self.generate(["2026"], {2026: newer})
        self.assert_preserved(original)

    def test_invalid_existing_rss_is_never_overwritten(self):
        root = ElementTree.fromstring(BASELINE)
        item = root.find("channel/item")
        for raw in (b"<rss", b"<rss><channel/></rss>", b"<feed/>"):
            with self.subTest(content=raw), self.assertRaises((RuntimeError, ElementTree.ParseError)):
                self.output.write_bytes(raw)
                self.generate(["2026"], {2026: OFFICIAL_2026})
            self.assert_preserved(raw)
        item.find("guid").text = "unexpected-guid"
        raw = ElementTree.tostring(root)
        self.output.write_bytes(raw)
        with self.assertRaisesRegex(RuntimeError, "item identity"):
            self.generate(["2026"], {2026: OFFICIAL_2026})
        self.assert_preserved(raw)
