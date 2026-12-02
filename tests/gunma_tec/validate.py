"""0036 rollover, release history and source integrity checks."""
import argparse
from contextlib import chdir
from datetime import date, datetime
from hashlib import sha256
from html import escape
from importlib import import_module
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from xml.etree.ElementTree import fromstring

import requests
from bs4 import BeautifulSoup

SITE = "https://www.tec-lab.pref.gunma.jp"
PAGES = "https://es-worktools.github.io/jnet21-rss"
FEED = os.environ["GUNMA_FEED"]
SCRIPT = f"scrape_gunma_tec_{FEED}.py"
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
generator = import_module(SCRIPT.removesuffix(".py"))
RSS_FILE = generator.OUTPUT_FILE


def properties(xml):
    return [
        tuple(item.findtext(field) for field in ("title", "link", "guid"))
        for item in fromstring(xml).findall("./channel/item")
    ]


def produce(path, fetch, today):
    generator.write_feed(path, "test", "test", generator.candidates, today, fetch)
    return properties(path.read_bytes()) if path.exists() else []


def news_row(path, published, title="企業向け実証支援の募集", category="その他"):
    return f"""<a href="{escape(path)}"><div class="information__row__contents">
      <div class="information__row__contents__date">{escape(published)}</div>
      <div class="information__row__contents__category">{escape(category)}</div>
      <div class="information__row__contents__sentense">{escape(title)}</div>
    </div></a>"""


def news_page(*rows):
    return '<div class="information"><div class="information__row">' + "".join(rows) + '</div></div>'


def seminar_card(path, schedule, title="分析技術講習会の開催について", status=""):
    return f"""<section class="category_card"><a href="{escape(path)}">
      <h3 class="category_card_box_ttl">{escape(title)}</h3>
      <dl><dt>開催日</dt><dd>{escape(schedule)}</dd></dl>
      <dl><dt>受講料</dt><dd>無料</dd></dl>
      <div class="category_card_box_tag">科学・分析</div>
      <div class="category_card_box_period">{escape(status)}</div>
    </a></section>"""


def seminar_page(*cards):
    return '<div class="seminar_container">' + "".join(cards) + '</div>'


def detail(text, label="募集期間"):
    return f"<h3>{escape(label)}</h3><img src=''><p>{escape(text)}</p>"


class RolloverTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / RSS_FILE

    def source(self, row_ids, empty=False):
        if FEED == "news":
            rows = [news_row(f"/info/{i}/", "2026.12.30") for i in row_ids]
            return news_page(*rows, *(["現在、お知らせはありません。"] if empty else []))
        cards = [seminar_card(f"/seminar/{i}/", "令和９年３月３０日") for i in row_ids]
        return seminar_page(*cards, *(["現在、開催予定の研修・セミナーはありません。"] if empty else []))

    def feed(self, page, when, details=None):
        def fetch(url):
            if url == generator.SOURCE_URL:
                return page
            return (details or {}).get(url, "")
        return produce(self.path, fetch, when)

    @unittest.skipUnless(FEED == "news", "news only")
    def test_news_calendar_year_no_title_year_and_mixed_applications(self):
        page = news_page(
            news_row("/info/cross-year/", "2026.10.20"),
            news_row("/info/future-fiscal/", "２０２６．１２．２０", "令和９年度 事業公募"),
            news_row("/info/recent/", "令和８年１２月２８日"),
            news_row("/info/expired/", "2026.12.30"),
            news_row("/info/old/", "2024.2.19"),
            news_row("/info/closed/", "2026.12.30", "募集を終了しました"),
            news_row("/seminar/own/", "2026.12.30"),
            news_row("/info/course/", "2026.12.30", category="研修・セミナー"),
            news_row("/info/recruit/", "2026.12.30", "職員を募集します"),
            news_row("/info/tender/", "2026.12.30", "入札参加企業募集"),
            news_row("/info/recovery/", "2026.12.30", "利用予約停止 支援情報"),
            news_row("/info/resource.pdf?download=1", "2026.12.30"),
            news_row("https://example.org/info/other/", "2026.12.30"),
        )
        details = {
            f"{SITE}/info/cross-year/": detail("令和８年１２月２０日～令和９年２月１日"),
            f"{SITE}/info/future-fiscal/": detail("12/20～1/15"),
            f"{SITE}/info/expired/": detail("募集は終了しました。", "申請期間"),
        }
        expected = [f"{SITE}/info/{name}/" for name in ("cross-year", "future-fiscal", "recent")]
        for when in (date(2026, 12, 31), date(2027, 1, 1)):
            self.path.unlink(missing_ok=True)
            self.assertEqual([row[1] for row in self.feed(page, when, details)], expected)

    @unittest.skipUnless(FEED == "news", "news only")
    def test_news_fiscal_year_and_separate_implementation_period(self):
        page = news_page(
            news_row("/info/next-fy/", "2027.3.1", "令和９年度 共同研究公募"),
            news_row("/info/expired/", "2027.3.20", "令和８年度の支援事業"),
        )
        details = {
            f"{SITE}/info/next-fy/": detail("2027年3月1日～2027年4月15日"),
            f"{SITE}/info/expired/": detail("令和９年４月１５日", "実施期間") + detail("2027/03/30"),
        }
        for when in (date(2027, 3, 31), date(2027, 4, 1)):
            self.path.unlink(missing_ok=True)
            self.assertEqual([row[1] for row in self.feed(page, when, details)], [f"{SITE}/info/next-fy/"])

    @unittest.skipUnless(FEED == "news", "news only")
    def test_news_dated_featured_preserves_homepage_coverage(self):
        page = news_page(news_row("/info/new/", "2026.12.30")) + """
        <div class="pickup"><div class="pickup__row">
          <div class="pickup__row__contents__wrapper">
            <a href="/info/pickup/">
              <div class="pickup__row__contents__wrapper__title">企業支援の公募</div>
              <div class="pickup__row__contents__wrapper__date">２０２６．１２．２９</div>
            </a>
          </div>
          <div class="pickup__row__contents__wrapper">
            <a href="/info/standing/">
              <div class="pickup__row__contents__wrapper__title">固定の研究支援案内</div>
            </a>
          </div>
        </div></div>
        """
        current = self.feed(page, date(2027, 1, 1))
        self.assertEqual([item[1] for item in current], [f"{SITE}/info/new/", f"{SITE}/info/pickup/"])
        self.assertEqual(self.feed(page, date(2027, 1, 1)), current)

    @unittest.skipUnless(FEED == "seminar", "seminar only")
    def test_seminar_calendar_year_and_mixed_events(self):
        page = seminar_page(
            seminar_card("/seminar/cross/", "２０２６年１１月～２０２７年２月 DAY 1 2026年11月30日 DAY 6 2027年2月15日"),
            seminar_card("/seminar/fy/", "２月　１７日", "令和８年度の講習会"),
            seminar_card("/seminar/next-fy/", "２０２７年４月２０日", "２０２７年度 分析講習会"),
            seminar_card("/seminar/ended/", "令和８年９月１７日"),
            seminar_card("/seminar/closed/", "令和９年２月１４日", status="開催 終了"),
            seminar_card("/seminar/recruit-closed/", "令和９年２月１４日", title="【受付終了】分析講習会"),
            seminar_card("/seminar/unknown-old/", "11月6日"),
            seminar_card("/information/not-course/", "令和９年４月１４日"),
            seminar_card("https://example.org/seminar/other/", "令和９年４月１４日"),
            seminar_card("/seminar/program.pdf?dl=1", "令和９年４月１４日"),
            seminar_card("/seminar/", "令和９年４月１４日"),
        )
        expected = [f"{SITE}/seminar/{value}/" for value in ("cross", "fy", "next-fy")]
        for when in (date(2026, 12, 31), date(2027, 1, 1)):
            self.path.unlink(missing_ok=True)
            self.assertEqual([row[1] for row in self.feed(page, when)], expected)

    @unittest.skipUnless(FEED == "seminar", "seminar only")
    def test_seminar_fiscal_year_transition_and_end(self):
        page = seminar_page(
            seminar_card("/seminar/in-progress/", "2027/3/31 ～ 4/2", "令和８年度継続講習"),
            seminar_card("/seminar/next/", "４月１８日", "２０２７年度 新講習会のお知らせ"),
            seminar_card("/seminar/ended/", "令和９年３月３０日", "令和８年度 分析技術講演会"),
        )
        for when in (date(2027, 3, 31), date(2027, 4, 1)):
            self.path.unlink(missing_ok=True)
            self.assertEqual(
                [row[1] for row in self.feed(page, when)],
                [f"{SITE}/seminar/in-progress/", f"{SITE}/seminar/next/"],
            )

    def test_guid_preserved_across_edits_and_rerun(self):
        when = date(2026, 12, 31)
        old = self.feed(self.source(["old"]), when)
        baseline = self.path.read_bytes()
        edited = self.source(["old"]).replace("について", "のお知らせ").replace("実証支援", "実証事業")
        self.assertEqual(self.feed(edited, date(2027, 1, 1)), old)
        self.assertEqual(self.path.read_bytes(), baseline)
        self.assertEqual(self.feed(self.source(["new", "old"]), date(2027, 1, 1))[1:], old)
        updated = self.path.read_bytes()
        self.assertEqual(len(properties(updated)), 2)
        self.assertEqual(len({item[2] for item in properties(updated)}), 2)
        self.feed(self.source(["new", "old"]), date(2027, 1, 1))
        self.assertEqual(self.path.read_bytes(), updated)

    def test_http_errors_and_structure_change_keep_rss(self):
        when = date(2026, 12, 31)
        self.feed(self.source(["old", "old2", "old3"]), when)
        baseline = self.path.read_bytes()
        bad_response = Mock(url=generator.SOURCE_URL)
        bad_response.raise_for_status.side_effect = requests.HTTPError("503")
        with patch.object(requests, "get", return_value=bad_response):
            with self.assertRaises(requests.HTTPError):
                produce(self.path, generator.fetch_html, when)
        self.assertEqual(self.path.read_bytes(), baseline)
        for html in ("<html>maintenance</html>", self.source([]), self.source(["new"]).replace(
            "__contents__date" if FEED == "news" else "開催日", "moved",
        )):
            with self.assertRaises(ValueError):
                self.feed(html, when)
            self.assertEqual(self.path.read_bytes(), baseline)

    def test_partial_shrink_valid_empty_long_quiet_then_new(self):
        when = date(2026, 12, 31)
        initial = self.feed(self.source(["one", "two", "three"]), when)
        baseline = self.path.read_bytes()
        for html, check in (
            (self.source(["one"]), date(2027, 1, 1)),
            (self.source(["one", "two", "three"]), date(2027, 4, 1)),
            (self.source([], empty=True), date(2027, 4, 1)),
            (self.source([], empty=True), date(2028, 9, 1)),
        ):
            self.assertEqual(self.feed(html, check), initial)
            self.assertEqual(self.path.read_bytes(), baseline)
        page = (
            news_page(news_row("/info/resumed/", "2028.9.1"))
            if FEED == "news" else seminar_page(seminar_card("/seminar/resumed/", "2028年9月18日"))
        )
        resumed = self.feed(page, date(2028, 9, 1))
        self.assertEqual(resumed[1:], initial)
        self.assertIn("/resumed/", resumed[0][1])

    def test_cap_and_new_at_front_without_replay(self):
        ids = [f"item-{i}" for i in range(35)]
        when = date(2026, 12, 31)
        original = self.feed(self.source(ids), when)
        self.assertEqual(len(original), 30)
        next_page = self.source(["new"] + ids)
        updated = self.feed(next_page, when)
        self.assertEqual(len(updated), 30)
        self.assertIn("/new/", updated[0][1])
        self.assertEqual(updated[1:], original[:29])
        self.assertEqual(self.feed(next_page, when), updated)

    def test_cap_respects_official_reordering_without_replay(self):
        ids = [f"item-{i}" for i in range(30)]
        when = date(2026, 12, 31)
        old = self.feed(self.source(ids), when)
        page = self.source(["new", ids[-1], *ids[:-1]])
        updated = self.feed(page, when)
        self.assertEqual(len(updated), 30)
        self.assertEqual(updated[1:], old[:28] + old[-1:])
        self.assertEqual(self.feed(page, when), updated)

    @unittest.skipUnless(FEED == "news", "news only")
    def test_news_failed_detail_does_not_delay_independent_notices(self):
        when = date(2026, 12, 31)
        old = self.feed(self.source(["old"]), when)
        page = self.source(["deferred", "new", "old"])

        def fetch(url):
            if url == generator.SOURCE_URL:
                return page
            if "/deferred/" in url:
                raise requests.HTTPError("503")
            return ""

        updated = produce(self.path, fetch, when)
        self.assertEqual(updated[1:], old)
        self.assertIn("/new/", updated[0][1])
        resumed = self.feed(page, when)
        self.assertIn("/deferred/", resumed[0][1])
        self.assertEqual(resumed[1:], updated)

    def test_write_failure_keeps_original_and_clean_temp(self):
        when = date(2026, 12, 31)
        self.feed(self.source(["old"]), when)
        baseline = self.path.read_bytes()
        with patch.object(Path, "replace", side_effect=OSError("fake rename failure")):
            with self.assertRaises(OSError):
                self.feed(self.source(["new", "old"]), when)
        self.assertEqual(self.path.read_bytes(), baseline)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])


def live(baseline):
    raw = generator.fetch_html(generator.SOURCE_URL)
    response = requests.get(f"{PAGES}/{RSS_FILE}", timeout=35)
    response.raise_for_status()
    published = response.content
    previous = properties(published)
    assert previous and len(previous) <= 30
    assert len({entry[2] for entry in previous}) == len(previous)
    reference = properties(Path(RSS_FILE).read_bytes())
    assert previous == reference, "Published Pages and branch-base XML differ"
    print(f"Fixed official HTML SHA-256: {sha256(raw.encode()).hexdigest()}")
    print(f"Published Pages and branch-base XML: {len(previous)} exact title/URL/GUID matches")

    soup = BeautifulSoup(raw, "html.parser")
    selector = (
        ".information > .information__row > a, .pickup > .pickup__row .pickup__row__contents__wrapper > a[href]"
        if FEED == "news" else ".seminar_container > section > a"
    )
    official = {generator.url_key(generator.article_url(a)): generator.clean_text(a)
                for a in soup.select(selector) if generator.article_url(a)}
    for title, url, guid in previous:
        key = generator.url_key(url)
        assert key in official, f"Published item missing from current official list: {url}"
        actual = official[key].replace("open_in_new", "").strip()
        assert actual == title or actual == f"{title} New", (actual, title)
        print(f"Matched official title/URL: {title} | {guid}")

    details = {}

    def fetch(url):
        if url == generator.SOURCE_URL:
            return raw
        if url not in details:
            details[url] = generator.fetch_html(url)
        return details[url]

    if FEED == "news":
        for title, url, _ in previous:
            published_on = generator.publication_date(title.split()[0])
            print(f"Official deadline for {url}: {generator.recruitment_details(fetch(url), published_on)}")

    old = compile(Path(baseline).read_text(), SCRIPT, "exec")
    print(f"Official listing rows: {len(soup.select(selector))}")
    for day in (date(2026, 12, 2), date(2026, 12, 31), date(2027, 1, 1),
                date(2027, 3, 31), date(2027, 4, 1)):
        with TemporaryDirectory() as directory, chdir(directory):
            path = Path(RSS_FILE)

            class Clock(datetime):
                @classmethod
                def now(cls):
                    return cls.combine(day, datetime.min.time())

            with patch.object(requests, "get", return_value=Mock(text=raw)), patch("datetime.datetime", Clock):
                exec(old, {})
            legacy = properties(path.read_bytes())
            path.write_bytes(published)
            candidate = produce(path, fetch, day)
            first = path.read_bytes()
            assert produce(path, fetch, day) == candidate
            assert path.read_bytes() == first
            assert set(previous).issubset(candidate)
            assert len(candidate) <= 30
            assert first == published or len(candidate) > len(previous)
            active = generator.candidates(raw, day, fetch, set())
            added = [entry for entry in candidate if entry not in previous]
            print(f"{day} | legacy={len(legacy)} candidate={len(candidate)} "
                  f"preserved={len(previous)} new={len(added)} "
                  f"eligible_without_history={len(active)} rerun=identical")
            for _, url in active:
                print(f"  Eligible: {url}")
            for title, url, guid in added:
                print(f"  New: {title} | {url} | {guid}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", metavar="LEGACY_SCRIPT")
    args, other = parser.parse_known_args()
    if args.live:
        live(args.live)
    else:
        unittest.main(argv=[__file__, *other])
