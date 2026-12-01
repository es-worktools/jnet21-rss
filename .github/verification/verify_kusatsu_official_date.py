import argparse
import hashlib
import importlib.util
from collections import Counter
from datetime import date, timedelta
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urljoin
from xml.etree import ElementTree

from lxml import html


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def article(title, href, date_text):
    date_html = f'<div class="info-list__date">{escape(date_text)}</div>'
    return (
        '<div class="info-list__item">'
        f'<div class="info-list__title"><a href="{href}">{escape(title)}</a></div>'
        f'{date_html}</div>'
    )


def listing(*rows):
    return "<html><body>" + "".join(rows) + "</body></html>"


def rss_rows(data):
    result = {}
    for item in ElementTree.fromstring(data).findall("./channel/item"):
        guid = item.find("guid")
        url = item.findtext("link")
        assert guid.text == url and guid.attrib == {"isPermaLink": "true"}
        assert guid.text not in result, guid.text
        result[guid.text] = (item.findtext("title"), item.findtext("pubDate"))
    return result


def generate(module, target, source, preserve, fetch_error=None):
    target.write_bytes(preserve)
    with patch.object(module, "OUTPUT_FILE", str(target)), patch.object(
        module, "fetch", return_value=source, side_effect=fetch_error
    ):
        try:
            module.main()
        except Exception as error:
            assert target.read_bytes() == preserve
            assert not target.with_suffix(".xml.tmp").exists()
            return error
    return target.read_bytes()


def verify_fixtures(old, candidate, target, preserve):
    def parse(raw):
        return candidate.official_date(raw).date()

    accepted = {
        "2026/10/22": date(2026, 10, 22),
        " 2026-10-22 ": date(2026, 10, 22),
        "2026.10.22": date(2026, 10, 22),
        "（ 2026年11月29日 ）": date(2026, 11, 29),
        "令和8年 11月 29日": date(2026, 11, 29),
        "（令和元年5月1日）": date(2019, 5, 1),
        "平成31年4月30日": date(2019, 4, 30),
        "平成元年1月8日": date(1989, 1, 8),
    }
    for raw, expected in accepted.items():
        assert old.official_date(raw).date() == parse(raw) == expected, raw

    newly_accepted = (
        "（ 2026/10/22 ）",
        " \t( 2026/10/22 )\n",
        "　（　2026-10-22　）　",
        "(2026.10.22)",
    )
    for raw in newly_accepted:
        assert parse(raw) == date(2026, 10, 22), raw

    # The historical observation included the title and date. The URL below is a fixture.
    title = "令和9年度採用会計年度任用職員募集のご案内"
    reproduction = listing(article(title, "/test/recruitment", newly_accepted[0]))
    result = generate(old, target, reproduction, preserve)
    assert type(result) is RuntimeError and str(result) == "Official article date not found"
    result = generate(candidate, target, reproduction, preserve)
    assert list(rss_rows(result)) == [urljoin(candidate.SOURCE_URL, "/test/recruitment")]
    print(f"Reproduction: old raises the production error; candidate accepts {newly_accepted[0]!r}")

    good = article("Valid preceding row", "/test/good", "2026/10/22")
    invalid_dates = (
        "", "　 ", "(2026/10/22）", "(2026/10/22", "2026/10/22)",
        "((2026/10/22))", "掲載日 (2026/10/22)", "(2026/10/22)追記",
        "（2026/02/29）", "(2026/13/22)", "（ 2026/10/32 ）", "令和8年2月30日",
    )
    for raw in invalid_dates:
        broken = listing(good, article("Invalid date", "/test/bad", raw))
        error = generate(candidate, target, broken, preserve)
        assert type(error) is RuntimeError
        assert "title='Invalid date'" in str(error)
        assert f"url={urljoin(candidate.SOURCE_URL, '/test/bad')!r}" in str(error)
        assert f"date={raw!r}" in str(error)
    print(f"Preserved existing RSS for {len(invalid_dates)} invalid dates; sample log: {error}")

    missing = '<div class="info-list__item"><div class="info-list__title"><a href="/test/missing">Missing date</a></div></div>'
    repeated = good.replace(
        "</div></div>", '</div><div class="info-list__date">2026/10/22</div></div>'
    )
    for source, reason in (
        (listing(missing), "Official news structure changed"),
        (listing(repeated), "Official news structure changed"),
        (listing(good, '<div class="info-list__item"></div>'), "Official news structure changed"),
        (listing(), "Official dated news list not found"),
        (listing(good, article("Offsite URL", "https://example.com/", "2026/10/22")), "Unexpected article URL"),
    ):
        error = generate(candidate, target, source, preserve)
        assert type(error) is RuntimeError and reason in str(error), error
    for error in (TimeoutError("simulated timeout"), HTTPError(candidate.SOURCE_URL, 503, "Service Unavailable", None, None)):
        assert generate(candidate, target, None, preserve, error) is error

    tomorrow = candidate.datetime.now(candidate.JST).date() + timedelta(days=1)
    future_numeric = f"（ {tomorrow:%Y/%m/%d} ）"
    future_japanese = f"{tomorrow.year}年{tomorrow.month}月{tomorrow.day}日"
    for module, raw in ((old, future_japanese), (candidate, future_japanese), (candidate, future_numeric)):
        future_row = article("Future", "/test/future", raw)
        error = generate(module, target, listing(future_row), preserve)
        assert type(error) is RuntimeError and "No dated articles found" in str(error)
        result = generate(module, target, listing(good, future_row), preserve)
        assert list(rss_rows(result)) == [urljoin(candidate.SOURCE_URL, "/test/good")]
    print(f"Passed {len(accepted)} legacy forms, {len(newly_accepted)} wrapped forms, structure, URL, HTTP/timeout and future-date checks")


def verify_live(old, candidate, source, target, baseline, output_path):
    old_rss = generate(old, target, source, baseline)
    candidate_rss = generate(candidate, target, source, baseline)
    assert isinstance(old_rss, bytes), old_rss
    assert isinstance(candidate_rss, bytes), candidate_rss
    assert old_rss == candidate_rss
    assert candidate_rss == generate(candidate, target, source, baseline)
    print(f"Same official HTML: old == candidate == rerun, SHA-256 {hashlib.sha256(candidate_rss).hexdigest()}")

    official_rows = html.fromstring(source).xpath('//div[@class="info-list__item"]')
    formats = Counter()
    official = {}
    today = candidate.datetime.now(candidate.JST).date()
    for row in official_rows:
        anchor = candidate.one(row, './div[@class="info-list__title"]/a[@href]')
        raw = candidate.one(row, './div[@class="info-list__date"]').text_content()
        formats[raw.translate(str.maketrans("0123456789", "##########"))] += 1
        url = urljoin(candidate.SOURCE_URL, anchor.get("href").strip())
        official.setdefault(url, []).append((candidate.normalize(anchor.text_content()), candidate.official_date(raw).date()))
    print(f"Official list: {len(official_rows)} rows, {len(official)} unique URLs, date patterns: {dict(formats)}")

    before = rss_rows(baseline)
    after = rss_rows(candidate_rss)
    common = before.keys() & after.keys()
    assert len(after) == min(
        candidate.MAX_ITEMS, sum(any(dt <= today for _, dt in entries) for entries in official.values())
    )
    print(f"RSS comparison: {len(before)} -> {len(after)}; retained GUIDs {len(common)}; added {len(after.keys() - before.keys())}; removed {len(before.keys() - after.keys())}")
    for url, (title, published) in after.items():
        if url not in before:
            print(f"Added: {published} | {title} | {url}")
        elif before[url] != after[url]:
            print(f"Same GUID, metadata changed: {title} | {url} | {before[url]} -> {after[url]}")
    for url, (title, published) in before.items():
        if url not in after:
            print(f"Removed from prior RSS: {published} | {title} | {url}")
    for url, entries in official.items():
        if url not in after:
            reason = "future date" if all(dt > today for _, dt in entries) else "outside 30 most recent"
            for title, dt in entries:
                print(f"Excluded ({reason}): {dt.isoformat()} | {title} | {url}")
    output_path.write_bytes(candidate_rss)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("original", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--html", type=Path)
    args = parser.parse_args()
    old = load_module("old_kusatsu", args.original)
    candidate = load_module("candidate_kusatsu", args.candidate)
    baseline = args.baseline.read_bytes()
    source = args.html.read_text(encoding="utf-8") if args.html else candidate.fetch(candidate.SOURCE_URL)
    with TemporaryDirectory() as folder:
        target = Path(folder) / "test.xml"
        verify_fixtures(old, candidate, target, baseline)
        verify_live(old, candidate, source, target, baseline, args.output)


if __name__ == "__main__":
    main()
