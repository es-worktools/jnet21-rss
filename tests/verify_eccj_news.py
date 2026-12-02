import hashlib
import html as escape
import os
import runpy
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET

import requests

MODE, BASE, CANDIDATE, PREVIOUS, *OPTIONS = sys.argv[1:]
BASE, CANDIDATE = Path(BASE).resolve(), Path(CANDIDATE).resolve()
PREVIOUS = Path(PREVIOUS).read_bytes()
RECRUIT = "https://www.eccj.or.jp/recruit/index.html"
NOTICE = "令和８年度「第２回エネルギー使用合理化専門員登録の公募」を12月10日(木)に開始する予定です。"
NOTICE_LINK = "https://www.eccj.or.jp/whatsnewj/index.html#261126"


def entries(xml):
    return [
        tuple(item.findtext(field) for field in ("title", "link", "guid"))
        for item in ET.fromstring(xml).findall("./channel/item")
    ]


def guid(day, title, link):
    raw = f"{day}|{title}|{link}".encode()
    return "urn:eccj-news:" + hashlib.sha256(raw).hexdigest()


def link(url, title):
    return f'<a href="{escape.escape(url, quote=True)}">{escape.escape(title)}</a>'


def row(day, anchor, heading, body=""):
    return f'<tr><td><a id="{anchor}"></a>{day}</td><td><h2>{heading}</h2><p>{body}</p></td></tr>'


def month(caption, rows):
    return f'<table class="whnew"><caption>{caption}</caption>{"".join(rows)}</table>'


def generate(script, source, previous=PREVIOUS, reject=False):
    with tempfile.TemporaryDirectory() as directory:
        original = Path.cwd()
        try:
            os.chdir(directory)
            output = Path("eccj-news.xml")
            if previous is not None:
                output.write_bytes(previous)
            response = SimpleNamespace(
                text=source, apparent_encoding="utf-8", raise_for_status=lambda: None
            )
            with patch("requests.get", return_value=response):
                try:
                    runpy.run_path(str(script))
                except ValueError as exc:
                    if not reject:
                        raise
                    assert output.read_bytes() == previous
                    print(f"PASS preserved previous RSS: {exc}")
                    return
            assert not reject, "Expected the source to be rejected"
            return output.read_bytes()
        finally:
            os.chdir(original)


previous_entries = entries(PREVIOUS)
october_days = ["261029a", "261029", "261023", "261022m", "261022", "261020", "261015"]
september_days = ["260928", "260925", "260918", "260917", "260916", "260914", "260901"]


def existing_rows(dates, old_entries):
    assert len(dates) == len(old_entries)
    return [
        row(f"[{anchor[2:4]}/{anchor[4:6]}]", anchor, link(url, title))
        for anchor, (title, url, _) in zip(dates, old_entries)
    ]


oct_rows = existing_rows(october_days, previous_entries[:7])
oct_rows.insert(2, oct_rows[1])
sep_rows = existing_rows(september_days, previous_entries[7:])
oct_section = month("令和８年(2026年)10月新着情報", oct_rows)
sep_section = month("令和８年(2026年)9月新着情報", sep_rows)
nov_row = row("[11/26]", "261126", NOTICE, link(RECRUIT, "人材公募のページ"))
nov_section = month("令和８年(2026年)11月新着情報", [nov_row])
fixture = nov_section + oct_section + sep_section

baseline = generate(BASE, fixture)
assert baseline == PREVIOUS, "Fixture must exactly reproduce existing RSS"
candidate = generate(CANDIDATE, fixture)
assert generate(CANDIDATE, fixture, candidate) == candidate
print("PASS current fixture reproduces 14 existing items and GUIDs byte for byte")

if MODE == "recruit":
    expected = (NOTICE, NOTICE_LINK, guid("2026/11/26", NOTICE, NOTICE_LINK))
    assert entries(candidate) == [expected] + previous_entries
    other = row("[11/26]", "261126b", "一般の人材公募のお知らせ", link(RECRUIT, "人材公募のページ"))
    unrelated = row("[11/25]", "261125", "別のエネルギー使用合理化専門員登録の公募")
    detail_title = "エネルギー使用合理化専門員登録の公募を開始しました"
    detail = row("[12/10]", "261210", link(RECRUIT, detail_title))
    dec = month("令和８年(2026年)12月新着情報", [detail])
    cases = nov_section.replace(nov_row, nov_row + unrelated + other)
    result = entries(generate(CANDIDATE, dec + cases + oct_section + sep_section))
    assert result[:2] == [
        (detail_title, RECRUIT, guid("2026/12/10", detail_title, RECRUIT)),
        expected,
    ]
    assert len(result) == 2 + len(previous_entries)
    assert generate(CANDIDATE, fixture.replace("人材公募のページ</a>", "人材公募のページ</a>（応募要領を追記）"), candidate) == candidate
    print("PASS only targeted notice added, no cross-row link or generic auxiliary link")
    print("PASS separate detail row and notice have different links and GUIDs")
    print("PASS body-only update keeps the same notice GUID and cannot generate a detail item")
elif MODE == "year":
    assert candidate == baseline
    dec_title, dec_url = "12月の講座", "https://www.eccj.or.jp/example-dec"
    jan_title, jan_url = "1月の講座", "https://www.eccj.or.jp/example-jan"
    dec_row = row("[12/31]", "261231", link(dec_url, dec_title))
    jan_row = row("［１／２］", "270102", link(jan_url, jan_title))
    dec = month("令和８年(2026年)12月新着情報", [dec_row])
    jan = month("令和９年（２０２７年）１月の新着情報", [jan_row])
    earlier = generate(CANDIDATE, dec + nov_section + oct_section)
    mixed = jan + dec + nov_section
    both = generate(CANDIDATE, mixed, earlier)
    year_entries = [
        (jan_title, jan_url, guid("2027/01/02", jan_title, jan_url)),
        (dec_title, dec_url, guid("2026/12/31", dec_title, dec_url)),
    ]
    assert entries(both) == year_entries
    assert generate(CANDIDATE, mixed, both) == both
    for caption in ("令和９年1月新着情報", "2027年1月新着情報"):
        assert generate(CANDIDATE, mixed.replace("令和９年（２０２７年）１月の新着情報", caption), both) == both
    legacy_variant = month("令和９年(2027年)1月新着情報", [jan_row.replace("［１／２］", "[01/02]")])
    legacy_variant += dec.replace("(2026年)", "") + nov_section
    wrong_date = entries(generate(BASE, legacy_variant))
    assert (dec_title, dec_url, guid("2027/12/31", dec_title, dec_url)) in wrong_date
    assert entries(generate(CANDIDATE, legacy_variant, both)) == year_entries
    print("PASS existing year leak reproduced, correct 2026/2027 GUIDs and normal month rollover verified")

    damaged = [
        "",
        fixture.replace(oct_section, ""),
        fixture.replace("令和８年(2026年)10月新着情報", "形式不明"),
        fixture.replace("[10/15]", "10月15日"),
        fixture.replace("261015", "251015"),
        fixture.replace("[10/15]", "[11/15]"),
        fixture.replace("[10/15]", "[10/35]"),
        fixture.replace("令和８年(2026年)10月新着情報", "令和８年(2027年)10月新着情報"),
        fixture.replace("</h2>", "</p>").replace("<h2>", "<p>"),
        nov_section + month("2026年10月新着情報", [row("[10/01]", "261001", "非配信", link(RECRUIT, "こちら"))])
        + month("2026年9月新着情報", [row("[09/01]", "260901", "非配信", link(RECRUIT, "こちら"))]),
    ]
    for invalid in damaged:
        generate(CANDIDATE, invalid, reject=True)
    sharply_reduced = nov_section + month("2026年10月新着情報", oct_rows[:1]) + month("2026年9月新着情報", sep_rows[:1])
    repaired = generate(CANDIDATE, sharply_reduced)
    assert set(entries(repaired)) == set(previous_entries)
    assert generate(CANDIDATE, sharply_reduced, repaired) == repaired
    assert generate(CANDIDATE, fixture, repaired) == baseline
    assert len(entries(earlier)) == 8
    stale = month("2026年9月新着情報", sep_rows) + month("2026年8月新着情報", [row("[08/01]", "260801", link(RECRUIT, "過去1"))])
    stale += month("2026年7月新着情報", [row("[07/01]", "260701", link(RECRUIT, "過去2"))])
    generate(CANDIDATE, stale, both, reject=True)
    print("PASS 14 recent GUIDs retained after sharp shrink; valid 14→8→2 rollover accepted")
else:
    raise ValueError(f"Unknown verification mode: {MODE}")

if "--live" in OPTIONS:
    live = requests.get(
        "https://www.eccj.or.jp/whatsnewj/", headers={"User-Agent": "Mozilla/5.0"}, timeout=60
    )
    live.raise_for_status()
    live.encoding = live.apparent_encoding
    live_base = generate(BASE, live.text)
    live_candidate = generate(CANDIDATE, live.text)
    assert generate(CANDIDATE, live.text, live_candidate) == live_candidate
    original, updated = set(entries(live_base)), set(entries(live_candidate))
    print(f"LIVE same HTTP response: main {len(original)} -> candidate {len(updated)}")
    print(f"LIVE published GUIDs retained: {len(set(previous_entries) & updated)}/{len(previous_entries)}")
    print("LIVE new items:", sorted(updated - original))
    print("LIVE lost items:", sorted(original - updated))
    if MODE == "recruit":
        assert original <= updated
        if "261126" in live.text and NOTICE in live.text:
            assert any(title == NOTICE and url == NOTICE_LINK for title, url, _ in updated)
    else:
        assert original == updated
