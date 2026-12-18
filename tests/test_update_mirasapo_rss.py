import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import update_mirasapo_rss as rss

ITEM = """<item><title>記事</title><link>https://mirasapo-plus.go.jp/infomation/123/</link>
<guid>https://mirasapo-plus.go.jp/?p=123</guid><pubDate>Wed, 16 Dec 2026 05:19:21 +0000</pubDate>
<description><![CDATA[<p>本文</p>]]></description></item>"""
CHANNEL = """<title>ミラサポplus</title><link>https://mirasapo-plus.go.jp</link>
<description>経済産業省 中小企業庁</description>"""


def feed(items=ITEM):
    return ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            + CHANNEL + items + '</channel></rss>').encode()


class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.target = Path(self.folder.name) / "mirasapo.xml"
        fixture = os.environ.get("MIRASAPO_NORMAL_FIXTURE")
        self.original = Path(fixture).read_bytes() if fixture else feed()
        self.target.write_bytes(self.original)

    def fake(self, payload, status="200", returncode=0):
        def run(args, **kwargs):
            self.assertTrue(kwargs["check"])
            self.assertIn("--fail", args)
            self.assertIn("--max-time", args)
            Path(args[args.index("--output") + 1]).write_bytes(payload)
            if returncode:
                raise subprocess.CalledProcessError(returncode, args)
            return subprocess.CompletedProcess(args, 0, status, "")
        return patch.object(rss.subprocess, "run", side_effect=run)

    def assert_preserved(self, payload, status="200", returncode=0):
        with self.fake(payload, status, returncode):
            with self.assertRaises((ValueError, ET.ParseError, subprocess.CalledProcessError)):
                rss.update(self.target)
        self.assertEqual(self.original, self.target.read_bytes())
        self.assertEqual([self.target], list(self.target.parent.iterdir()))

    def test_normal_exact_bytes(self):
        payload = feed(ITEM.replace("123", "456"))
        with self.fake(payload):
            self.assertEqual(1, rss.update(self.target))
        self.assertEqual(payload, self.target.read_bytes())

    def test_actual_normal_exact_bytes(self):
        with self.fake(self.original):
            expected = 25 if os.environ.get("MIRASAPO_NORMAL_FIXTURE") else 1
            self.assertEqual(expected, rss.update(self.target))
        self.assertEqual(self.original, self.target.read_bytes())

    def test_html_200(self):
        fixture = os.environ.get("MIRASAPO_BROKEN_FIXTURE")
        self.assert_preserved(Path(fixture).read_bytes() if fixture else b"<html>maintenance</html>")

    def test_well_formed_html_200(self):
        self.assert_preserved(b"<html><body>maintenance</body></html>")

    def test_http_errors(self):
        for code in ("403", "404", "429", "500", "503"):
            with self.subTest(code=code):
                self.assert_preserved(b"partial", code, 22)

    def test_non_200_success(self):
        for code in ("204", "206", "304"):
            with self.subTest(code=code):
                self.assert_preserved(feed(), code)

    def test_network_errors(self):
        for code in (6, 7, 18, 28, 35, 56, 60):
            with self.subTest(code=code):
                self.assert_preserved(b"partial", "000", code)

    def test_malformed(self):
        self.assert_preserved(feed()[:-5])

    def test_empty_body(self):
        self.assert_preserved(b"")

    def test_empty_rss(self):
        self.assert_preserved(feed(""))

    def test_wrong_channel(self):
        self.assert_preserved(feed().replace(b"mirasapo-plus.go.jp", b"example.org"))

    def test_duplicate_guid(self):
        self.assert_preserved(feed(ITEM + ITEM))

    def test_missing_item_fields(self):
        for tag in ("guid", "title", "link", "pubDate", "description"):
            with self.subTest(tag=tag):
                self.assert_preserved(feed(ITEM.replace(f"<{tag}>", f"<invalid{tag}>")
                                               .replace(f"</{tag}>", f"</invalid{tag}>")))

    def test_replace_failure(self):
        with self.fake(feed(ITEM.replace("123", "456"))):
            with patch.object(rss.os, "replace", side_effect=OSError("simulated failure")):
                with self.assertRaises(OSError):
                    rss.update(self.target)
        self.assertEqual(self.original, self.target.read_bytes())
        self.assertEqual([self.target], list(self.target.parent.iterdir()))

    def test_broken_destination_can_recover(self):
        self.target.write_bytes(b"<html/>")
        with self.fake(self.original):
            rss.update(self.target)
        self.assertEqual(self.original, self.target.read_bytes())

    def test_main_fails_explicitly(self):
        with patch.object(rss, "update", side_effect=ValueError("bad feed")):
            self.assertEqual(1, rss.main())


if __name__ == "__main__":
    unittest.main()
