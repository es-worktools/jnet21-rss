import argparse
import hashlib
import importlib.util
import json
import os
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.error import URLError
from xml.etree import ElementTree as ET


WATER = "https://www.water.itami.hyogo.jp/shokai/itamishisuidotsuusui/index.html"
RSS = "municipality-1306-itami.xml"
APPROVAL_BLOB = "097307175d3c11ed9da3edad3112f4ea9ba583b8"
ORIGINAL_BLOB = "5abe50e61c967b06b107676df5df4127ddd8bc01"
BASELINE_BLOB = "3ac1ab31b6bfd1b7f86d645b778c080013265fcd"


def git_blob(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def module(name, path, blob):
    assert git_blob(path.read_bytes()) == blob, path
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


@contextmanager
def working_directory(path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


def rss_items(data):
    return {row.findtext("guid"): row for row in ET.fromstring(data).findall("./channel/item")}


def expect_error(kind, text, call):
    try:
        call()
    except kind as exc:
        assert text in str(exc), str(exc)
        print(f"PASS {kind.__name__}: {exc}")
    else:
        raise AssertionError(f"Expected {kind.__name__}: {text}")


def verify(args):
    original = module("original", args.original, ORIGINAL_BLOB)
    candidate = module("candidate", args.candidate, APPROVAL_BLOB)
    baseline = args.baseline.read_bytes()
    assert git_blob(baseline) == BASELINE_BLOB, "Unexpected baseline blob"
    if args.json:
        text = args.json.read_text(encoding="utf-8-sig")
    else:
        news = original.fetch(original.SOURCE_URL)
        assert news.strip(), "Empty official news page"
        text = original.fetch(original.DATA_URL)
    captured = datetime.now(candidate.JST)
    print(f"JSON at {captured.isoformat()}, SHA-256 {hashlib.sha256(text.encode()).hexdigest()}")
    source_rows = json.loads(text)
    print(f"Official JSON rows: {len(source_rows)}")
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "official.json").write_text(text, encoding="utf-8")

    class SnapshotTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return captured.astimezone(tz) if tz else captured.replace(tzinfo=None)

    def generate(generator, data):
        def fetch(url):
            assert url in (generator.SOURCE_URL, generator.DATA_URL), url
            return data if url == generator.DATA_URL else "news page"

        with patch.object(generator, "fetch", side_effect=fetch), patch.object(generator, "datetime", SnapshotTime):
            generator.main()

    with TemporaryDirectory() as work, working_directory(work):
        file = Path(RSS)
        file.write_bytes(baseline)
        expect_error(RuntimeError, f"Unexpected article URL: {WATER}", lambda: generate(original, text))
        assert file.read_bytes() == baseline and not Path(RSS + ".tmp").exists()

        generate(candidate, text)
        first = file.read_bytes()
        generate(candidate, text)
        assert file.read_bytes() == first
        print("PASS rerun byte-for-byte identical")

        first_eligible = next(row for row in source_rows if not row["is_category_index"] and not row["is_keitai_page"])
        duplicate = dict(first_eligible, page_name="duplicate title")
        generate(candidate, json.dumps([first_eligible, duplicate] + source_rows))
        assert file.read_bytes() == first
        print("PASS duplicate URLs do not create another item or change the output")

        offsite = dict(first_eligible, url="https://example.invalid/article")
        bad_schema = dict(first_eligible)
        del bad_schema["publish_datetime"]
        invalid_cases = [
            (RuntimeError, "Unexpected article URL", json.dumps(source_rows + [offsite])),
            (RuntimeError, "Official news JSON missing", "[]"),
            (RuntimeError, "Official news JSON missing", "{}"),
            (RuntimeError, "No articles found", json.dumps([dict(first_eligible, is_category_index=True)])),
            (json.JSONDecodeError, "Expecting value", "<html>invalid JSON</html>"),
            (KeyError, "publish_datetime", json.dumps([first_eligible, bad_schema])),
        ]
        file.write_bytes(baseline)
        for kind, message, data in invalid_cases:
            expect_error(kind, message, lambda: generate(candidate, data))
            assert file.read_bytes() == baseline and not Path(RSS + ".tmp").exists()

        with patch.object(candidate.OPENER, "open", side_effect=URLError("retrieval failed")), patch.object(candidate.time, "sleep"):
            expect_error(URLError, "retrieval failed", candidate.main)
        assert file.read_bytes() == baseline and not Path(RSS + ".tmp").exists()

        for url in (candidate.SOURCE_URL, candidate.DATA_URL):
            redirected = Mock()
            redirected.__enter__ = Mock(return_value=Mock(url=WATER))
            redirected.__exit__ = Mock(return_value=False)
            with patch.object(candidate.OPENER, "open", return_value=redirected), patch.object(candidate.time, "sleep") as pause:
                expect_error(RuntimeError, "Unexpected redirect domain", lambda: candidate.fetch(url))
                assert pause.call_count == 3
        print("PASS source and JSON redirects to water domain are still rejected")
        assert file.read_bytes() == baseline and not Path(RSS + ".tmp").exists()
        print("PASS original RSS bytes preserved on all failure paths")

    old = rss_items(baseline)
    new = rss_items(first)
    with patch.object(candidate, "datetime", SnapshotTime):
        all_parsed = {}
        candidate.parse_source(text, all_parsed)
    ranks = {guid: rank for rank, guid in enumerate(all_parsed, 1)}
    assert len(old) == len(new) == candidate.MAX_ITEMS
    assert len(ET.fromstring(first).findall("./channel/item")) == len(new)
    assert WATER in new and new[WATER].findtext("link") == WATER
    assert all(item.findtext("link") == guid for guid, item in new.items())
    assert list(new) == list(all_parsed)[:candidate.MAX_ITEMS]
    print(f"Existing {len(old)} / candidate {len(new)} / parsed {len(all_parsed)} / retained GUIDs {len(old.keys() & new.keys())}")
    print(f"Water bureau article retained at rank {ranks[WATER]}")
    for old_rank, (guid, row) in enumerate(old.items(), 1):
        if guid not in new:
            rank = ranks.get(guid)
            reason = "over RSS limit" if rank and rank > candidate.MAX_ITEMS else "absent from parsed source"
            print(f"REMOVED old #{old_rank}, source #{rank}, {reason} | {row.findtext('title')} | {guid}")
        else:
            changed = [name for name in ("title", "pubDate", "description") if row.findtext(name) != new[guid].findtext(name)]
            if changed:
                for name in changed:
                    print(f"UPDATED {name} | {row.findtext(name)} -> {new[guid].findtext(name)} | {guid}")

    source_by_url = {}
    for row in source_rows:
        source_by_url.setdefault(row["url"], row)
    for guid, row in new.items():
        if guid not in old:
            published = source_by_url[guid]["publish_datetime"]
            print(f"ADDED #{ranks[guid]} | {published} | {row.findtext('title')} | {guid}")
    previous_success = datetime.fromisoformat("2026-11-27T18:09:09.563089+09:00")
    for guid in all_parsed:
        published = source_by_url[guid]["publish_datetime"]
        if guid not in new and guid not in old and datetime.fromisoformat(published) > previous_success:
            print(f"MISSED SINCE LAST SUCCESS #{ranks[guid]} | {published} | {source_by_url[guid]['page_name']} | {guid}")
    (args.output / "baseline.xml").write_bytes(baseline)
    (args.output / RSS).write_bytes(first)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--original", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--json", type=Path)
    verify(parser.parse_args())
