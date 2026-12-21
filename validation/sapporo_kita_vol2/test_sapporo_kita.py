import unittest, tempfile, copy, hashlib
from unittest.mock import patch
from pathlib import Path
from datetime import datetime,date,timedelta
from xml.etree import ElementTree as ET
import sapporo_kita as m
NOW=datetime.fromisoformat('2026-12-21T19:00:00+09:00')
OLD=b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/"><item><title>old</title><link>https://www.city.sapporo.jp/kitaku/a.html</link><dc:date>2026-11-10T09:00:00+09:00</dc:date></item></rdf:RDF>'
def u(i): return m.BASE+f'/kita/{i}.html'
def listing(k,ids,md='12月21日'):
    s=m.SOURCES[k]
    rows=''.join(f'<li><a href="{u(i)}">title{i}（{md}）</a></li>' for i in ids)
    return f'<html><meta charset="utf-8"><h1>{s.heading}</h1><div id="{"tmp_contents" if k=="long" else "tmp_what_news"}"><ul>{rows}</ul></div></html>'.encode()
def art(i,day='2026年12月21日',body='content'):
    return f'<html><meta charset="utf-8"><h1>title{i}</h1><p id="tmp_update">更新日：{day}</p><div id="tmp_contents">{body}<a href="/documents/123/a.pdf">PDF</a></div></html>'.encode()
def fixture(n=60):
    src={m.BASE+m.SOURCES[k].path:listing(k,range(n) if k=='long' else range(3)) for k in m.SOURCES}
    src.update({u(i):art(i) for i in range(n)});src[m.OLD_RSS]=OLD
    return src
def gen(f,p=None,now=NOW,aliases=None):
    return m.generate(f.__getitem__,now,p,aliases)
class Tests(unittest.TestCase):
    def setUp(self):
        self.h=patch.object(m,'OLD_BASELINE_SHA',hashlib.sha256(OLD).hexdigest());self.h.start();self.addCleanup(self.h.stop)
        self.f=fixture();self.s,self.r,self.a=gen(self.f)
    def test_first(self):
        self.assertEqual(self.a['counts'],{'long':60,'notice':3,'machi':3})
        self.assertEqual(self.a['feed_count'],60);self.assertEqual(len(set(self.a['added'])),60)
        self.assertEqual(self.r,m.render(self.s))
    def test_repeat(self):
        s,r,a=gen(self.f,self.s, NOW+timedelta(hours=1));self.assertEqual(self.r,r);self.assertEqual(self.s,s);self.assertFalse(a['added'])
    def test_year(self):
        self.f[u(0)]=art(0,'2025年12月21日')
        s,r,a=gen(self.f);self.assertEqual(len(s['events']),59)
        self.assertIn((u(0),'past'),a['excluded'])
    def test_future(self):
        self.f[u(0)]=art(0,'2027年12月21日')
        with self.assertRaises(ValueError):gen(self.f)
    def test_missing_year(self):
        self.f[u(0)]=art(0,'12月21日')
        with self.assertRaises(ValueError):gen(self.f)
    def test_date_mismatch(self):
        self.f[u(0)]=art(0,'2026年12月20日')
        with self.assertRaisesRegex(ValueError,'month-day mismatch'):gen(self.f)
    def test_day_update(self):
        for k in m.SOURCES: self.f[m.BASE+m.SOURCES[k].path]=listing(k,range(60) if k=='long' else range(3),'12月22日')
        self.f.update({u(i):art(i,'2026年12月22日') for i in range(60)})
        s,r,a=gen(self.f,self.s,NOW+timedelta(days=1));self.assertEqual(len(a['added']),60)
        self.assertEqual(len(s['events']),120)
    def test_same_day_change_and_revert(self):
        self.f[u(0)]=art(0,body='edited')
        s,r,a=gen(self.f,self.s);self.assertEqual(len(a['added']),1)
        self.f[u(0)]=art(0)
        s2,r2,a2=gen(self.f,s);self.assertFalse(a2['added']);self.assertEqual(r,r2)
    def test_same_day_attachment_change(self):
        self.f[u(0)]=art(0).replace(b'a.pdf',b'b.pdf')
        s,r,a=gen(self.f,self.s);self.assertEqual(len(a['added']),1)
    def test_short_unique(self):
        self.f[m.BASE+m.SOURCES['machi'].path]=listing('machi',[0,1,100]);self.f[u(100)]=art(100)
        s,r,a=gen(self.f,self.s);self.assertEqual(a['short_only']['machi'],[u(100)]);self.assertEqual(len(a['added']),1)
    def test_normal_count(self):
        for n in (59,61,45):
            f=fixture(n);s,r,a=gen(f,self.s);self.assertEqual(a['counts']['long'],n)
    def test_bad_count(self):
        for n in (0,10,29,121):
            with self.assertRaises(ValueError):gen(fixture(n),self.s)
    def test_turnover(self):
        self.f[m.BASE+m.SOURCES['long'].path]=listing('long',range(100,160))
        with self.assertRaisesRegex(ValueError,'turnover'):gen(self.f,self.s)
    def test_failure_and_recovery(self):
        self.f[u(0)]=b'<html>error</html>'
        with self.assertRaises(ValueError):gen(self.f,self.s)
        self.f[u(0)]=art(0);s,r,a=gen(self.f,self.s);self.assertEqual(r,self.r)
    def test_old_rss_change(self):
        self.f[m.OLD_RSS]+=b' '
        with self.assertRaisesRegex(ValueError,'official feed changed'):gen(self.f,self.s)
    def test_alias_and_old_filter(self):
        with patch.object(m,'CUT',date(2026,10,1)):
            self.f[u(0)]=art(0,'2026年11月10日')
            for k in m.SOURCES:
                v=self.f[m.BASE+m.SOURCES[k].path]
                self.f[m.BASE+m.SOURCES[k].path]=v.replace('title0（12月21日）'.encode(),'title0（11月10日）'.encode())
            s,r,a=gen(self.f,aliases={m.BASE+'/kitaku/a.html':u(0)})
            self.assertIn((u(0),'old RDF known'),a['excluded'])
    def test_state_damage(self):
        for s in ({},dict(self.s,old_sha256='wrong'),dict(self.s,events=self.s['events']*2)):
            with self.assertRaises(ValueError):gen(self.f,s)
    def test_retention_and_cap(self):
        s=self.s
        for i in range(1,5):
            for j in range(60):self.f[u(j)]=art(j,body=f'edit{i}')
            s,r,a=gen(self.f,s,NOW+timedelta(minutes=i))
        self.assertEqual(len(s['events']),300)
        self.assertEqual(len(ET.fromstring(r).findall('./channel/item')),200)
        self.f=fixture()
        s2,r2,a2=gen(self.f,s,NOW+timedelta(minutes=10));self.assertFalse(a2['added'])
        for k in m.SOURCES:self.f[m.BASE+m.SOURCES[k].path]=listing(k,range(60) if k=='long' else range(3),'3月23日')
        self.f.update({u(i):art(i,'2027年3月23日') for i in range(60)})
        s3,r3,a3=gen(self.f,s2,datetime.fromisoformat('2027-03-23T09:00:00+09:00'));self.assertEqual(len(s3['events']),60)
    def test_output_no_overwrite(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'new';m.write_new(p,self.s,self.r,self.a)
            before=(p/'kita-candidate.xml').read_bytes()
            with self.assertRaises(ValueError):m.write_new(p,self.s,b'bad',self.a)
            self.assertEqual((p/'kita-candidate.xml').read_bytes(),before)
    def test_external(self):
        self.f[m.BASE+m.SOURCES['long'].path]=self.f[m.BASE+m.SOURCES['long'].path].replace(m.BASE.encode(),b'https://evil.example')
        with self.assertRaises(ValueError):gen(self.f)
    def test_rollback(self):
        self.f[u(0)]=art(0,'2025年12月21日')
        with self.assertRaisesRegex(ValueError,'rollback'):gen(self.f,self.s)
if __name__=='__main__':unittest.main()
