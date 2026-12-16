"""Offline regression tests; no network or repository XML writes."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
from html import escape

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import scrape_municipality_1894_ie as m


def row(href, title="Article", date="2026年12月10日"):
    return (f'<li><span class="title"><a href="{escape(href, quote=True)}">'
            f'{escape(title)}</a></span><span class="publish_date">{date}</span></li>')


def page(*rows):
    return ('<html><meta charset="utf-8"><ul class="docs">' + ''.join(rows) +
            '</ul></html>').encode()


class Regression(unittest.TestCase):
    def test_normal_and_council_dedup_date_guid(self):
        raw = page(row('/document/1/', 'old', '2026年12月9日'),
                   row(' https://iegikai.iejima.org/r8-dai12kai-nittei/', '議会'),
                   row('https://iegikai.iejima.org/r8-dai12kai-nittei/', '議会'),
                   row('/document/1/', 'new', '2026年12月11日'),
                   row('/furusato/docs/2/', 'ふるさと', '2026年12月8日'),
                   row('http://www.iejima.org/document/3/', 'existing http'))
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / 'candidate.xml'
            with patch.object(m, 'OUTPUT_FILE', str(out)), patch.object(m, 'fetch', return_value=raw):
                m.main()
            items = ET.parse(out).findall('./channel/item')
            self.assertEqual(len(items), 4)
            self.assertEqual(items[0].findtext('title'), 'new')
            self.assertEqual(items[0].findtext('pubDate'), 'Fri, 11 Dec 2026 00:00:00 +0900')
            self.assertEqual(items[1].findtext('link'), 'https://iegikai.iejima.org/r8-dai12kai-nittei/')
            self.assertEqual(len({i.findtext('guid') for i in items}), 4)
            for i in items:
                self.assertEqual(i.findtext('guid'), i.findtext('link'))
                self.assertEqual(i.find('guid').get('isPermaLink'), 'true')

    def test_rejected_rows_preserve_output(self):
        cases = [
            ('external', row('https://example.com/')),
            ('unapproved sibling', row('https://ferryyoyaku.iejima.org/')),
            ('host suffix', row('https://iegikai.iejima.org.example.com/')),
            ('userinfo', row('https://iegikai.iejima.org@evil.example/')),
            ('port', row('https://iegikai.iejima.org:444/')),
            ('council http', row('http://iegikai.iejima.org/')),
            ('non-http', row('javascript:alert(1)')),
            ('blank title', row('/document/1/', ' ')),
            ('bad date', row('/document/1/', date='2026年13月1日')),
            ('missing anchor', '<li><span class="publish_date">2026年12月10日</span></li>'),
        ]
        for name, bad in cases:
            with self.subTest(name=name):
                self.check_preserved(page(row('/document/valid/'), bad))

    def test_empty_and_fetch_failure_preserve_output(self):
        self.check_preserved(page())
        self.check_preserved(None)

    def check_preserved(self, raw):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / 'existing.xml'
            prior = b"<?xml version='1.0'?><rss><channel><item/></channel></rss>"
            out.write_bytes(prior)
            with patch.object(m, 'OUTPUT_FILE', str(out)), patch.object(m, 'fetch') as fetch:
                if raw is None:
                    fetch.side_effect = OSError('offline')
                else:
                    fetch.return_value = raw
                with self.assertRaises((RuntimeError, ValueError, OSError)):
                    m.main()
            self.assertEqual(out.read_bytes(), prior)
            self.assertFalse(Path(str(out) + '.tmp').exists())

    def test_max_items(self):
        rows = [row(f'/document/{i}/', str(i)) for i in range(35)]
        self.assertEqual(len(m.parse(page(*rows))), 30)


if __name__ == '__main__':
    unittest.main()
