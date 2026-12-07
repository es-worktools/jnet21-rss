"""Validate the JFC feed candidate against a pinned production revision."""
import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
import hashlib
from html import escape
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urljoin
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup
import requests


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import scrape_jfc_news as jfc


BASE = "87bf432ee6e2c00abb02e296d25e484ad83a8311"
UTC = timezone.utc
BEFORE = datetime(2026, 12, 31, 14, 59, 59, tzinfo=UTC)
AFTER = datetime(2026, 12, 31, 15, 0, tzinfo=UTC)
RATE_URL = "https://www.jfc.go.jp/n/rate/index.html"
PDF = "https://www.jfc.go.jp/n/release/pdf/topics_261127b.pdf"
PRECEDING_PDF = PDF.replace("127b.", "127a.")


def make_article(iso, title, url):
    return jfc.Article(date.fromisoformat(iso), title, url)


def row(iso, *links, nested=""):
    day = date.fromisoformat(iso)
    titles = "".join(f'<a href="{escape(url)}">{escape(title)}</a>' for title, url in links)
    return f"""<li class="p-information-list-item"><div class="p-information-list-item-inner">
<div class="p-information-list-meta"><time datetime="{iso}">{day:%Y年%m月%d日}</time></div>
<div class="link">{titles}{nested}</div>
</div></li>"""


def html(year, release="", info="", *, advertise=None):
    nav = [year] if advertise is None else [year, advertise]
    links = "".join(f'<a href="/n/news/{value}/">{value}年</a>' for value in nav)
    return f"""<h1>ニュースリリース・お知らせ（{year}年）</h1>
<main><div class="p-page-news"><div class="p-anchor-link">{links}</div>
<div class="p-page-news-content" data-tab="release"><ul class="p-information-list">{release}</ul></div>
<div class="p-page-news-content" data-tab="info"><ul class="p-information-list">{info}</ul></div>
</div></main>""".encode("utf-8")


def response(content=b"", status=200):
    result = requests.Response()
    result.status_code = status
    result._content = content
    return result


def reader(replies, calls=None):
    def get(url, **kwargs):
        if calls is not None:
            calls.append(url)
        result = replies[int(url.rstrip("/").split("/")[-1])]
        if isinstance(result, Exception):
            raise result
        return result
    return get


def rss_items(data):
    return [
        {field: node.findtext(field) for field in ("title", "link", "guid")}
        for node in ET.fromstring(data).findall("./channel/item")
    ]


class FixedInputs(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name) / "jfc-news.xml"
        self.old = [
            make_article((date(2026, 12, 31) - timedelta(days=index)).isoformat(),
                         f"前年 {index}", f"/article/{index}")
            for index in range(30)
        ]
        self.previous_html = html(2026, self.old_rows())
        self.older_html = html(2025, row("2025-12-31", ("さらに前の記事", "/older")))
        self.seed(self.old)

    def old_rows(self, articles=None):
        if articles is None:
            articles = self.old
        return "".join(row(a.published.isoformat(), (a.title, a.url)) for a in articles)

    def seed(self, articles, year=2026):
        absolute = [
            jfc.Article(a.published, a.title, urljoin(jfc.page_url(year), a.url))
            for a in articles
        ]
        self.output.write_bytes(jfc.render_rss(absolute, jfc.page_url(year)))

    def assert_preserved_on_failure(self, replies, error=jfc.SourceError):
        before = self.output.read_bytes()
        with self.assertRaises(error):
            jfc.generate(self.output, now=AFTER, get=reader(replies))
        self.assertEqual(before, self.output.read_bytes())

    def test_jst_boundary(self):
        calls = []
        jfc.generate(self.output, now=BEFORE, get=reader({
            2025: response(self.older_html), 2026: response(self.previous_html),
        }, calls))
        self.assertEqual([jfc.page_url(2025), jfc.page_url(2026)], calls)
        before = self.output.read_bytes()
        calls.clear()
        jfc.generate(self.output, now=AFTER, get=reader({
            2026: response(self.previous_html), 2027: response(status=404),
        }, calls))
        self.assertEqual([jfc.page_url(2026), jfc.page_url(2027)], calls)
        self.assertEqual(before, self.output.read_bytes())

    def test_unpublished_404_and_recognized_zero_keep_all_30(self):
        reference = self.output.read_bytes()
        explicit_empty = html(2027).decode().replace(
            '<ul class="p-information-list"></ul>', "ニュースリリースはありません。", 1
        ).encode()
        for new_page in (response(status=404), response(html(2027)), response(explicit_empty)):
            with self.subTest(status=new_page.status_code, size=len(new_page.content)):
                jfc.generate(self.output, now=AFTER, get=reader({
                    2026: response(self.previous_html), 2027: new_page,
                }))
                self.assertEqual(reference, self.output.read_bytes())

    def test_few_articles_replace_only_oldest_with_stable_sort_and_deduplication(self):
        current = html(
            2027,
            row("2027-01-01", ("新年記事", "/new"), ("関連資料", "/new/appendix"))
            + row("2026-12-31", (self.old[0].title, self.old[0].url)),
            row("2027-01-01", ("同日別記事", "/new/info")),
        )
        old_xml = rss_items(self.output.read_bytes())
        replies = {2026: response(self.previous_html), 2027: response(current)}
        first = jfc.generate(self.output, now=AFTER, get=reader(replies))
        saved = self.output.read_bytes()
        second = jfc.generate(self.output, now=AFTER, get=reader(replies))
        self.assertEqual(first, second)
        self.assertEqual(saved, self.output.read_bytes())
        current_xml = rss_items(saved)
        self.assertEqual([entry["title"] for entry in current_xml[:3]], ["新年記事", "関連資料", "同日別記事"])
        self.assertEqual(len(current_xml), 30)
        self.assertEqual(current_xml[3:], old_xml[:27])
        self.assertEqual(len({e["guid"] for e in current_xml}), 30)
        self.assertEqual(jfc.page_url(2027), ET.fromstring(saved).findtext("./channel/link"))

    def test_abnormal_responses_preserve_feed_bytes(self):
        malformed = html(2027, row("2027-01-01", ("article", "/new"))).replace(
            b'datetime="2027-01-01"', b'datetime="2027-02-30"'
        )
        cases = (
            (response(b"<html>error</html>"), jfc.SourceError),
            (response(malformed), jfc.SourceError),
            (response(html(2027).replace(b'<ul class="p-information-list"></ul>', b"")), jfc.SourceError),
            (response(status=302), jfc.SourceError),
            (response(status=503), requests.HTTPError),
            (requests.Timeout("timed out"), requests.Timeout),
        )
        for failure, error in cases:
            with self.subTest(failure=failure):
                self.assert_preserved_on_failure({2026: response(self.previous_html), 2027: failure}, error)
        for error in (response(status=404), response(html(2026))):
            with self.subTest(previous=error.status_code):
                self.assert_preserved_on_failure({2026: error})

    def test_advertised_or_previously_used_current_page_failure(self):
        advertised = html(2026, self.old_rows(), advertise=2027)
        self.assert_preserved_on_failure({2026: response(advertised), 2027: response(status=404)})
        self.seed(self.old, year=2027)
        self.assert_preserved_on_failure({2026: response(self.previous_html), 2027: response(status=404)})
        self.assert_preserved_on_failure({2026: response(self.previous_html), 2027: response(html(2027))})

    def test_replacement_on_reused_link_notifies_and_preserves_old_entry(self):
        previous = make_article("2026-12-31", "金利が変わりました", RATE_URL)
        self.seed([previous, *self.old[:-1]])
        new_listing = row("2027-01-01", ("金利が変わりました", RATE_URL))
        new_listing += row("2027-01-01", ("別募集です", RATE_URL))
        # The old rate item was removed from the source while both notices were posted.
        chosen = jfc.generate(self.output, now=AFTER, get=reader({
            2026: response(html(2026, self.old_rows(self.old[:-1]))),
            2027: response(html(2027, info=new_listing + new_listing)),
        }))
        rate_entries = [a for a in chosen if a.url == RATE_URL]
        self.assertEqual(len(rate_entries), 3)
        self.assertEqual(len({a.guid for a in rate_entries}), 3)
        self.assertEqual(rate_entries[-1], previous)
        self.assertEqual(rate_entries[0].title, previous.title)
        self.assertEqual(rate_entries[0].published, date(2027, 1, 1))

    def test_verified_correction_reenters_with_old_guid_and_no_url_wide_reuse(self):
        _, previous = jfc.read_previous(self.output)
        corrected = next(
            a for a in jfc.parse_year(
                html(2026, row("2026-11-27", (CORRECTION_TITLE, PDF))), 2026
            ).articles
        )
        self.assertNotEqual(corrected.guid, corrected.canonical_guid)
        self.assertNotIn(corrected.guid, previous)
        unchanged = jfc.select_articles([
            make_article("2026-12-01", "newer", f"/{index}") for index in range(30)
        ], [corrected])
        self.assertNotIn(corrected, unchanged)
        reentry = jfc.select_articles(unchanged[:-1], [corrected])
        xml = rss_items(jfc.render_rss(reentry, jfc.page_url(2026)))
        self.assertEqual(xml[-1]["guid"], jfc.PUBLISHED_CORRECTIONS[corrected.canonical_guid])
        self.assertNotEqual(make_article("2026-11-28", corrected.title, PDF).guid, corrected.guid)

    def test_unknown_old_guid_is_an_error_instead_of_reusing_for_similar_article(self):
        xml = self.output.read_bytes()
        first = rss_items(xml)[0]["guid"]
        self.output.write_bytes(xml.replace(first.encode(), (jfc.GUID_PREFIX + "0" * 64).encode()))
        self.assert_preserved_on_failure({2026: response(self.previous_html), 2027: response(html(2027))})

    def test_dates_in_headlines_and_nested_content_do_not_escape_row(self):
        source = html(2026,
                      row("2026-11-27", ("2027年1月10日に開催", PRECEDING_PDF),
                          nested="<p>2027年1月20日締切</p>")
                      + row("2026-11-27", (CORRECTION_TITLE, PDF), ("補足", "/pdf/help")))
        got = jfc.parse_year(source, 2026).articles
        self.assertEqual([a.published.isoformat() for a in got], ["2026-11-27"] * 3)
        self.assertEqual([a.url for a in got], [PRECEDING_PDF, PDF, "https://www.jfc.go.jp/pdf/help"])


CORRECTION_TITLE = (
    "令和8年5月23日から9月30日までの間の豪雨及び暴風雨による災害により被害を受けた農業者を"
    "対象とする金利負担軽減措置について"
)


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args])


def run_legacy(html_bytes, year, legacy_code):
    class FixedClock(datetime):
        @classmethod
        def now(cls):
            return cls(year, 12, 7)

    with TemporaryDirectory() as directory:
        cwd = Path.cwd()
        try:
            os.chdir(directory)
            scope = {}
            with patch("datetime.datetime", FixedClock), patch("requests.get", return_value=response(html_bytes)):
                exec(legacy_code, scope)
            return Path("jfc-news.xml").read_bytes(), scope["items"]
        finally:
            os.chdir(cwd)


def describe(article, rank=None):
    return {
        "rank": rank, "published": article.published.isoformat(),
        "title": article.title, "link": article.url, "guid": article.guid,
        "canonical_guid": article.canonical_guid,
    }


def publication_dates(items):
    return {(title, url): dt for _, dt, title, url in items}


def compare_items(old_xml, proposed, all_proposed):
    old = rss_items(old_xml)
    new = [describe(article, index) for index, article in enumerate(proposed, 1)]
    availability = {article.guid for article in all_proposed}
    new_by_guid = {item["guid"]: item for item in new}
    old_by_guid = {item["guid"]: item for item in old}
    changes = [
        {"before_rank": rank, **new_by_guid[item["guid"]]}
        for rank, item in enumerate(old, 1)
        if item["guid"] in new_by_guid and rank != new_by_guid[item["guid"]]["rank"]
    ]
    removed = [
        {"rank": rank, "reason": "top_30_limit" if item["guid"] in availability else "unmatched", **item}
        for rank, item in enumerate(old, 1) if item["guid"] not in new_by_guid
    ]
    added = [item for item in new if item["guid"] not in old_by_guid]
    return {
        "before_count": len(old), "after_count": len(new),
        "maintained_guids": len(new) - len(added), "added": added, "removed": removed,
        "rank_changes": changes,
        "changed_guids_same_title_and_link": [
            {"before": before, "after": after}
            for before in removed for after in added
            if (before["title"], before["link"]) == (after["title"], after["link"])
        ],
    }


def audit_history(all_articles):
    current = defaultdict(set)
    for article in all_articles:
        current[(article.title, article.url)].add(article.guid)
    commits = git("log", "--format=%H", BASE, "--", "jfc-news.xml").decode().splitlines()
    seen = {}
    for commit in commits:
        for item in rss_items(git("show", f"{commit}:jfc-news.xml")):
            key = (item["title"], item["link"], item["guid"])
            seen.setdefault(key, commit)
    counts = Counter()
    for (title, url, guid), commit in seen.items():
        guids = current.get((title, url))
        if guids is None:
            counts["absent_from_current_html"] += 1
        elif guid in guids:
            counts["maintained"] += 1
        else:
            raise AssertionError(f"Historical GUID requires review: {commit} {url} {guid}")
    return {"snapshots": len(commits), "unique_items": len(seen), **counts}


def audit_live(snapshots, output):
    legacy_code = compile(git("show", f"{BASE}:scrape_jfc_news.py"), "legacy_jfc.py", "exec")
    baseline = git("show", f"{BASE}:jfc-news.xml")
    documents = {year: (snapshots / f"{year}.html").read_bytes() for year in (2025, 2026)}
    corrected = {}
    legacy = {}
    annual = {}
    for year, content in documents.items():
        old_xml, old_all = run_legacy(content, year, legacy_code)
        new_all = jfc.parse_year(content, year).articles
        corrected[year] = new_all
        legacy[year] = (old_xml, old_all)
        old_dates = publication_dates(old_all)
        official = {
            (title, link, day)
            for title, link, day in (
                (anchor.get_text(" ", strip=True), urljoin(jfc.page_url(year), anchor["href"]),
                 anchor.find_parent("li", class_="p-information-list-item").time["datetime"])
                for anchor in BeautifulSoup(content, "html.parser").select(
                    "ul.p-information-list > li.p-information-list-item a[href]"
                )
            )
        }
        assert {
            (" ".join(a.title.split()), a.url, a.published.isoformat()) for a in new_all
        } == {(" ".join(title.split()), link, day) for title, link, day in official}
        reported = {
            (a.title, a.url, a.published.strftime("%Y年%m月%d日")) for a in new_all
        }
        source_by_key = defaultdict(list)
        for article in new_all:
            source_by_key[(article.title, article.url)].append(article.published)
        annual[year] = {
            "html_sha256": hashlib.sha256(content).hexdigest(),
            "legacy_all": len(old_all), "corrected_all": len(new_all),
            "added_by_parser": [
                describe(a) for a in new_all if (a.title, a.url) not in old_dates
            ],
            "removed_by_parser": [
                {"title": t, "link": u, "legacy_date": dt}
                for (t, u), dt in old_dates.items() if (t, u) not in source_by_key
            ],
            "misdated_by_legacy": [
                {"legacy_date": dt, "official_dates": [date.isoformat(d) for d in source_by_key[(t, u)]],
                 "title": t, "link": u}
                for (t, u), dt in old_dates.items()
                if (t, u) in source_by_key and (t, u, dt) not in reported
            ],
        }
    assert publication_dates(legacy[2026][1])[(CORRECTION_TITLE, PDF)] == "2027年1月10日"
    for url in (PRECEDING_PDF, PDF):
        found = [a for a in corrected[2026] if a.url == url]
        assert len(found) == 1 and found[0].published == date(2026, 11, 27)

    output.mkdir(parents=True, exist_ok=True)
    candidate = output / "candidate.xml"
    candidate.write_bytes(baseline)
    get = reader({year: response(content) for year, content in documents.items()})
    chosen = jfc.generate(candidate, now=datetime(2026, 12, 7, tzinfo=UTC), get=get)
    first = candidate.read_bytes()
    jfc.generate(candidate, now=datetime(2026, 12, 7, tzinfo=UTC), get=get)
    assert first == candidate.read_bytes()
    current_only = jfc.select_articles(corrected[2026])
    parsed_with_previous = jfc.select_articles(corrected[2026], corrected[2025])
    without_migration = {a.canonical_guid for a in current_only}
    old_guids = {a["guid"] for a in rss_items(legacy[2026][0])}
    result = {
        "base_commit": BASE,
        "annual": annual,
        "historical_rss": audit_history(corrected[2026] + corrected[2025]),
        "published_matches_legacy_on_current_html": legacy[2026][0] == baseline,
        "date_parser_with_guid_preservation": compare_items(
            legacy[2026][0], current_only, corrected[2026]
        ),
        "guid_changes_without_verified_correction": len(old_guids - without_migration),
        "previous_year_changes_in_top_30": parsed_with_previous != current_only,
        "published_to_candidate": compare_items(baseline, chosen, corrected[2026] + corrected[2025]),
        "candidate_sha256": hashlib.sha256(first).hexdigest(),
        "repeat_byte_identical": True,
    }
    for name, data in [("production-baseline.xml", baseline), ("legacy-same-input.xml", legacy[2026][0])]:
        (output / name).write_bytes(data)
    (output / "report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshots", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if bool(args.snapshots) != bool(args.output):
        parser.error("--snapshots and --output must be supplied together")
    fixed_tests = unittest.defaultTestLoader.loadTestsFromTestCase(FixedInputs)
    if not unittest.TextTestRunner(verbosity=2).run(fixed_tests).wasSuccessful():
        sys.exit(1)
    if args.snapshots:
        audit_live(args.snapshots, args.output)


if __name__ == "__main__":
    main()
