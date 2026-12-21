import copy, hashlib, unittest, tempfile, sys
from unittest.mock import patch
from datetime import timedelta
from pathlib import Path
from xml.etree import ElementTree as ET
import sapporo_kita as m
from test_sapporo_kita import NOW, OLD, u, listing, art, fixture, gen

class Vol3(unittest.TestCase):
    def setUp(self):
        h=patch.object(m,'OLD_BASELINE_SHA',hashlib.sha256(OLD).hexdigest())
        h.start(); self.addCleanup(h.stop)
        self.f=fixture(); self.s,self.r,_=gen(self.f)
    def test_detail_title(self):
        self.f[u(0)]=art(0).replace(b'<h1>title0',b'<h1>new title')
        s,r,a=gen(self.f,self.s,NOW+timedelta(hours=1))
        self.assertEqual(len(a['added']),1)
        self.assertEqual(s['events'][0]['title'],'title0') # listing title remains display authority
    def test_list_title_only(self):
        for k,v in m.SOURCES.items():
            key=m.BASE+v.path
            self.f[key]=self.f[key].replace(b'title0',b'new title')
        s,r,a=gen(self.f,self.s,NOW+timedelta(hours=1))
        self.assertEqual(a['articles'][u(0)]['list_title'],'new title')
        self.assertFalse(a['added']);self.assertEqual(r,self.r)
    def test_pdf_bytes_not_fetched(self):
        calls=[]
        def fetch(url):
            calls.append(url);return self.f[url]
        s,r,a=m.generate(fetch,NOW+timedelta(hours=1),self.s)
        self.assertFalse(any(x.endswith('.pdf') for x in calls))
        self.assertEqual(r,self.r)
    def test_old_date_body_change_inside_window(self):
        self.f[u(0)]=art(0,body='new')
        s,r,a=gen(self.f,self.s,NOW+timedelta(days=5))
        self.assertEqual(len(a['added']),1)
    def test_before_cut_body_change_not_emitted(self):
        self.f[u(0)]=art(0,'2026年11月23日','edited')
        for k,v in m.SOURCES.items():
            key=m.BASE+v.path
            self.f[key]=self.f[key].replace('title0（12月21日）'.encode(),'title0（11月23日）'.encode())
        s,r,a=gen(self.f)
        self.assertIn((u(0),'past'),a['excluded'])
    def test_short_empty_and_partial(self):
        k=m.BASE+m.SOURCES['notice'].path
        for ids in ([],[0]):
            self.f[k]=listing('notice',ids)
            with self.assertRaises(ValueError):gen(self.f,self.s)
        self.f[k]=listing('notice',[0,1]);s,r,a=gen(self.f,self.s)
        self.assertEqual(a['counts']['notice'],2)
    def test_count_boundary(self):
        self.assertEqual(gen(fixture(30),self.s)[2]['counts']['long'],30)
        with self.assertRaises(ValueError):gen(fixture(29),self.s)
    def test_expiry_boundary_and_all_expired(self):
        s,r,a=gen(self.f,self.s,NOW+timedelta(days=90))
        self.assertEqual(r,self.r)
        with self.assertRaisesRegex(ValueError,'empty candidate'):
            gen(self.f,self.s,NOW+timedelta(days=91))
        self.assertEqual(m.render(self.s),self.r)
    def test_ledger_exact_limit_overflow(self):
        s=self.s
        for i in range(1,34):
            for j in range(60):self.f[u(j)]=art(j,body=f'edit{i}')
            if i==33:
                # Only 20 changed -> 2000; other 40 retain their prior body
                for j in range(20,60):self.f[u(j)]=art(j,body='edit32')
            s,r,a=gen(self.f,s,NOW+timedelta(minutes=i))
        self.assertEqual(len(s['events']),2000)
        self.assertEqual(len(ET.fromstring(r).findall('./channel/item')),200)
        self.f[u(20)]=art(20,body='overflow')
        with self.assertRaisesRegex(ValueError,'ledger limit'):
            gen(self.f,s,NOW+timedelta(minutes=34))
    def test_old_feed_change_recovery(self):
        for changed in (OLD+b' ',OLD.replace(b'2026-11-10',b'2026-12-21'),b'<html>error</html>'):
            self.f[m.OLD_RSS]=changed
            with self.assertRaises(ValueError):gen(self.f,self.s)
        self.f[m.OLD_RSS]=OLD
        self.assertEqual(gen(self.f,self.s,NOW+timedelta(hours=1))[1],self.r)
    def test_latest_missing_corrupt_and_stale(self):
        for kind in ('missing','wrong_hash','wrong_day','extra'):
            s=copy.deepcopy(self.s)
            if kind=='missing':del s['latest'][u(0)]
            elif kind=='wrong_hash':s['latest'][u(0)]['hash']='a'*64
            elif kind=='wrong_day':s['latest'][u(0)]['day']='2026-12-20'
            else:s['latest'][u(100)]=s['latest'][u(0)].copy()
            with self.assertRaisesRegex(ValueError,'latest/event'):m.render(s)
    def test_future_prior_and_order(self):
        s=copy.deepcopy(self.s);s['events'][0]['detected']=(NOW+timedelta(days=1)).isoformat()
        with self.assertRaisesRegex(ValueError,'future prior'):gen(self.f,s)
        s=copy.deepcopy(self.s);s['events'].reverse()
        with self.assertRaisesRegex(ValueError,'event ordering'):m.render(s)
    def test_pair_mismatch_pre_network(self):
        import json
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);(p/'s.json').write_text(json.dumps(self.s));(p/'r.xml').write_bytes(b'bad')
            with patch.object(sys,'argv',['test','--previous',str(p/'s.json'),'--previous-rss',str(p/'r.xml'),'--out',str(p/'out')]),patch.object(m,'Live') as live:
                with self.assertRaisesRegex(ValueError,'prior RSS/state mismatch'):m.main()
                live.assert_not_called();self.assertFalse((p/'out').exists())

if __name__=='__main__':unittest.main()
