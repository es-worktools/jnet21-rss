import argparse
import contextlib
import datetime as dt
import hashlib
from html import escape
import importlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urljoin
from xml.etree import ElementTree as ET

import requests
from bs4 import BeautifulSoup


ROOT = Path(__file__).resolve().parents[1]
BASE = "0354a19cf52e73b027b6604810bf03585dbb22ea"
UTC = dt.timezone.utc
BEFORE = dt.datetime(2026, 12, 31, 14, 59, 59, tzinfo=UTC)
AFTER = dt.datetime(2026, 12, 31, 15, tzinfo=UTC)
TEST_DATE = dt.datetime(2026, 12, 7, 0, tzinfo=UTC)
DATE_RE = re.compile(r"20\d{2}年\d{1,2}月\d{1,2}日")
sys.path.insert(0, str(ROOT))


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def xml_items(data):
    return [
        tuple(item.findtext(tag) for tag in ("title", "link", "guid"))
        for item in ET.fromstring(data).findall("./channel/item")
    ]


def response(url, data, status=200):
    result = requests.Response()
    result.url = url
    result.status_code = status
    result._content = data
    return result


def responder(module, pages):
    calls = []

    def get(url, *, headers, timeout):
        calls.append(url)
        year = int(url.removeprefix(module.BASE_URL).rstrip("/"))
        entry = pages[year]
        if isinstance(entry, Exception):
            raise entry
        status, content = entry
        return response(url, content, status)

    return get, calls


def annual(module, year, rows="", advertised_years=(), stray=""):
    navigation = "".join(f'<a href="{module.BASE_URL}{y}/">{y}年</a>' for y in advertised_years)
    release_class = " is-newsrelease" if module.OUTPUT_FILE.stem.endswith("newsrelease") else ""
    return f"""
        <main id="main">
          <h1 class="heading_title">{module.LIST_TITLE}</h1>
          <h2 class="heading_title">{year}年</h2>
          <div class="pulldown_list">{navigation}</div>
          {stray}<section><div class="news-compo{release_class}"><div>{rows}</div></div></section>
        </main>
    """.encode("utf-8")


def row(date, title, href, secondary=""):
    return f"""
      <article class="news_article"><a href="{escape(href)}">
        <div class="news_detail"><div class="news_property"><span class="news_date">{date}</span></div>
        <h3 class="news_title">{escape(title)}</h3></div>
      </a>{secondary}</article>
    """


def legacy_guid(prefix, date_text, title, url):
    return prefix + hashlib.sha256(f"{date_text}|{title}|{url}".encode("utf-8")).hexdigest()


def inventory(module, html, year):
    """Read article rows and anchor text independently of the candidate."""
    soup = BeautifulSoup(html, "html.parser", from_encoding="utf-8")
    expected = []
    heading_dates = []
    dates = []
    for article in soup.select("main#main article.news_article"):
        dates_in_row = article.select(".news_date")
        headings = article.select(".news_title")
        assert len(dates_in_row) == len(headings) == 1
        date_text = dates_in_row[0].get_text(strip=True)
        assert re.fullmatch(rf"{year}年\d{{2}}月\d{{2}}日", date_text)
        dates.append(date_text)
        heading_dates.extend(DATE_RE.findall(headings[0].get_text(" ", strip=True)))
        for link in article.select("a[href]"):
            title = " ".join(link.get_text(" ", strip=True).split())
            assert title.startswith(date_text)
            title = title.removeprefix(date_text).strip()
            url = urljoin(f"{module.BASE_URL}{year}/", link["href"])
            expected.append((date_text, title, url, legacy_guid(module.GUID_PREFIX, date_text, title, url)))
    return sorted(expected, reverse=True, key=lambda item: item[0]), {
        "article_rows": len(dates),
        "same_day_groups": sum(dates.count(day) > 1 for day in set(dates)),
        "multiple_link_rows": len([a for a in soup.select("main#main article.news_article") if len(a.select("a[href]")) > 1]),
        "heading_dates_in_legacy_pattern": len(heading_dates),
        "non_pdf": sum(".pdf" not in item[2].lower() for item in expected),
        "outside_article_dated_links": sum(
            bool(DATE_RE.search(a.get_text(" ", strip=True))) and not a.find_parent("article", class_="news_article")
            for a in soup.select("a[href]")
        ),
    }


def run_legacy(source, html, module, year, work, *, full=False):
    target = work / f"legacy-{year}{'-all' if full else ''}.xml"
    annual_url = f"{module.BASE_URL}{year}/"

    def get(url, *, headers, timeout):
        assert url == annual_url
        return response(url, html)

    payload = source.replace("CURRENT_YEAR = datetime.now().year", f"CURRENT_YEAR = {year}")
    payload = payload.replace(f'OUTPUT_FILE = "{module.OUTPUT_FILE}"', f"OUTPUT_FILE = {str(target)!r}")
    if full:
        payload = payload.replace("items[:30]", "items")
    with patch("requests.get", get), contextlib.redirect_stdout(io.StringIO()):
        exec(compile(payload, "baseline-main", "exec"), {})
    return target.read_bytes()


def compare_rows(old, new):
    old_by_guid = {item[2]: (i, item) for i, item in enumerate(old, 1)}
    new_by_guid = {item[2]: (i, item) for i, item in enumerate(new, 1)}
    common = old_by_guid.keys() & new_by_guid.keys()
    removed = [i for i in old if i[2] not in new_by_guid]
    added = [i for i in new if i[2] not in old_by_guid]
    replaced = [(before, after) for before in removed for after in added if before[1] == after[1]]
    return {
        "before": len(old), "after": len(new), "guid_preserved": len(common),
        "item_changes_on_preserved_guid": sum(old_by_guid[g][1] != new_by_guid[g][1] for g in common),
        "added": added, "removed": removed, "same_url_guid_changes": replaced,
        "reordered": [
            (guid, old_by_guid[guid][0], new_by_guid[guid][0])
            for guid in sorted(common, key=lambda guid: old_by_guid[guid][0])
            if old_by_guid[guid][0] != new_by_guid[guid][0]
        ],
    }


def compare_history(module, current):
    name = str(module.OUTPUT_FILE)
    revisions = git("log", "--format=%H", BASE, "--", name).decode().splitlines()
    versions = set()
    history = {}
    for revision in revisions:
        data = git("show", f"{revision}:{name}")
        versions.add(data)
        items = xml_items(data)
        if not items:
            continue
        year = int(ET.fromstring(data).findtext("./channel/link").rstrip("/").rsplit("/", 1)[-1])
        for item in items:
            history.setdefault(item, set()).add(year)
    by_guid = {entry[3]: entry for entry in current}
    by_url = {}
    for entry in current:
        by_url.setdefault(entry[2], []).append(entry)

    maintained = 0
    missing = []
    edited = []
    unresolved = []
    alternate_date_formats = []
    for (title, url, guid), years in sorted(history.items()):
        matched_dates = []
        for year in years:
            day = dt.date(year, 1, 1)
            while day.year == year and not matched_dates:
                for month in {str(day.month), f"{day.month:02d}"}:
                    for dom in {str(day.day), f"{day.day:02d}"}:
                        raw_date = f"{year}年{month}月{dom}日"
                        if legacy_guid(module.GUID_PREFIX, raw_date, title, url) == guid:
                            matched_dates.append(day)
                            if raw_date != f"{year}年{day.month:02d}月{day.day:02d}日":
                                alternate_date_formats.append((raw_date, title, url, guid))
                day += dt.timedelta(days=1)
        record = {"title": title, "url": url, "guid": guid, "dates": [day.isoformat() for day in matched_dates]}
        if not matched_dates:
            unresolved.append(record)
        elif guid in by_guid and by_guid[guid][1:3] == (title, url):
            maintained += 1
        else:
            same_date = [
                entry for entry in by_url.get(url, [])
                if any(entry[0] == f"{day.year}年{day.month:02d}月{day.day:02d}日" for day in matched_dates)
            ]
            if same_date:
                edited.append({**record, "current": same_date})
            else:
                missing.append(record)
    return {
        "commits": len(revisions), "rss_versions": len(versions), "distinct_items": len(history),
        "guid_preserved": maintained, "source_title_edits": edited, "absent_from_same_date": missing,
        "unresolved_date": unresolved, "non_padded_dates": alternate_date_formats,
    }


class RolloverTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.output = Path(work.name) / "test.xml"
        self.output.write_bytes(self.baseline)
        self.normal = {year: (200, html) for year, html in self.snapshots.items()}
        self.official_404 = (
            f"<title>{self.module.NOT_FOUND_TITLE}</title><main id='main'>"
            "<h1 class='heading_title'>お探しのページが 見つかりませんでした -Page Not Found-</h1></main>"
        ).encode("utf-8")

    def generate(self, pages, now=AFTER):
        get, calls = responder(self.module, pages)
        with contextlib.redirect_stdout(io.StringIO()):
            self.module.generate(self.output, now=now, get=get)
        return calls, self.output.read_bytes()

    def assert_preserved_on_error(self, pages, error=(ValueError, requests.RequestException)):
        original = self.output.read_bytes()
        with self.assertRaises(error):
            self.generate(pages)
        self.assertEqual(self.output.read_bytes(), original)

    def with_rows(self, current, previous=None):
        pages = {**self.normal, 2027: (200, annual(self.module, 2027, current))}
        if previous is not None:
            pages[2026] = (200, annual(self.module, 2026, previous))
        return pages

    def record_transition(self, name, before, after, *, added=0, removed=0, retained=0):
        diff = compare_rows(xml_items(before), xml_items(after))
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        markers = [
            node.text.removeprefix(self.module.RETENTION_COMMENT).split()
            for node in ET.fromstring(after, parser=parser).findall("./channel/*")
            if node.tag is ET.Comment and node.text.startswith(self.module.RETENTION_COMMENT)
        ]
        retained_guids = [guid for marker in markers for guid in marker]
        self.assertEqual(len(markers), int(bool(retained)))
        self.assertEqual((len(diff["added"]), len(diff["removed"]), len(retained_guids)), (added, removed, retained))
        self.assertTrue(set(retained_guids) <= {entry[2] for entry in xml_items(before)} & {
            entry[2] for entry in xml_items(after)
        })
        self.assertEqual(diff["item_changes_on_preserved_guid"], 0)
        self.transition_diffs[name] = {**diff, "retained_guids": retained_guids}

    def test_jst_boundary_and_official_404(self):
        calls, data = self.generate(self.normal, BEFORE)
        self.assertEqual(calls, [self.module.BASE_URL + y for y in ("2025/", "2026/")])
        self.assertEqual(data, self.expected)
        calls, data = self.generate({**self.normal, 2027: (404, self.official_404)})
        self.assertEqual(calls, [self.module.BASE_URL + y for y in ("2026/", "2027/")])
        self.assertEqual(data, self.expected)

    def test_valid_empty_year(self):
        marker = '<p class="js-news-sort__noitem">選択したカテゴリに該当するニュースはありません。</p>'
        for content in ("", marker):
            with self.subTest(content=content):
                _, empty = self.generate({**self.normal, 2027: (200, annual(self.module, 2027, content))})
                self.assertEqual(empty, self.expected)

    def test_few_articles_normal_eviction_and_order(self):
        existing = xml_items(self.expected)
        fixture = row("2027年01月01日", "新着A", "new-a.pdf") + row("2027年01月01日", "新着B", "new-b.pdf")
        _, updated = self.generate({**self.normal, 2027: (200, annual(self.module, 2027, fixture))})
        items = xml_items(updated)
        self.assertEqual(len(items), 30)
        self.assertEqual([i[0] for i in items[:2]], ["新着A", "新着B"])
        self.assertEqual(items[2:], existing[:28])
        self.record_transition("normal_two_new", self.expected, updated, added=2, removed=2)
        _, repeated = self.generate({**self.normal, 2027: (200, annual(self.module, 2027, fixture))})
        self.assertEqual(repeated, updated)

    def test_official_404_or_zero_after_publication(self):
        fixture = row("2027年01月01日", "既公開", "published.pdf")
        self.generate({**self.normal, 2027: (200, annual(self.module, 2027, fixture))})
        for value in [(404, self.official_404), (200, annual(self.module, 2027))]:
            with self.subTest(value=value[0]):
                self.assert_preserved_on_error({**self.normal, 2027: value})

    def test_advertised_current_page_cannot_be_unpublished(self):
        previous = annual(
            self.module, 2026, row("2026年12月31日", "前年", "end.pdf"), advertised_years=(2027,),
        )
        for value in [(404, self.official_404), (200, annual(self.module, 2027))]:
            with self.subTest(value=value[0]):
                self.assert_preserved_on_error({2026: (200, previous), 2027: value})

    def test_invalid_or_unavailable_current_page(self):
        broken = row("2027年01月01日", "Broken", "article.pdf").replace('class="news_date"', 'class="wrong"')
        for case in [
            (404, b"<html><title>Gateway 404</title></html>"),
            (503, b"Service Unavailable"),
            requests.Timeout("timeout"),
            (200, b"<html><title>Maintenance</title></html>"),
            (200, annual(self.module, 2026)),
            (200, annual(self.module, 2027, "Maintenance")),
            (200, annual(self.module, 2027, broken)),
            (200, annual(self.module, 2027, row("2027年02月30日", "Bad Date", "article.pdf"))),
        ]:
            with self.subTest(case=case):
                self.assert_preserved_on_error({**self.normal, 2027: case})

    def test_unavailable_previous_page(self):
        current = (200, annual(self.module, 2027, row("2027年01月01日", "新着", "new.pdf")))
        for case in [
            (404, self.official_404), (503, b"error"), requests.Timeout("timeout"),
            (200, b"<html>unexpected</html>"), (200, annual(self.module, 2026)),
        ]:
            with self.subTest(case=case):
                self.assert_preserved_on_error({2026: case, 2027: current})

    def test_redirect_to_another_page(self):
        previous_get, _ = responder(self.module, self.normal)

        def get(url, *, headers, timeout):
            if url.endswith("2027/"):
                return response(self.module.BASE_URL + "2026/", self.snapshots[2026])
            return previous_get(url, headers=headers, timeout=timeout)

        with self.assertRaises(ValueError):
            self.module.generate(self.output, now=AFTER, get=get)
        self.assertEqual(self.output.read_bytes(), self.baseline)

    def test_heading_date_navigation_and_multiple_links(self):
        href = "/assets/example.pdf"
        fixture = row(
            "2027年01月01日", "2028年1月2日の開催・PDF（PDF：25.5KB）", href,
            '<a href="/assets/appendix.pdf">関連資料</a>',
        )
        stray = '<nav><a href="/wrong.pdf">2029年12月31日 別一覧</a></nav>'
        _, data = self.generate({**self.normal, 2027: (200, annual(self.module, 2027, fixture, stray=stray))})
        first, second, *_ = xml_items(data)
        self.assertEqual(first, (
            "2028年1月2日の開催・PDF（PDF：25.5KB）", urljoin(self.module.BASE_URL, href),
            legacy_guid(self.module.GUID_PREFIX, "2027年01月01日", first[0], first[1]),
        ))
        self.assertEqual(second[:2], ("関連資料", urljoin(self.module.BASE_URL, "/assets/appendix.pdf")))
        self.assertNotIn(b"/wrong.pdf", data)

    def test_mixed_year_duplicate_and_same_url_new_date(self):
        parsed = self.module.parse_annual_page(
            BeautifulSoup(self.snapshots[2026], "html.parser", from_encoding="utf-8"),
            2026, f"{self.module.BASE_URL}2026/",
        )
        article = parsed[0]
        date_text = f"{article.published.year}年{article.published.month}月{article.published.day}日"
        fixture = row(date_text, article.title, article.url) + row("2027年1月1日", article.title, article.url)
        _, data = self.generate({**self.normal, 2027: (200, annual(self.module, 2027, fixture))})
        items = xml_items(data)
        self.assertEqual(sum(item[2] == article.guid for item in items), 1)
        self.assertEqual(items[0][1], article.url)
        self.assertNotEqual(items[0][2], article.guid)
        self.assertEqual(items[0][2], legacy_guid(self.module.GUID_PREFIX, "2027年01月01日", article.title, article.url))

    def test_guid_is_stable_after_reentry(self):
        original = xml_items(self.expected)
        new_a = row("2027年01月02日", "公式記事A", "new-a.pdf")
        new_b = row("2027年01月01日", "公式記事B", "new-b.pdf")
        _, updated = self.generate(self.with_rows(new_a + new_b))
        self.assertEqual(xml_items(updated)[2:], original[:28])
        self.assertNotIn(original[28], xml_items(updated))
        # Remove A for two observations so the previously evicted (still
        # listed) article reenters only after the removal is accepted.
        deleted = self.with_rows(new_b)
        self.generate(deleted)
        _, reentered = self.generate(deleted)
        self.assertEqual(xml_items(reentered), [xml_items(updated)[1]] + original[:29])
        self.record_transition("normal_eviction_reentry", updated, reentered, added=1, removed=1)
        self.assertEqual(xml_items(reentered)[29][2], original[28][2])

    def test_shrunken_combined_input_keeps_eligible_existing_articles(self):
        previous = annual(self.module, 2026, row("2026年12月31日", "前年", "end.pdf"))
        current = annual(self.module, 2027, row("2027年01月01日", "新着", "new.pdf"))
        _, data = self.generate({2026: (200, previous), 2027: (200, current)})
        self.assertEqual(xml_items(data)[2:], xml_items(self.expected)[:28])
        self.record_transition("combined_below_30", self.expected, data, added=2, removed=2, retained=28)

    def test_current_year_30_to_one_and_recovery(self):
        rows = [row("2027年01月01日", f"新着{i}", f"new-{i}.pdf") for i in range(30)]
        full = self.with_rows("".join(rows))
        _, before = self.generate(full)
        _, partial = self.generate(self.with_rows(rows[10]))
        self.assertEqual(xml_items(partial), xml_items(before))
        self.record_transition("current_30_to_1", before, partial, retained=29)
        _, restored = self.generate(full)
        self.assertEqual(restored, before)
        self.record_transition("recovery_next_fetch", partial, restored)

    def test_few_current_articles_partially_missing(self):
        missing = row("2027年01月01日", "欠落するお知らせ", "missing.pdf")
        live = row("2027年01月01日", "同日のお知らせ", "live.pdf")
        _, before = self.generate(self.with_rows(missing + live))
        _, partial = self.generate(self.with_rows(live))
        self.assertEqual(xml_items(partial), xml_items(before))
        self.record_transition("current_2_to_1", before, partial, retained=1)

    def test_previous_year_partially_missing_with_new_article(self):
        soup = BeautifulSoup(self.snapshots[2026], "html.parser", from_encoding="utf-8")
        rows = soup.select("main#main article.news_article")
        removed_href = rows[5].extract().select_one("a")["href"]
        removed_url = urljoin(self.module.BASE_URL + "2026/", removed_href)
        live = row("2027年01月01日", "先行掲載", "live.pdf")
        fresh = row("2027年01月02日", "今回の新着", "fresh.pdf")
        _, before = self.generate(self.with_rows(live))
        pages = self.with_rows(live)
        pages[2026] = (200, str(soup).encode("utf-8"))
        _, partial = self.generate(pages)
        self.assertEqual(xml_items(partial), xml_items(before))
        self.record_transition("previous_year_missing", before, partial, retained=1)
        _, restored = self.generate(self.with_rows(live))
        self.assertEqual(restored, before)

        pages = self.with_rows(fresh + live)
        pages[2026] = (200, str(soup).encode("utf-8"))
        _, partial = self.generate(pages)
        self.assertEqual(xml_items(partial)[1:], xml_items(before)[:29])
        diff_name = "previous_year_missing_with_new"
        self.record_transition(diff_name, before, partial, added=1, removed=1, retained=1)
        retained_guids = self.transition_diffs[diff_name]["retained_guids"]
        self.assertEqual([item[1] for item in xml_items(partial) if item[2] in retained_guids], [removed_url])
        _, restored = self.generate(self.with_rows(fresh + live))
        self.assertEqual(xml_items(restored), xml_items(partial))
        self.record_transition("previous_year_recovery", partial, restored)

    def test_current_year_partially_missing_with_new_article(self):
        omitted = row("2027年01月01日", "掲載済み", "missing.pdf")
        live = row("2027年01月01日", "同日の掲載済み", "live.pdf")
        fresh = row("2027年01月02日", "今回の新着", "fresh.pdf")
        _, before = self.generate(self.with_rows(omitted + live))
        _, partial = self.generate(self.with_rows(fresh + live))
        self.assertEqual(xml_items(partial)[1:], xml_items(before)[:29])
        self.record_transition("current_missing_with_new", before, partial, added=1, removed=1, retained=1)

    def test_persistent_removal_expires_without_stopping_generation(self):
        previous = row("2026年12月31日", "前年の唯一の記事", "old.pdf")
        live = row("2027年01月01日", "残る記事", "live.pdf")
        deleted = row("2027年01月02日", "削除される記事", "removed.pdf")
        self.output.unlink()
        _, before = self.generate(self.with_rows(deleted + live, previous))
        _, grace = self.generate(self.with_rows(live, previous))
        self.assertEqual(xml_items(grace), xml_items(before))
        self.record_transition("official_removal_first_observation", before, grace, retained=1)
        self.assert_preserved_on_error({2026: (200, annual(self.module, 2026, previous)), 2027: (503, b"error")})
        _, after = self.generate(self.with_rows(live, previous))
        self.assertEqual(xml_items(after), xml_items(before)[1:])
        self.record_transition("official_removal_second_observation", grace, after, removed=1)
        _, repeated = self.generate(self.with_rows(live, previous))
        self.assertEqual(repeated, after)

    def test_same_url_different_date_and_content_is_new(self):
        href = "/assets/reused.pdf"
        old = row("2027年01月01日", "当初の募集", href)
        live = row("2027年01月01日", "別の記事", "live.pdf")
        fresh = row("2027年01月02日", "次回の募集", href)
        _, before = self.generate(self.with_rows(old + live))
        _, after = self.generate(self.with_rows(fresh + old + live))
        items = xml_items(after)
        self.assertEqual(items[1:], xml_items(before)[:29])
        self.assertEqual(items[0][1], items[1][1])
        self.assertNotEqual(items[0][2], items[1][2])
        self.record_transition("same_url_new_post", before, after, added=1, removed=1)
        _, partial = self.generate(self.with_rows(fresh + live))
        self.assertEqual(xml_items(partial), items)
        self.record_transition("same_url_old_post_missing", after, partial, retained=1)

    def test_title_and_pdf_size_corrections_replace_same_day_item(self):
        for label, old, updated in (
            ("title", "訂正前のタイトル", "訂正後のタイトル"),
            ("pdf_size", "資料（PDF：130.6KB）", "資料（PDF：132.3KB）"),
        ):
            with self.subTest(label=label):
                self.output.write_bytes(self.baseline)
                href = "/assets/document.pdf"
                _, before = self.generate(self.with_rows(row("2027年01月01日", old, href)))
                _, after = self.generate(self.with_rows(row("2027年01月01日", updated, href)))
                self.assertEqual(xml_items(after)[1:], xml_items(before)[1:])
                title, url, guid = xml_items(after)[0]
                self.assertEqual(title, updated)
                self.assertEqual(guid, legacy_guid(self.module.GUID_PREFIX, "2027年01月01日", title, url))
                self.record_transition(f"{label}_correction", before, after, added=1, removed=1)

    def test_unverifiable_missing_guid_preserves_existing_bytes(self):
        old = row("2027年01月01日", "既刊", "existing.pdf")
        _, before = self.generate(self.with_rows(old))
        guid = xml_items(before)[0][2]
        self.output.write_bytes(before.replace(guid.encode(), (self.module.GUID_PREFIX + "0" * 64).encode()))
        self.assert_preserved_on_error(self.with_rows(row("2027年01月02日", "新着", "new.pdf")), ValueError)


def validate(module, snapshots, output):
    output.mkdir(parents=True, exist_ok=True)
    feed = module.OUTPUT_FILE.stem.removeprefix("shokochukin-")
    source = git("show", f"{BASE}:scrape_shokochukin_{feed}.py").decode()
    report = {"baseline": BASE, "feed": feed, "annual": {}}
    snapshots_by_year = {}
    current_entries = []
    for year in (2025, 2026):
        snapshot = snapshots / f"{feed}-{year}.html"
        html = snapshot.read_bytes()
        snapshots_by_year[year] = html
        expected, facts = inventory(module, html, year)
        source_url = f"{module.BASE_URL}{year}/"
        articles = module.parse_annual_page(BeautifulSoup(html, "html.parser", from_encoding="utf-8"), year, source_url)
        candidate = xml_items(module.render_rss(sorted(articles, key=lambda a: a.published, reverse=True), source_url))
        legacy = xml_items(run_legacy(source, html, module, year, output, full=True))
        expected_rows = [entry[1:] for entry in expected]
        assert expected_rows == candidate == legacy, f"{feed} {year}: official, baseline and candidate differ"
        current_entries.extend(expected)
        (output / snapshot.name).write_bytes(html)
        report["annual"][year] = {
            **facts, "sha256": hashlib.sha256(html).hexdigest(), "expected": len(expected),
            "legacy": len(legacy), "candidate": len(candidate), "extraction_diff": compare_rows(legacy, candidate),
        }

    name = str(module.OUTPUT_FILE)
    baseline = git("show", f"{BASE}:{name}")
    public = (snapshots / name).read_bytes()
    legacy = run_legacy(source, snapshots_by_year[2026], module, 2026, output)
    candidate = output / "candidate.xml"
    candidate.write_bytes(baseline)
    get, _ = responder(module, {year: (200, html) for year, html in snapshots_by_year.items()})
    module.generate(candidate, now=TEST_DATE, get=get)
    expected = candidate.read_bytes()
    module.generate(candidate, now=TEST_DATE, get=get)
    assert candidate.read_bytes() == expected
    assert xml_items(expected) == xml_items(legacy), f"{feed}: previous-year read changed today's 30"
    report["rss"] = {
        "baseline_vs_public_bytes": baseline == public,
        "baseline_vs_legacy_bytes": baseline == legacy,
        "legacy_vs_candidate_bytes": legacy == expected,
        "candidate_repeat_bytes": True,
        "same_input": compare_rows(xml_items(legacy), xml_items(expected)),
        "baseline_to_candidate": compare_rows(xml_items(baseline), xml_items(expected)),
    }

    original = xml_items(expected)
    rollover_xml = output / "rollover-2-new.xml"
    rollover_xml.write_bytes(expected)
    rollover_page = annual(
        module, 2027, row("2027年01月01日", "模擬新着A", "example-a.pdf")
        + row("2027年01月01日", "模擬新着B", "example-b.pdf"),
    )
    rollover_get, _ = responder(module, {2026: (200, snapshots_by_year[2026]), 2027: (200, rollover_page)})
    module.generate(rollover_xml, now=AFTER, get=rollover_get)
    report["rss"]["rollover_two_new"] = compare_rows(original, xml_items(rollover_xml.read_bytes()))
    (output / "baseline.xml").write_bytes(baseline)
    (output / "public.xml").write_bytes(public)

    RolloverTests.module = module
    RolloverTests.baseline = baseline
    RolloverTests.expected = expected
    RolloverTests.snapshots = snapshots_by_year
    RolloverTests.transition_diffs = {}
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(RolloverTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)
    report["fixed_cases"] = result.testsRun
    report["transition_diffs"] = RolloverTests.transition_diffs

    history = compare_history(module, current_entries)
    assert not history["non_padded_dates"] and not history["unresolved_date"], f"{feed}: history date needs review"
    report["history"] = history
    (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    for year, annual_result in report["annual"].items():
        print(f"{feed} {year}: official/legacy/candidate={annual_result['expected']} each; SHA-256={annual_result['sha256']}")
    for comparison in ("same_input", "baseline_to_candidate", "rollover_two_new"):
        diff = report["rss"][comparison]
        print(
            f"{feed} {comparison}: {diff['before']}->{diff['after']}, kept={diff['guid_preserved']}, "
            f"new={len(diff['added'])}, removed={len(diff['removed'])}, "
            f"same-URL GUID changes={len(diff['same_url_guid_changes'])}, reordered={len(diff['reordered'])}"
        )
    print(f"{feed} RSS bytes: { {key: value for key, value in report['rss'].items() if isinstance(value, bool)} }")
    for name, diff in report["transition_diffs"].items():
        print(
            f"{feed} {name}: {diff['before']}->{diff['after']}, kept={diff['guid_preserved']}, "
            f"new={len(diff['added'])}, removed={len(diff['removed'])}, retained={len(diff['retained_guids'])}, "
            f"same-URL GUID changes={len(diff['same_url_guid_changes'])}, reordered={len(diff['reordered'])}"
        )
    print(
        f"{feed} history: {history['rss_versions']} versions, {history['distinct_items']} distinct items, "
        f"{history['guid_preserved']} kept, {len(history['source_title_edits'])} source edits, "
        f"{len(history['absent_from_same_date'])} absent, {len(history['unresolved_date'])} unresolved dates"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--feed", required=True, choices=("news", "newsrelease"))
    parser.add_argument("--snapshots", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    validate(importlib.import_module(f"scrape_shokochukin_{args.feed}"), args.snapshots, args.output)
