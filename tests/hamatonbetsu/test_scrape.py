import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from scrape_municipality_0124_hamatonbetsu import SOURCE_URL, download_list, parse_list, render_rss, write_rss


def row(news_id=210, title="採用試験 &amp; 募集", published="2026.11.06", href=None):
    if href is None:
        href = f"./detail.php?news={news_id}"
    return (
        '<li class="c-newsList_item"><div class="c-newsList_item_body">'
        f'<a href="{href}">{title}</a><br /> ({published})</div></li>'
    )


def page(*rows):
    return (
        '<article><div class="container_left"><h3>新着情報一覧</h3>'
        '<ul class="c-newsList">' + "".join(rows) + '</ul></div>'
        '<div class="container_right"><a href="./detail.php?news=99">ナビゲーション</a></div></article>'
    ).encode()


class NewsListTest(unittest.TestCase):
    def test_main_list_fields_and_repeatability(self):
        source = page(row(), row(139, "ヒグマの出没情報", "2026.11.05"))
        xml = render_rss(parse_list(source))
        self.assertEqual(xml, render_rss(parse_list(source)))
        items = ET.fromstring(xml).findall("channel/item")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].findtext("title"), "採用試験 & 募集")
        self.assertEqual(items[0].findtext("pubDate"), "Fri, 06 Nov 2026 00:00:00 +0900")
        self.assertEqual(items[0].findtext("link"), f"{SOURCE_URL}detail.php?news=210")
        self.assertEqual(items[0].findtext("guid"), "hamatonbetsu:news:210")

    def test_identical_rows_deduplicate_and_guid_survives_title_edit(self):
        source = page(row(), row(href=f"{SOURCE_URL}detail.php?news=210#top"))
        original = ET.fromstring(render_rss(parse_list(source))).findall("channel/item")
        revised = ET.fromstring(render_rss(parse_list(page(row(title="修正後のタイトル", href=f"{SOURCE_URL.replace('http:', 'https:')}detail.php?news=210"))))).findall("channel/item")
        self.assertEqual(len(original), 1)
        self.assertTrue(revised[0].findtext("link").startswith("https://"))
        self.assertEqual(original[0].findtext("guid"), revised[0].findtext("guid"))

    def test_invalid_input_preserves_previous_output(self):
        changed_pager = page(row()).replace(
            b"</ul></div>", b'</ul><div class="pager"><a href="?page=2">2</a></div></div>'
        )
        invalid_inputs = (
            b"",
            page(),
            b"<html><title>502 Bad Gateway</title></html>",
            page(row()) + b"max_user_connections",
            page(row(published="2026.02.30")),
            page(row(href="https://example.org/news/detail.php?news=210")),
            page(row(title="https://example.org/")),
            page(row(), row(title="A conflicting row")),
            changed_pager,
        )
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "rss.xml"
            destination.write_bytes(b"previous RSS")
            for source in invalid_inputs:
                with self.subTest(source=source), self.assertRaises(ValueError):
                    write_rss(source, destination)
                self.assertEqual(destination.read_bytes(), b"previous RSS")

    @patch("scrape_municipality_0124_hamatonbetsu.build_opener")
    def test_fetches_only_the_list(self, build_opener):
        opener = build_opener.return_value
        response = opener.open.return_value.__enter__.return_value
        response.status = 200
        response.url = SOURCE_URL
        response.headers.get_content_type.return_value = "text/html"
        response.read.return_value = page(row())
        self.assertEqual(len(parse_list(download_list())), 1)
        opener.open.assert_called_once()
        self.assertEqual(opener.open.call_args.args[0].full_url, SOURCE_URL)


if __name__ == "__main__":
    unittest.main()
