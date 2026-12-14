"""Exercise the Murayama scraper with an isolated RSS and mocked HTTP."""

import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from xml.etree import ElementTree

from lxml.etree import ParserError

import scrape_municipality_0335_murayama as scraper


TOP, NEWS_LIST = scraper.SOURCES
EMPTY_MESSAGE = "新着情報はありません。"


def news_page(content):
    return (
        '<meta charset="utf-8"><div id="main-nosub">'
        '<div class="guidance"><a name="CONT" id="CONT"></a></div>'
        '<div class="h1bg"><div><h1>新着情報一覧</h1></div></div>'
        f'{content}'
        '<div class="guidance"><img alt="本文ここまで"></div>'
        '</div>'
    )


EMPTY_LIST = news_page(f"<p>{EMPTY_MESSAGE}</p>")


def dated_list(entries):
    rows = "".join(
        f'<li><span class="date">{date}</span>'
        f'<span><a href="/{name}">{name}</a></span></li>'
        for name, date in entries
    )
    return news_page(f'<ul class="info-list clearfix">{rows}</ul>')


class MurayamaNewsTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = root / scraper.OUTPUT_FILE
        self.enterContext(patch.object(scraper, "OUTPUT_FILE", str(self.output)))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def generate(self, news, top_entries=(("top", "令和7年12月1日"),)):
        anchors = "".join(f'<a href="/{name}">{name}</a>' for name, _ in top_entries)
        top = f'<div id="tab02"><div class="top-info">{anchors}</div></div>'
        pages = {TOP: top, NEWS_LIST: news}
        pages.update({
            TOP + name: f'<meta charset="utf-8"><div class="update"><p>更新日：{date}</p></div>'
            for name, date in top_entries
        })

        def open_page(request, *, timeout):
            self.assertEqual(timeout, 60)
            page = pages[request.full_url]
            if isinstance(page, Exception):
                raise page
            response = io.BytesIO(page.encode())
            response.url = request.full_url
            return response

        with patch.object(scraper, "urlopen", side_effect=open_page) as get, patch.object(
            scraper.time, "sleep"
        ):
            scraper.main()
            self.assertEqual(get.call_count, len(pages))

    def seed_six_items(self):
        self.generate(dated_list([(f"old-{i}", "2025-12-02") for i in range(5)]))
        self.assertEqual(len(self.items()), 6)
        return self.output.read_bytes()

    def items(self):
        return ElementTree.parse(self.output).findall("./channel/item")

    def titles(self):
        return [item.findtext("title") for item in self.items()]

    def assert_unchanged(self, original):
        self.assertEqual(self.output.read_bytes(), original)
        self.assertFalse(self.output.with_suffix(".xml.tmp").exists())

    def assert_existing_feed_rejected(self, root, message):
        original = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
        self.output.write_bytes(original)
        with self.assertRaisesRegex(RuntimeError, message):
            self.generate(EMPTY_LIST)
        self.assert_unchanged(original)

    def test_normal_list_keeps_existing_extraction_and_does_not_carry_history(self):
        self.seed_six_items()
        self.generate(dated_list([("list-first", "2025年12月2日"),
                                  ("list-second", "2025年12月2日")]))
        self.assertEqual(self.titles(), ["list-first", "list-second", "top"])

    def test_empty_list_is_a_valid_zero_from_that_source(self):
        items = {}
        self.assertTrue(scraper.parse_source(EMPTY_LIST, NEWS_LIST, items))
        self.assertEqual(items, {})

    def test_empty_list_still_publishes_top_news_without_a_previous_feed(self):
        self.generate(EMPTY_LIST)
        self.assertEqual(self.titles(), ["top"])

    def test_same_source_items_preserve_all_six_entries_and_exact_bytes(self):
        original = self.seed_six_items()
        self.generate(EMPTY_LIST)
        self.assert_unchanged(original)
        self.generate(EMPTY_LIST)
        self.assert_unchanged(original)

    def test_new_top_news_and_six_existing_items_have_unique_stable_guids(self):
        self.seed_six_items()
        before = [ElementTree.tostring(item) for item in self.items()]
        seen = (("new", "2025年12月3日"), ("top", "令和7年12月1日"))
        self.generate(EMPTY_LIST, seen)
        items = self.items()
        self.assertEqual(self.titles()[0], "new")
        self.assertEqual([ElementTree.tostring(item) for item in items[1:]], before)
        guids = [item.findtext("guid") for item in items]
        self.assertEqual(len(set(guids)), 7)
        original = self.output.read_bytes()
        self.generate(EMPTY_LIST, seen)
        self.assert_unchanged(original)

    def test_updated_top_item_replaces_its_prior_values_with_the_same_guid(self):
        self.seed_six_items()
        self.generate(EMPTY_LIST, (("top", "2025年12月3日"),))
        items = self.items()
        self.assertEqual(len(items), 6)
        self.assertEqual(items[0].findtext("guid"), TOP + "top")
        self.assertEqual(items[0].findtext("pubDate"), "Wed, 03 Dec 2025 00:00:00 +0900")

    def test_unexpected_existing_root_preserves_bytes(self):
        root = ElementTree.fromstring(self.seed_six_items())
        root.tag = "feed"
        self.assert_existing_feed_rejected(root, "Unexpected existing RSS root")

    def test_missing_existing_channel_preserves_bytes(self):
        root = ElementTree.fromstring(self.seed_six_items())
        root.remove(root.find("channel"))
        self.assert_existing_feed_rejected(root, "Expected exactly one existing RSS channel")

    def test_multiple_existing_channels_preserve_bytes(self):
        root = ElementTree.fromstring(self.seed_six_items())
        ElementTree.SubElement(root, "channel")
        self.assert_existing_feed_rejected(root, "Expected exactly one existing RSS channel")

    def test_wrong_existing_channel_title_preserves_bytes(self):
        root = ElementTree.fromstring(self.seed_six_items())
        root.find("channel/title").text = "別の自治体"
        self.assert_existing_feed_rejected(root, "Unexpected existing RSS channel title or link")

    def test_wrong_existing_channel_link_preserves_bytes(self):
        root = ElementTree.fromstring(self.seed_six_items())
        root.find("channel/link").text = NEWS_LIST
        self.assert_existing_feed_rejected(root, "Unexpected existing RSS channel title or link")

    def test_empty_existing_channel_preserves_bytes(self):
        root = ElementTree.fromstring(self.seed_six_items())
        channel = root.find("channel")
        for item in channel.findall("item"):
            channel.remove(item)
        self.assert_existing_feed_rejected(root, "Existing RSS channel has no items")

    def test_invalid_existing_item_preserves_bytes(self):
        original = self.seed_six_items()
        for field, value in (
            ("link", None),
            ("title", None),
            ("title", " \n "),
            ("pubDate", None),
            ("guid", None),
            ("guid", TOP + "other"),
        ):
            with self.subTest(field=field, value=value):
                root = ElementTree.fromstring(original)
                root.findall("channel/item")[-1].find(field).text = value
                self.assert_existing_feed_rejected(root, "Unexpected existing RSS item")

    def test_bad_existing_article_links_preserve_bytes_even_when_guid_matches(self):
        original = self.seed_six_items()
        for url, message in (
            ("/relative", "Invalid existing RSS item link"),
            ("https://example.org/other", "Unexpected article URL"),
        ):
            with self.subTest(url=url):
                root = ElementTree.fromstring(original)
                item = root.findall("channel/item")[-1]
                item.find("link").text = url
                item.find("guid").text = url
                self.assert_existing_feed_rejected(root, message)

    def test_bad_existing_article_dates_preserve_bytes(self):
        original = self.seed_six_items()
        for stamp in ("日付不明", "Mon, 01 Dec 2025 00:00:00"):
            with self.subTest(stamp=stamp):
                root = ElementTree.fromstring(original)
                root.findall("channel/item")[-1].find("pubDate").text = stamp
                self.assert_existing_feed_rejected(root, "Invalid existing RSS item pubDate")

    def test_malformed_existing_xml_preserves_bytes(self):
        original = b"<rss><channel>"
        self.output.write_bytes(original)
        with self.assertRaises(ElementTree.ParseError):
            self.generate(EMPTY_LIST)
        self.assert_unchanged(original)

    def test_unknown_structure_and_maintenance_fail_before_writing(self):
        original = self.seed_six_items()
        for page in (
            news_page(""),
            f"<p>{EMPTY_MESSAGE}</p>" + news_page(""),
            EMPTY_LIST.replace("新着情報一覧", "メンテナンス"),
            news_page(f"<p>{EMPTY_MESSAGE}</p><p>現在メンテナンス中</p>"),
            news_page(f"<div><p>{EMPTY_MESSAGE}</p></div>"),
            news_page(f"<p>{EMPTY_MESSAGE}</p><ul class='changed-list'></ul>"),
        ):
            with self.subTest(page=page):
                with self.assertRaisesRegex(RuntimeError, "Official dated news list not found"):
                    self.generate(page)
                self.assert_unchanged(original)

    def test_errors_preserve_existing_bytes(self):
        original = self.seed_six_items()
        for error in (
            HTTPError(NEWS_LIST, 503, "Service Unavailable", None, None),
            URLError("connection refused"),
        ):
            with self.subTest(error=error):
                with self.assertRaises(type(error)):
                    self.generate(error)
                self.assert_unchanged(original)

    def test_empty_response_body_is_a_failure(self):
        original = self.seed_six_items()
        with self.assertRaises(ParserError):
            self.generate("")
        self.assert_unchanged(original)

    def test_empty_top_panel_remains_an_error(self):
        original = self.seed_six_items()
        with self.assertRaisesRegex(RuntimeError, "Official top-page news panel not found"):
            self.generate(EMPTY_LIST, ())
        self.assert_unchanged(original)

    def test_invalid_top_article_date_remains_an_error(self):
        original = self.seed_six_items()
        with self.assertRaisesRegex(RuntimeError, "Official article date not found"):
            self.generate(EMPTY_LIST, (("top", "日付不明"),))
        self.assert_unchanged(original)

    def test_all_current_articles_filtered_out_preserves_existing_bytes(self):
        original = self.seed_six_items()
        with self.assertRaisesRegex(RuntimeError, "No dated articles found"):
            self.generate(EMPTY_LIST, (("future", "2099年12月01日"),))
        self.assert_unchanged(original)

    def test_duplicate_url_keeps_newer_date_and_existing_sort_rules(self):
        self.generate(dated_list([("list", "2025.12.02"), ("top", "2025/12/03"),
                                  ("list", "2025.12.01"), ("future", "2099.12.01")]))
        items = self.items()
        self.assertEqual(self.titles(), ["top", "list"])
        self.assertEqual([item.findtext("pubDate") for item in items],
                         ["Wed, 03 Dec 2025 00:00:00 +0900", "Tue, 02 Dec 2025 00:00:00 +0900"])
        self.assertEqual([item.findtext("guid") for item in items], [TOP + "top", TOP + "list"])

    def test_thirty_item_cap_applies_with_and_without_carry_forward(self):
        entries = [(f"list-{i}", "2025-12-02") for i in range(35)]
        self.generate(dated_list(entries))
        self.assertEqual(self.titles(), [name for name, _ in entries[:30]])
        self.generate(EMPTY_LIST, (("new", "2025年12月3日"),))
        self.assertEqual(self.titles(), ["new"] + [name for name, _ in entries[:29]])


if __name__ == "__main__":
    unittest.main()
