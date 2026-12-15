"""Exercise the JCCI script with isolated RSS files and mocked HTTP responses."""

import contextlib
import io
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import call, patch
from xml.etree import ElementTree

import requests


SCRIPT = Path(__file__).resolve().parents[1] / "scrape_jcci_news.py"
SOURCE_URL = "https://www.jcci.or.jp/news/"


def article_link(number, date="2026年12月14日"):
    return (
        f'<li class="m-news-list__item"><a href="/news/article-{number}.html">'
        f'<time datetime="2026-12-14">{date}</time><p>記事 {number}</p>'
        "</a></li>"
    )


def make_response(body, status=200, headers=None):
    response = requests.Response()
    response.url = SOURCE_URL
    response.status_code = status
    response._content = body
    response.headers.update(headers or {})
    return response


def html_body(entries):
    return f"<html><body><ul>{entries}</ul></body></html>".encode()


class JcciNewsTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = self.directory / "jcci-news.xml"

    def generate_responses(self, *responses):
        request_args = {"headers": {"User-Agent": "Mozilla/5.0"}, "timeout": 60}
        urls = [SOURCE_URL, SOURCE_URL + "?page=1&_=123456"]

        with (
            contextlib.chdir(self.directory),
            contextlib.redirect_stdout(io.StringIO()),
            patch("requests.get", side_effect=responses) as get,
            patch("time.time_ns", return_value=123456),
        ):
            try:
                runpy.run_path(str(SCRIPT), run_name="__main__")
            finally:
                self.assertEqual(
                    get.call_args_list,
                    [call(url, **request_args) for url in urls[: len(responses)]],
                )

    def generate(self, entries, status=200):
        self.generate_responses(make_response(html_body(entries), status=status))

    def items(self):
        return ElementTree.parse(self.output).findall("./channel/item")

    def seed_twenty_items(self):
        self.generate("".join(article_link(number) for number in range(20)))
        self.assertEqual(len(self.items()), 20)
        return self.output.read_bytes()

    def test_extracts_articles_using_existing_url_and_date_rules(self):
        self.generate(
            '<li><a href="/news/">2026年12月14日 ニュース</a></li>'
            '<li><a href="/news/index.html">2026年12月14日 一覧</a></li>'
            '<li><a href="/about/">2026年12月14日 概要</a></li>'
            '<li>2026年12月14日 <a href="/news/untitled.html"> </a></li>'
            + article_link(1)
            + article_link(2, "2026-12-14")
            + '<li><a href="/news/article-3.html">記事 3</a></li>'
            '<li><time>2026年12月14日</time></li>'
            '<li><a href="/news/article-4.html">記事 4</a>2026年1月2日</li>'
        )

        items = self.items()
        urls = [SOURCE_URL + "article-1.html", SOURCE_URL + "article-4.html"]
        self.assertEqual([item.findtext("link") for item in items], urls)
        self.assertEqual([item.findtext("guid") for item in items], urls)
        self.assertEqual(items[0].findtext("title"), "2026年12月14日 記事 1")

    def test_updates_existing_twenty_item_feed(self):
        before = self.seed_twenty_items()
        old_guids = [item.findtext("guid") for item in self.items()]

        self.generate("".join(article_link(number) for number in range(21)))

        self.assertNotEqual(self.output.read_bytes(), before)
        guids = [item.findtext("guid") for item in self.items()]
        self.assertEqual(guids, old_guids + [SOURCE_URL + "article-20.html"])

    def test_http_200_with_no_eligible_items_preserves_existing_bytes(self):
        before = self.seed_twenty_items()

        with self.assertRaisesRegex(RuntimeError, r"No JCCI news items extracted \(HTTP 200,"):
            self.generate(article_link(1, "2026-12-14"))

        self.assertEqual(self.output.read_bytes(), before)

    def test_http_200_without_links_does_not_create_a_feed(self):
        with self.assertRaisesRegex(RuntimeError, "No JCCI news items extracted"):
            self.generate("<li>ニュース一覧</li>")

        self.assertFalse(self.output.exists())

    def test_http_error_preserves_existing_bytes(self):
        before = self.seed_twenty_items()

        with self.assertRaises(requests.HTTPError):
            self.generate(article_link(21), status=503)

        self.assertEqual(self.output.read_bytes(), before)

    def test_duplicate_urls_are_excluded_in_document_order(self):
        self.generate(article_link(2) + article_link(2) + article_link(1))

        self.assertEqual(
            [item.findtext("link") for item in self.items()],
            [SOURCE_URL + "article-2.html", SOURCE_URL + "article-1.html"],
        )

    def test_same_html_produces_identical_xml(self):
        entries = article_link(1) + article_link(2)
        self.generate(entries)
        before = self.output.read_bytes()

        self.generate(entries)

        self.assertEqual(self.output.read_bytes(), before)

    def test_caps_output_at_thirty_unique_items(self):
        self.generate(
            article_link(0) + "".join(article_link(number) for number in range(35))
        )

        self.assertEqual(
            [item.findtext("link") for item in self.items()],
            [f"{SOURCE_URL}article-{number}.html" for number in range(30)],
        )


    def test_invalid_utf8_after_valid_items_retries_first_page(self):
        self.seed_twenty_items()
        partial = make_response(html_body(article_link(99)) + b"\xe9")
        complete = make_response(html_body("".join(article_link(n) for n in range(1, 21))))

        self.generate_responses(partial, complete)
        first = self.output.read_bytes()
        self.generate_responses(partial, complete)

        self.assertEqual(len(self.items()), 20)
        self.assertEqual(self.items()[0].findtext("guid"), SOURCE_URL + "article-1.html")
        self.assertEqual(self.output.read_bytes(), first)

    def test_utf8_partial_with_matching_length_preserves_existing_bytes(self):
        before = self.seed_twenty_items()
        # One complete article and an ASCII cut through an open tag.
        body = html_body(article_link(99)).split(b"</ul>", 1)[0] + b'<li class="'
        partial = make_response(body, headers={"Content-Length": str(len(body))})

        with self.assertRaisesRegex(RuntimeError, "missing its closing tags"):
            self.generate_responses(partial, partial)

        self.assertEqual(self.output.read_bytes(), before)

    def test_content_length_mismatch_rejects_parseable_html(self):
        before = self.seed_twenty_items()
        body = html_body("".join(article_link(n) for n in range(20)))
        partial = make_response(body, headers={"Content-Length": str(len(body) + 100)})

        with self.assertRaisesRegex(RuntimeError, "Content-Length mismatch"):
            self.generate_responses(partial, partial)

        self.assertEqual(self.output.read_bytes(), before)

    def test_compressed_content_length_is_not_compared_with_decoded_size(self):
        body = html_body(article_link(1))
        response = make_response(body, headers={
            "Content-Encoding": "gzip",
            "Content-Length": "100",
        })
        self.generate_responses(response)
        self.assertEqual(len(self.items()), 1)

    def test_http_partial_content_preserves_existing_bytes(self):
        before = self.seed_twenty_items()
        body = html_body("".join(article_link(n) for n in range(20)))
        partial = make_response(body, status=206, headers={"Content-Range": "bytes 0-999/2000"})

        with self.assertRaisesRegex(RuntimeError, "Expected a complete JCCI response"):
            self.generate_responses(partial, partial)

        self.assertEqual(self.output.read_bytes(), before)

    def test_transport_truncation_retries_only_once(self):
        before = self.seed_twenty_items()
        error = requests.exceptions.ChunkedEncodingError("premature end of body")

        with self.assertRaises(requests.exceptions.ChunkedEncodingError):
            self.generate_responses(error, error)

        self.assertEqual(self.output.read_bytes(), before)

    def test_well_formed_large_drop_preserves_existing_bytes(self):
        before = self.seed_twenty_items()

        for count in (1, 9, 10):
            with self.subTest(count=count):
                with self.assertRaisesRegex(RuntimeError, f"dropped from 20 to {count}"):
                    self.generate("".join(article_link(n) for n in range(count)))
                self.assertEqual(self.output.read_bytes(), before)

    def test_well_formed_small_drop_with_new_guids_can_update(self):
        self.seed_twenty_items()

        self.generate("".join(article_link(n) for n in range(30, 49)))
        first = self.output.read_bytes()
        self.generate("".join(article_link(n) for n in range(30, 49)))

        self.assertEqual(len(self.items()), 19)
        self.assertEqual(self.items()[0].findtext("guid"), SOURCE_URL + "article-30.html")
        self.assertEqual(self.output.read_bytes(), first)

    def test_failed_recovery_does_not_create_an_output_file(self):
        partial = make_response(b"<html><body>" + article_link(99).encode())

        with self.assertRaisesRegex(RuntimeError, "missing its closing tags"):
            self.generate_responses(partial, partial)

        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
