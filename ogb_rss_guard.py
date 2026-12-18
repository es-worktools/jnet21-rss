"""Conservative OGB RSS protection; no assumption of complete HTML yet."""
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

def validate_response(response, source_url):
    expected = urlsplit(source_url)
    actual = urlsplit(response.url)
    if (actual.scheme, actual.netloc, actual.path.rstrip("/")) != (
        expected.scheme, expected.netloc, expected.path.rstrip("/")
    ):
        raise RuntimeError("OGB unexpected final URL; existing RSS preserved")
    kind = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if kind not in {"text/html", "application/xhtml+xml"}:
        raise RuntimeError("OGB unexpected content type; existing RSS preserved")

def write_guarded_rss(rss, output_file):
    """Fail closed on unresolved decreases; never assert that a zero is anomalous."""
    path = Path(output_file)
    new_items = rss.findall("./channel/item")
    if not new_items:
        raise RuntimeError("OGB zero matches (normal empty or extraction failure unverified); existing RSS preserved")
    if path.exists():
        old_root = ET.parse(path).getroot()
        if old_root.tag != "rss" or old_root.find("channel") is None:
            raise RuntimeError("OGB existing RSS structure unverified; existing file preserved")
        previous = old_root.findall("./channel/item")
        if len(new_items) < len(previous):
            raise RuntimeError(
                f"OGB decrease {len(previous)} -> {len(new_items)} "
                "(normal rotation or incomplete extraction unverified); existing RSS preserved"
            )
    # The existing title|URL GUID calculation and item order are unchanged.
    # Use a temporary sibling so a write failure cannot truncate the old feed.
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temp = Path(file.name)
            ET.ElementTree(rss).write(file, encoding="utf-8", xml_declaration=True)
        os.replace(temp, path)
    finally:
        if temp is not None and temp.exists():
            temp.unlink()

def official_event_row(anchor, source_url):
    """Provisional table-row detector: validate against live HTML before approval.

    The official search extract shows category/date/title columns. Do not
    infer category from title, nearby unrelated rows, or navigation labels.
    """
    import re
    from urllib.parse import urljoin
    row = anchor.find_parent("tr")
    if row is None:
        return False
    cells = row.find_all(["td", "th"], recursive=False)
    if len(cells) != 3:
        return False
    category, date, title = cells
    if category.get_text(" ", strip=True) != "イベント":
        return False
    if not re.fullmatch(r"\d{4}年\s*\d{1,2}月\s*\d{1,2}日", date.get_text(" ", strip=True)):
        return False
    links = title.find_all("a", href=True)
    if len(links) != 1 or links[0] is not anchor:
        return False
    url = urlsplit(urljoin(source_url, anchor.get("href", "")))
    return url.scheme == "https" and url.netloc == "www.ogb.go.jp" and url.path.startswith("/keisan/")
