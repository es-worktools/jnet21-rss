import argparse
from collections import Counter
from contextlib import redirect_stdout
from html import escape
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urljoin
from xml.etree import ElementTree

from lxml import html

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import scrape_municipality_1175_ryuoh as scraper

MARATHON_URL = "https://doragon-sports.blog.jp/"
MARATHON_TITLE = "【竜王町スポーツ協会ホームページ】2027ドラゴン元旦マラソンを開催します(外部リンク)"
PLAN_URL = urljoin(scraper.SOURCE_URL, "machi/machi_plan/machi_plan.html")
SUBDOMAIN_URL = "https://ryu-suku.town.ryuoh.shiga.jp/1sai/birthday.html"


def source_html(*rows):
    links = "".join(
        f'<li><span class="list_text"><a href="{escape(url)}">{escape(title)}</a></span></li>'
        for url, title in rows
    )
    return f'<meta charset="utf-8"><div id="shinchaku_content"><ul>{links}</ul></div>'


def items(data):
    return ElementTree.fromstring(data).findall("./channel/item")


def generate(module, path, source):
    with patch.object(module, "OUTPUT_FILE", str(path)), patch.object(module, "fetch", return_value=source):
        module.main()
    return path.read_bytes()


class RyuohTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.output = Path(directory) / scraper.OUTPUT_FILE
        self.baseline = Path(scraper.OUTPUT_FILE).read_bytes()
        self.output.write_bytes(self.baseline)
        self.enterContext(redirect_stdout(StringIO()))

    def assert_preserved(self):
        self.assertEqual(self.output.read_bytes(), self.baseline)
        self.assertFalse(self.output.with_suffix(".xml.tmp").exists())

    def test_exact_notice_skipped_in_official_order(self):
        source = source_html(
            (PLAN_URL, "地域の成長プラン"),
            (MARATHON_URL, f"\n  {MARATHON_TITLE}\t"),
            (SUBDOMAIN_URL, "サブドメインの記事"),
        )
        data = generate(scraper, self.output, source)
        self.assertEqual([i.findtext("link") for i in items(data)], [PLAN_URL, SUBDOMAIN_URL])
        self.assertEqual([i.findtext("guid") for i in items(data)], [PLAN_URL, SUBDOMAIN_URL])
        self.assertTrue(all(i.find("pubDate") is None for i in items(data)))
        self.assertEqual(generate(scraper, self.output, source), data)

    def test_regular_updates_without_notice(self):
        old_row = ("/news/old.html", "既存のお知らせ")
        subdomain_row = (SUBDOMAIN_URL, "公式サブドメイン")
        old = items(generate(scraper, self.output, source_html(old_row, subdomain_row)))
        new = items(generate(scraper, self.output, source_html(
            ("/news/new.html", "新着のお知らせ"), old_row, subdomain_row,
        )))
        self.assertEqual(new[0].findtext("link"), urljoin(scraper.SOURCE_URL, "/news/new.html"))
        self.assertEqual([i.findtext("guid") for i in new[1:]], [i.findtext("guid") for i in old])

    def test_changed_notice_and_other_external_links_stop_generation(self):
        for url, title in [
            (MARATHON_URL, "竜王町スポーツ協会の新たな案内"),
            (MARATHON_URL, MARATHON_TITLE.replace("2027", "2028")),
            (MARATHON_URL + "archives/52838099.html", MARATHON_TITLE),
            (MARATHON_URL + "?news=other", MARATHON_TITLE),
            ("https://example.com/", MARATHON_TITLE),
        ]:
            with self.subTest(url=url, title=title):
                with self.assertRaisesRegex(RuntimeError, re.escape(f"Unexpected article URL: {url}")):
                    generate(scraper, self.output, source_html((PLAN_URL, "公式記事"), (url, title)))
                self.assert_preserved()

    def test_thirty_items_after_exclusion(self):
        rows = [(f"/news/{i}.html", f"町の新着 {i}") for i in range(1, 35)]
        source = source_html(*rows[:6], (MARATHON_URL, MARATHON_TITLE), *rows[6:])
        result = items(generate(scraper, self.output, source))
        self.assertEqual([i.findtext("link") for i in result],
                         [urljoin(scraper.SOURCE_URL, url) for url, _ in rows[:30]])

    def test_missing_or_changed_structure_and_zero_items_preserve_rss(self):
        for source, message in [
            ('<div id="news"></div>', "Official news structure changed"),
            (source_html(), "Official new-arrivals list missing"),
            (source_html((MARATHON_URL, MARATHON_TITLE)), "No articles found"),
        ]:
            with self.subTest(source=source):
                with self.assertRaisesRegex(RuntimeError, message):
                    generate(scraper, self.output, source)
                self.assert_preserved()

    def test_http_error_preserves_rss(self):
        error = HTTPError(scraper.DATA_URL, 503, "Service Unavailable", {}, None)
        with patch.object(scraper, "OUTPUT_FILE", str(self.output)), \
                patch.object(scraper.OPENER, "open", side_effect=error) as open_request, \
                patch.object(scraper.time, "sleep"):
            with self.assertRaises(HTTPError):
                scraper.main()
        self.assertEqual(open_request.call_count, 4)
        self.assert_preserved()

    def test_unexpected_redirect_preserves_rss(self):
        open_request = self.enterContext(patch.object(scraper.OPENER, "open"))
        response = open_request.return_value.__enter__.return_value
        response.url = "https://example.com/redirected"
        with patch.object(scraper, "OUTPUT_FILE", str(self.output)), patch.object(scraper.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "Unexpected redirect domain"):
                scraper.main()
        self.assertEqual(open_request.call_count, 4)
        response.read.assert_not_called()
        self.assert_preserved()


def validate_official_source(original_path, source):
    spec = spec_from_file_location("original_ryuoh_scraper", original_path)
    original = module_from_spec(spec)
    spec.loader.exec_module(original)

    captured = html.fromstring(source.encode("utf-8"), parser=html.HTMLParser(encoding="utf-8"))
    links = captured.xpath('//div[@id="shinchaku_content"]//span[@class="list_text"]/a[@href]')
    official_rows = [(urljoin(scraper.SOURCE_URL, a.get("href")), scraper.normalize(a.text_content())) for a in links]
    excluded = [i for i, row in enumerate(official_rows, 1) if row == (MARATHON_URL, MARATHON_TITLE)]
    assert len(excluded) == 1, f"Expected the recorded marathon notice once, found positions {excluded}"
    expected_urls = list(dict.fromkeys(
        url for url, title in official_rows if (url, title) != (MARATHON_URL, MARATHON_TITLE)
    ))

    baseline = Path(scraper.OUTPUT_FILE).read_bytes()
    with TemporaryDirectory() as directory:
        output = Path(directory) / scraper.OUTPUT_FILE
        output.write_bytes(baseline)
        try:
            generate(original, output, source)
        except RuntimeError as error:
            assert str(error) == f"Unexpected article URL: {MARATHON_URL}", str(error)
            assert output.read_bytes() == baseline
            print(f"Original failure reproduced; baseline preserved: {error}")
        else:
            raise AssertionError("The original generator should reject the marathon URL")
        data = generate(scraper, output, source)
        assert generate(scraper, output, source) == data, "RSS changed for identical input"

    old = {item.findtext("link"): item for item in items(baseline)}
    new_items = items(data)
    new = {item.findtext("link"): item for item in new_items}
    assert list(new) == expected_urls[:30], "Candidate did not preserve the expected list order"
    assert PLAN_URL in new and new[PLAN_URL].find("pubDate") is None
    assert SUBDOMAIN_URL in new
    duplicates = {guid: count for guid, count in Counter(i.findtext("guid") for i in new_items).items() if count > 1}
    assert not duplicates
    assert all(item.find("pubDate") is None for item in new_items)

    added = new.keys() - old.keys()
    common = old.keys() & new.keys()
    removed = old.keys() - new.keys()
    assert all(new[url].findtext("guid") == old[url].findtext("guid") for url in common)
    changed = {url for url in common if ElementTree.tostring(new[url]) != ElementTree.tostring(old[url])}
    below_limit = removed & set(expected_urls[30:])
    off_list = removed - set(expected_urls)
    print(f"Official rows={len(links)}; marathon position={excluded[0]}; eligible={len(expected_urls)}")
    print(f"RSS {len(old)} -> {len(new_items)}; added={len(added)}; changed={len(changed)}; "
          f"removed={len(removed)} (below limit={len(below_limit)}, off list={len(off_list)}); "
          f"common GUIDs preserved={len(common)}; duplicate GUIDs={len(duplicates)}")
    for status, urls, records in (
        ("ADDED", added, new), ("CHANGED", changed, new),
        ("BELOW LIMIT", below_limit, old), ("OFF LIST", off_list, old),
    ):
        for url, item in records.items():
            if url in urls:
                print(f"{status}\t{item.findtext('title')}\t{url}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--original", type=Path, required=True)
    parser.add_argument("--official-snapshot", type=Path)
    args = parser.parse_args()
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(RyuohTests))
    if not result.wasSuccessful():
        sys.exit(1)
    source = args.official_snapshot.read_text(encoding="utf-8-sig") if args.official_snapshot else scraper.fetch(scraper.DATA_URL)
    validate_official_source(args.original, source)
