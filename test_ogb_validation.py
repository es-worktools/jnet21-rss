"""Offline tests with mocked response and parsed-node interfaces, no network."""
import os
import runpy
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET

HERE = Path(__file__).resolve().parent
# Repo layout and offline copied layout are both supported.
BASE = HERE.parent / "original" if (HERE.parent / "original").is_dir() else HERE
TARGET = "未来を描く商店街デザイン会議～地域資源を生かした商店街の新たな可能性～を開催します！〖1月12日（火）〗"
URL = "https://www.ogb.go.jp/keisan/3353/f_00/261217_02"

class Cell:
    def __init__(self, text="", links=()):
        self.text, self.links = text, list(links)
    def get_text(self, *args, **kwargs):
        return self.text
    def find_all(self, *args, **kwargs):
        return self.links

class Anchor:
    def __init__(self, title, url, category=None, date="2026年12月17日"):
        self.title, self.url = title, url
        self.row = None if category is None else Cell(links=[
            Cell(category), Cell(date), Cell(title, [self])
        ])
    def get_text(self, *args, **kwargs):
        return self.title
    def get(self, key, default=None):
        return self.url if key == "href" else default
    def find_parent(self, name):
        return self.row if name == "tr" else None

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_cwd = os.getcwd()
        os.chdir(self.tmp.name)
        for name in ("event", "subsidy"):
            shutil.copyfile(BASE / f"ogb-{name}.xml", f"ogb-{name}.xml")
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.chdir, self.old_cwd)

    def baseline(self, name):
        return [Anchor(i.findtext("title"), i.findtext("link"))
                for i in ET.parse(BASE / f"ogb-{name}.xml").findall("./channel/item")]

    def run_feed(self, name, anchors, *, url="https://www.ogb.go.jp/keisan",
                 content_type="text/html", failure=None):
        response = SimpleNamespace(url=url, headers={"Content-Type":content_type},
                                   apparent_encoding="utf-8", text="fixture",
                                   raise_for_status=lambda: None)
        def get(*args, **kwargs):
            self.assertEqual(args[0], "https://www.ogb.go.jp/keisan")
            self.assertIsNot(kwargs.get("verify", True), False)
            if failure:
                raise failure
            return response
        soup = SimpleNamespace(find_all=lambda *args, **kwargs: anchors)
        with patch.dict(sys.modules, {"requests": SimpleNamespace(get=get),
                 "bs4": SimpleNamespace(BeautifulSoup=lambda *a, **k: soup)}):
            runpy.run_path(str(HERE / f"scrape_ogb_{name}.py"))

    def unchanged(self, name):
        self.assertEqual(Path(f"ogb-{name}.xml").read_bytes(), (BASE / f"ogb-{name}.xml").read_bytes())

    def test_baseline_identity_both(self):
        for name in ("event","subsidy"):
            self.run_feed(name, self.baseline(name))
            self.unchanged(name)

    def test_classified_event_only(self):
        old = self.baseline("event")
        self.run_feed("event", [Anchor(TARGET, URL, "イベント"), *old])
        items = ET.parse("ogb-event.xml").findall("./channel/item")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].findtext("link"), URL)
        self.assertEqual(items[1].findtext("guid"), ET.parse(BASE/"ogb-event.xml").findtext("./channel/item/guid"))
        self.run_feed("subsidy", [Anchor(TARGET, URL, "イベント"), *self.baseline("subsidy")])
        self.unchanged("subsidy")

    def test_no_category_false_positives(self):
        for a in [Anchor(TARGET, URL), Anchor(TARGET,URL,"お知らせ"),
                  Anchor(TARGET,URL,"イベント",""),
                  Anchor("職員採用会議",URL,"イベント"),
                  Anchor(TARGET,"https://example.org/keisan/a","イベント"),
                  Anchor(TARGET,"https://www.ogb.go.jp/keisan/a.pdf","イベント")]:
            self.run_feed("event",[a,*self.baseline("event")])
            self.unchanged("event")

    def test_zero_preserves_both(self):
        for name in ("event","subsidy"):
            with self.assertRaisesRegex(RuntimeError,"zero matches"):
                self.run_feed(name,[])
            self.unchanged(name)

    def test_nonzero_decrease_requires_review(self):
        with self.assertRaisesRegex(RuntimeError,"decrease 2 -> 1"):
            self.run_feed("subsidy",self.baseline("subsidy")[:1])
        self.unchanged("subsidy")

    def test_same_count_rotation_is_allowed(self):
        self.run_feed("event",[Anchor("新規セミナー",URL)])
        self.assertEqual(ET.parse("ogb-event.xml").findtext("./channel/item/link"),URL)

    def test_transport_and_response_failures(self):
        for name in ("event","subsidy"):
            for kwargs in ({"failure": OSError("TLS failure fixture")},
                           {"content_type":"application/json"},
                           {"url":"https://example.org/keisan"}):
                with self.assertRaises((OSError,RuntimeError)):
                    self.run_feed(name,self.baseline(name),**kwargs)
                self.unchanged(name)

    def test_replace_failure_preserves(self):
        with patch("ogb_rss_guard.os.replace",side_effect=OSError("write failed")):
            with self.assertRaises(OSError):
                self.run_feed("event",self.baseline("event"))
        self.unchanged("event")

if __name__ == "__main__":
    unittest.main(verbosity=2)
