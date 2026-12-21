import unittest,tempfile
from pathlib import Path
from datetime import datetime,date
from xml.etree import ElementTree as ET
import sapporo_candidate as m
NOW=datetime.fromisoformat('2026-12-21T19:00:00+09:00')
def old():
 return b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/"><item><link>https://www.city.sapporo.jp/atsubetsu/a.html</link><dc:date>2026-11-17T00:00:00+09:00</dc:date></item></rdf:RDF>'
def body(s,day='12月18日',link='a'):
 rows=''.join(f'<li><a href="/atsubetsu/{link}{i if i else ""}.html">記事{i}（{day}）</a></li>' for i in range(s.count))
 return f'<html><head><meta charset="utf-8"></head><h1>{s.heading}</h1><div id="tmp_what_news"><ul>{rows}</ul></div></html>'.encode()
def snap(day='12月18日'):
 return {**{s.key:body(s,day) for s in m.SOURCES['atsu']},'old-atsu':old()}
class Tests(unittest.TestCase):
 def test_date_rollover(self):
  self.assertEqual(m.day_of(12,31,date(2027,1,1)),date(2026,12,31))
  self.assertEqual(m.day_of(1,1,date(2027,1,1)),date(2027,1,1))
  with self.assertRaises(ValueError):m.day_of(12,25,date(2026,12,21))
 def test_dedup_and_update(self):
  raw=m.generate('atsu',snap(),NOW)
  ids=m.validate(ET.fromstring(raw),'atsu')
  self.assertEqual(len(ids),3)
  self.assertTrue(any('旧RSS同一URLの更新' in i.findtext('description') for i in ids.values()))
  self.assertEqual(raw,m.generate('atsu',snap(),NOW,raw))
  newer=m.generate('atsu',snap('12月21日'),NOW,raw)
  ids2=m.validate(ET.fromstring(newer),'atsu')
  self.assertEqual(len(ids2),6)
  self.assertTrue(all(ET.tostring(i)==ET.tostring(ids2[g]) for g,i in ids.items()))
  self.assertEqual(newer,m.generate('atsu',snap('12月18日'),NOW,newer))
 def test_failed_acquisition_preserves(self):
  with tempfile.TemporaryDirectory() as d:
   p=Path(d)/'atsu-candidate.xml';m.write_candidate('atsu',snap(),NOW,p);oldbytes=p.read_bytes()
   for bad in [b'',b'<html>error</html>',body(m.SOURCES['atsu'][0]).replace(b'<li>',b'<x>',1),body(m.SOURCES['atsu'][0]).replace(b'/atsubetsu/',b'https://evil.example/')]:
    s=snap();s['atsu-news']=bad
    with self.assertRaises((ValueError,ET.ParseError,m.html.etree.ParserError)):m.write_candidate('atsu',s,NOW,p)
    self.assertEqual(p.read_bytes(),oldbytes)
   s=snap();s.pop('atsu-community')
   with self.assertRaises(ValueError):m.write_candidate('atsu',s,NOW,p)
   self.assertEqual(p.read_bytes(),oldbytes)
 def test_bad_history_preserves(self):
  with tempfile.TemporaryDirectory() as d:
   p=Path(d)/'atsu-candidate.xml';p.write_bytes(b'<rss/>')
   with self.assertRaises(ValueError):m.write_candidate('atsu',snap(),NOW,p)
   self.assertEqual(p.read_bytes(),b'<rss/>')
 def test_city_blocked(self):
  with self.assertRaisesRegex(ValueError,"city-new blocked"):m.generate("city-new",{},NOW)
 def test_wrong_scope(self):
  with tempfile.TemporaryDirectory() as d:
   with self.assertRaises(ValueError):m.write_candidate('atsu',snap(),NOW,Path(d)/'production.xml')
if __name__=='__main__':unittest.main()
