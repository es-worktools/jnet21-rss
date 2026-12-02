import hashlib
import html
import os
import runpy
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

import requests

BASE, CANDIDATE, PREVIOUS = (Path(arg).resolve() for arg in sys.argv[1:4])
PREVIOUS = PREVIOUS.read_bytes()
CANDIDATE_CODE = runpy.run_path(str(CANDIDATE))
RECRUIT = "https://www.eccj.or.jp/recruit/index.html"
SOURCE = "https://www.eccj.or.jp/whatsnewj/"
NOTICE_GUID = "urn:eccj-news:085bf33b9ea706b8f19b2dda155f3476cbb7fdaeeb0c23cea93aa5b23a54216d"
DEC2 = date(2026, 12, 2)
JAN2 = date(2027, 1, 2)


def entries(xml):
    return [
        tuple(item.findtext(field) for field in ("title", "link", "guid"))
        for item in ET.fromstring(xml).findall("./channel/item")
    ]


def guid(day, title, url):
    payload = f"{day}|{title}|{url}".encode("utf-8")
    return "urn:eccj-news:" + hashlib.sha256(payload).hexdigest()


def link(url, title):
    return f'<a href="{html.escape(url, quote=True)}">{html.escape(title)}</a>'


def row(day, anchor, heading, body=""):
    return f'<tr><td><a id="{anchor}"></a>{day}</td><td><h2>{heading}</h2><p>{body}</p></td></tr>'


def month(caption, rows):
    return f'<table class="whnew"><caption>{caption}</caption>{"".join(rows)}</table>'


def source(tables, archive_months):
    links = "".join(link(f"{code}.html", f"{int(code[2:])}月") for code in archive_months)
    return "".join(tables) + f'<table class="year-month"><tr><td>{links}</td></tr></table>'


def existing_rows(anchors, items):
    assert len(anchors) == len(items)
    return [
        row(f"[{anchor[2:4]}/{anchor[4:6]}]", anchor, link(url, title))
        for anchor, (title, url, _) in zip(anchors, items)
    ]


def generate(input_html, today=DEC2, previous=PREVIOUS, error=None, gap_status=None):
    def archive_get(url, **kwargs):
        assert gap_status is not None and url.startswith(SOURCE), url
        assert kwargs["allow_redirects"] is False
        return SimpleNamespace(status_code=gap_status)

    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory) / "eccj-news.xml"
        if previous is not None:
            output.write_bytes(previous)
        with patch("requests.get", side_effect=archive_get):
            try:
                CANDIDATE_CODE["update_rss"](input_html, output, today)
            except (ValueError, ET.ParseError) as exc:
                if error is None:
                    raise
                assert error in str(exc), str(exc)
                assert output.read_bytes() == previous
                return None
        assert error is None, f"Expected rejection: {error}"
        return output.read_bytes()


def generate_main(input_html):
    response = SimpleNamespace(
        text=input_html, apparent_encoding="utf-8", raise_for_status=lambda: None
    )
    with tempfile.TemporaryDirectory() as directory:
        original = Path.cwd()
        try:
            os.chdir(directory)
            with patch("requests.get", return_value=response):
                runpy.run_path(str(BASE), run_name="__main__")
            return Path("eccj-news.xml").read_bytes()
        finally:
            os.chdir(original)


old = entries(PREVIOUS)
assert len(old) == len(set(old)) == 15
notice = old[0]
assert notice[1:] == (SOURCE + "index.html#261126", NOTICE_GUID)
oct_rows = existing_rows(
    ["261029a", "261029", "261023", "261022m", "261022", "261020", "261015"], old[1:8]
)
oct_rows.insert(2, oct_rows[1])
sep_rows = existing_rows(
    ["260928", "260925", "260918", "260917", "260916", "260914", "260901"], old[8:]
)
nov_row = row("[11/26]", "261126", notice[0], link(RECRUIT, "人材公募のページ"))
nov = month("令和８年(2026年)11月新着情報", [nov_row])
october = month("令和８年(2026年)10月新着情報", oct_rows)
september = month("令和８年(2026年)9月新着情報", sep_rows)
archive = ["2609", "2610", "2611"]
fixture = source([nov, october, september], archive)
assert generate_main(fixture) == generate(fixture) == PREVIOUS
assert generate(fixture, previous=generate(fixture)) == PREVIOUS
print("PASS: current fixture 15/15, titles, URLs, GUIDs and XML bytes unchanged on repeat")

dec_title, dec_url = "12月の講座", SOURCE + "example-dec"
jan_title, jan_url = "1月の講座", SOURCE + "example-jan"
detail_title = "エネルギー使用合理化専門員登録の公募を開始しました"
detail = row("[12/10]", "261210", link(RECRUIT, detail_title))
detail_item = (detail_title, RECRUIT, guid("2026/12/10", detail_title, RECRUIT))
dec_row = row("[12/31]", "261231", link(dec_url, dec_title))
jan_row = row("［１／２］", "270102", link(jan_url, jan_title))
dec = month("令和８年(2026年)12月新着情報", [dec_row, detail, detail])
jan = month("令和９年（２０２７年）１月の新着情報", [jan_row])
jan_item = (jan_title, jan_url, guid("2027/01/02", jan_title, jan_url))
dec_item = (dec_title, dec_url, guid("2026/12/31", dec_title, dec_url))
dec_fixture = source([dec, nov, october], archive + ["2612"])
dec_output = generate(dec_fixture, date(2026, 12, 31))
assert entries(dec_output) == [dec_item, detail_item] + old[:8]
mixed = source([jan, dec, nov], archive + ["2612", "2701"])
year_output = generate(mixed, JAN2, dec_output)
assert entries(year_output) == [jan_item, dec_item, detail_item, notice]
assert generate(mixed, JAN2, year_output) == year_output
for caption in ("令和９年1月新着情報", "2027年1月新着情報"):
    assert generate(mixed.replace("令和９年（２０２７年）１月の新着情報", caption), JAN2, year_output) == year_output

legacy_variant = mixed.replace("令和９年（２０２７年）１月の新着情報", "令和９年(2027年)1月新着情報")
legacy_variant = legacy_variant.replace("［１／２］", "[01/02]").replace("(2026年)12月", "12月")
assert (dec_title, dec_url, guid("2027/12/31", dec_title, dec_url)) in entries(generate_main(legacy_variant))
assert generate(legacy_variant, JAN2, year_output) == year_output
print("PASS: legacy year leak reproduced, 2026/12 and 2027/01 GUIDs correct, normal month rollover")

february = month("2027年2月新着情報", [row("[02/01]", "270201", link(SOURCE + "feb", "2月の新着"))])
gap = source([february, dec, nov], archive + ["2612", "2702"])
february_day = date(2027, 2, 1)
generate(source([february, dec, nov], archive + ["2612", "2701", "2702"]), february_day,
         dec_output, error="月別リンクがある月の表がありません")
generate(gap, february_day, dec_output, error="HTTP 200", gap_status=200)
generate(gap, february_day, dec_output, error="HTTP 503", gap_status=503)
generate(gap, february_day, year_output, error="既存RSSに記事がある月の表がありません", gap_status=404)
gap_output = generate(gap, february_day, dec_output, gap_status=404)
assert set(entries(gap_output)) >= {dec_item, detail_item, notice}
assert generate(gap, february_day, gap_output, gap_status=404) == gap_output
print("PASS A: confirmed gap permitted, archive link/page, server error and previous RSS evidence protected")

resumed = month("2028年2月新着情報", [row("[02/01]", "280201", link(SOURCE + "resume", "正常再開"))])
resumed_source = source([resumed], archive + ["2802"])
resumed_day = date(2028, 2, 1)
resumed_output = generate(resumed_source, resumed_day, PREVIOUS, gap_status=404)
assert entries(resumed_output) == [("正常再開", SOURCE + "resume", guid("2028/02/01", "正常再開", SOURCE + "resume"))]
assert generate(resumed_source, resumed_day, resumed_output, gap_status=404) == resumed_output
generate(fixture, JAN2, year_output, error="既存RSSに記事がある月の表がありません")
print("PASS B: all old GUIDs dated and expired, new item delivered after over a year; stale source rejected")

unrecoverable = PREVIOUS.replace(NOTICE_GUID.encode(), ("urn:eccj-news:" + "f" * 64).encode())
generate(fixture, previous=unrecoverable, error="掲載日をGUIDから確認できません")
generate(fixture, previous=PREVIOUS.replace(NOTICE_GUID.encode(), b"wrong"), error="URLが不正")
generate(fixture, previous=b"<broken>", error="no element found")
assert generate(fixture, previous=PREVIOUS) == PREVIOUS
manual_date = PREVIOUS.replace(
    b"</guid></item>", b"</guid><pubDate>Thu, 26 Nov 2026 00:00:00 GMT</pubDate></item>", 1
)
assert generate(fixture, previous=manual_date) == PREVIOUS
assert entries(generate(fixture.replace(nov_row, nov_row.replace(notice[0], notice[0] + "（訂正）")),
                        previous=manual_date))[0][2] == NOTICE_GUID
print("PASS C: no overwrite on unknown date, invalid GUID or XML; trusted restoration and dated correction verified")

corrected_title = old[2][0] + "（表題訂正）"
corrected_fixture = fixture.replace(old[2][0], corrected_title)
corrected = generate(corrected_fixture)
assert entries(corrected)[2] == (corrected_title, old[2][1], old[2][2])
assert ET.fromstring(corrected).findall("./channel/item")[2].findtext("pubDate")
assert generate(corrected_fixture, previous=corrected) == corrected
assert generate(fixture, previous=corrected) == PREVIOUS

updated = row("[11/27]", "261127", link(old[2][1], "同一URLの続報"))
updated_fixture = fixture.replace(nov_row, updated + nov_row)
updated_out = generate(updated_fixture)
assert entries(updated_out)[0] == ("同一URLの続報", old[2][1], guid("2026/11/27", "同一URLの続報", old[2][1]))
assert entries(updated_out)[1:] == old

same_day = row("[10/29]", "261029b", link(old[2][1], "同日・同一URLの別記事"))
same_day_fixture = fixture.replace(oct_rows[1], oct_rows[1] + same_day, 1)
same_day_out = generate(same_day_fixture)
assert set(entries(same_day_out)) >= {old[2], ("同日・同一URLの別記事", old[2][1],
                                              guid("2026/10/29", "同日・同一URLの別記事", old[2][1]))}
withdrawn = updated_fixture.replace(oct_rows[-1], "")
withdrawn_out = generate(withdrawn)
assert set(entries(withdrawn_out)) == set(entries(updated_out))
assert generate(withdrawn, previous=withdrawn_out) == withdrawn_out
assert old[7] not in entries(year_output)

many = [
    row("[11/30]", f"261130{chr(97 + index % 26)}", link(SOURCE + f"cap-{index}", f"記事 {index:02d}"))
    for index in range(31)
]
cap_seed = generate(source([month("2026年11月新着情報", many[:30]), october, september], archive))
late_post = row("[11/29]", "261129", link(SOURCE + "late", "遡及日付の新着"))
cap_held_fixture = source([month("2026年11月新着情報", many[:29] + [late_post]), october, september], archive)
cap_held = generate(cap_held_fixture, previous=cap_seed)
assert len(entries(cap_held)) == 30 and entries(cap_held)[-1][0] == "遡及日付の新着"
assert generate(cap_held_fixture, previous=cap_held) == cap_held
only_live = source([month("2026年11月新着情報", many), october, september], archive)
assert len(entries(generate(only_live, previous=cap_seed))) == 30
assert not any(title == "記事 30" for title, _, _ in entries(generate(only_live, previous=cap_seed)))
print("PASS D: title correction/reversion stable, same URL on new date delivered, withdrawal retained until expiration or capacity")
print("PASS D: current late-dated article outranks preserved-only items; more than 30 current entries obey cap")

heading_link = row("[11/26]", "261126", link(RECRUIT, notice[0]))
body_update = fixture.replace("人材公募のページ</a>", "人材公募のページ</a>（応募要領を追記）")
generic = row("[11/26]", "261126b", "一般の人材公募", link(RECRUIT, "人材公募のページ"))
other_no_link = row("[11/25]", "261125", "別のエネルギー使用合理化専門員登録の公募")
assert generate(fixture.replace(nov_row, heading_link)) == PREVIOUS
assert generate(fixture.replace(nov_row, other_no_link + generic + nov_row)) == PREVIOUS
assert generate(body_update) == PREVIOUS
assert entries(year_output).count(detail_item) == entries(year_output).count(notice) == 1
assert detail_item[1] != notice[1] and detail_item[2] != notice[2]
print("PASS E: 11/26 GUID, body/heading link, same destination and separate detail row, duplicates and year rollover")

for damaged, reason in [
    ("", "月別一覧の構成が異常"),
    (fixture.replace(october, ""), "月別リンクがある月の表がありません"),
    (fixture.replace("2026年)10月新着情報", "2027年)10月新着情報"), "西暦と和暦が一致しません"),
    (fixture.replace("[10/15]", "[11/15]"), "月見出しと記事日付が不一致"),
    (fixture.replace("[10/15]", "[10/35]"), "day is out of range"),
    (fixture.replace("261015", "251015"), "日付アンカーが異常"),
    (fixture.replace("<h2>", "<h5>").replace("</h2>", "</h5>"), "見出しがありません"),
    (fixture.replace('class="year-month"', 'class="other"'), "月別一覧の構成が異常"),
    (fixture.replace('href="2610.html">10月', 'href="2610.html">9月'), "月別リンクの月が一致しません"),
    (source([month("2026年11月新着情報", [generic])], ["2611"]), "RSSの取得件数が0件"),
]:
    generate(damaged, error=reason, gap_status=404)
shrunk_fixture = source([nov, month("2026年10月新着情報", oct_rows[:1]),
                          month("2026年9月新着情報", sep_rows[:1])], archive)
shrunk = generate(shrunk_fixture)
assert set(entries(shrunk)) == set(old)
assert generate(shrunk_fixture, previous=shrunk) == shrunk
assert generate(fixture, previous=shrunk) == PREVIOUS
print("PASS: malformed, empty and sharply reduced inputs preserve previous XML or all in-window items")

if "--live" in sys.argv[4:]:
    live = requests.get(SOURCE, headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
    live.raise_for_status()
    live.encoding = live.apparent_encoding
    today = datetime.now(ZoneInfo("Asia/Tokyo")).date()
    baseline = generate_main(live.text)
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory) / "eccj-news.xml"
        output.write_bytes(PREVIOUS)
        CANDIDATE_CODE["update_rss"](live.text, output, today)
        integrated = output.read_bytes()
        CANDIDATE_CODE["update_rss"](live.text, output, today)
        assert output.read_bytes() == integrated
    current, candidate, published = set(entries(baseline)), set(entries(integrated)), set(old)
    _, sections, _, _ = CANDIDATE_CODE["parse_source"](live.text, today)
    print("LIVE official months:", [day.strftime("%Y/%m") for day in sections])
    print(f"LIVE same HTTP body: main {len(current)} / candidate {len(candidate)}")
    print(f"LIVE published title/URL/GUID triples retained: {len(published & candidate)}/{len(published)}")
    print("LIVE added vs main:", sorted(candidate - current))
    print("LIVE missing vs main:", sorted(current - candidate))
    print("LIVE added vs published:", sorted(candidate - published))
    print("LIVE absent vs published:", sorted(published - candidate))
    assert baseline == integrated == PREVIOUS, "Official listing changed or generation differs; review the printed differences"

    pages = requests.get("https://es-worktools.github.io/jnet21-rss/eccj-news.xml", timeout=60)
    pages.raise_for_status()
    assert pages.content == PREVIOUS
    print("PASS LIVE: same input, main, integrated candidate, published Pages, and repeat are byte-identical")
