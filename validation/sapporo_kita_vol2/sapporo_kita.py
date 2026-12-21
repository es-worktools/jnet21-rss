"""Kita ward pre-production candidate. No production publishing.
All network and parsing failures abort before a NEW output directory is created.
State and feed are a single git-commit transaction in the proposed workflow.
"""
import argparse, hashlib, json, os, re, shutil, tempfile, time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo
from xml.etree import ElementTree as ET
from lxml import html
import subprocess

BASE = 'https://www.city.sapporo.jp'
TZ = ZoneInfo('Asia/Tokyo')
CUT = date(2026,11,24)
FEED = '0003'
TITLE = '北海道札幌市 北区'
MAX_EVENTS = 200
DAYS = 90
LEDGER_MAX = 2000
USER_AGENT = 'J-Net21-RSS-monitor/1.0'
OLD_BASELINE_SHA = '93f2005ccd932f4305869c1b1ee894e61fcbcebcd400ee4af6b02589a438cfff'
@dataclass(frozen=True)
class Source:
    path: str
    heading: str
    xpath: str
    minimum: int
    maximum: int

SOURCES = {
    'long': Source('/kita/s178/2721.html','北区新着情報','//*[@id="tmp_contents"]/ul/li',30,120),
    'notice': Source('/kita/oshirase/index.html','北区からのお知らせ','//*[@id="tmp_what_news"]//ul/li',1,20),
    'machi': Source('/kita/machi/index.html','北区の取組・まちづくり','//*[@id="tmp_what_news"]//ul/li',1,20),
}
OLD_RSS = BASE+'/kitaku/whatsnew/kitaku_new.xml'
def norm(s): return ' '.join(s.split())
def digest(s): return hashlib.sha256(s.encode()).hexdigest()
def url(raw, base=BASE, legacy=False):
    u=urlsplit(urljoin(base,raw))
    prefixes=('/kita/','/kitaku/') if legacy else ('/kita/',)
    if (u.scheme,u.netloc)!=('https','www.city.sapporo.jp') or not u.path.startswith(prefixes) or not u.path.endswith('.html') or u.query or u.fragment or '..' in u.path.split('/'):
        raise ValueError('unapproved article URL: '+raw)
    return u.geturl()
def one(h,xpath):
    xs=h.xpath(xpath)
    if len(xs)!=1: raise ValueError('expected exactly one: '+xpath)
    return xs[0]
def list_rows(body, source):
    h=html.fromstring(body)
    if norm(one(h,'//h1').text_content())!=source.heading: raise ValueError('wrong page')
    rows=h.xpath(source.xpath)
    if not source.minimum<=len(rows)<=source.maximum: raise ValueError('implausible listing count')
    result={}
    for row in rows:
        a=one(row,'./a[@href]')
        m=re.fullmatch(r'(.+)[（(](\d{1,2})月(\d{1,2})日[）)]',norm(a.text_content()))
        if not m: raise ValueError('bad listing date')
        md=(int(m[2]),int(m[3]));date(2000,*md)
        u=url(a.get('href'),BASE+source.path)
        if u in result: raise ValueError('duplicate URL within listing')
        result[u]=(m[1].strip(),md)
    return result
def detail(body,u,today):
    h=html.fromstring(body)
    title=norm(one(h,'//h1').text_content())
    m=re.fullmatch(r'更新日[：:]\s*(\d{4})年(\d{1,2})月(\d{1,2})日',norm(one(h,'//*[@id="tmp_update"]').text_content()))
    if not m: raise ValueError('missing explicit year: '+u)
    d=date(*map(int,m.groups()))
    if d>today: raise ValueError('future detail date: '+u)
    main=one(h,'//*[@id="tmp_contents"]')
    if not title or not norm(main.text_content()): raise ValueError('empty article: '+u)
    for el in main.xpath('.//script|.//style|.//noscript'): el.drop_tree()
    # visible text + attachment/link/image revisions; not header, footer or HTTP timestamps.
    links=[(x.tag,norm(x.text_content()),x.get('href') or x.get('src') or '',x.get('alt') or '') for x in main.xpath('.//a[@href]|.//img[@src]')]
    fingerprint=digest(json.dumps([title,norm(main.text_content()),links],ensure_ascii=False))
    return dict(url=u,title=title,day=d.isoformat(),hash=fingerprint)
def old_items(body):
    root=ET.fromstring(body); ns='{http://purl.org/rss/1.0/}'; dc='{http://purl.org/dc/elements/1.1/}'
    if root.tag!='{http://www.w3.org/1999/02/22-rdf-syntax-ns#}RDF': raise ValueError('not RDF')
    out={}
    for i in root.findall(ns+'item'):
        u=url(i.findtext(ns+'link'),legacy=True); stamp=datetime.fromisoformat(i.findtext(dc+'date'))
        if stamp.utcoffset() is None or u in out: raise ValueError('bad old RDF')
        out[u]=dict(day=stamp.astimezone(TZ).date().isoformat(),title=i.findtext(ns+'title'))
    if not out: raise ValueError('empty old RDF')
    return out
def event_id(u,d,h):
    return 'urn:jnet21:municipality:'+FEED+':'+digest('|'.join([u,d,h]))
def guard(current,previous):
    for key,rows in current.items():
        old=set(previous.get(key,[])); new=set(rows)
        if old and (len(new)*2<len(old) or (key=='long' and len(old&new)*2<len(old))):
            raise ValueError('abrupt decline/turnover: '+key)
def validate_state(s, now=None):
    if s.get('old_sha256')!=OLD_BASELINE_SHA or s.get('feed')!=FEED or s.get('version')!=1 or type(s.get('events'))!=list or type(s.get('latest'))!=dict or type(s.get('lists'))!=dict:
        raise ValueError('invalid state schema')
    ids=set(); by_url={}; order=[]
    for e in s['events']:
        u=url(e['url']);date.fromisoformat(e['day']); detected=datetime.fromisoformat(e['detected'])
        if not re.fullmatch('[0-9a-f]{64}',e['hash']) or detected.utcoffset() is None or e['guid']!=event_id(u,e['day'],e['hash']) or e['guid'] in ids or not e['title']: raise ValueError('invalid event')
        if detected.astimezone(TZ).date()<date.fromisoformat(e['day']):
            raise ValueError('event detected before official date')
        if now is not None and (detected>now or date.fromisoformat(e['day'])>now.date()):
            raise ValueError('future prior event')
        ids.add(e['guid'])
        by_url.setdefault(u,[]).append(e)
        order.append((detected,e['day'],e['guid']))
    if order!=sorted(order,reverse=True): raise ValueError('event ordering')
    if set(s['lists'])!=set(SOURCES): raise ValueError('invalid source state')
    for k,vs in s['lists'].items():
        if not isinstance(vs,list) or len(vs)!=len(set(vs)) or not SOURCES[k].minimum<=len(vs)<=SOURCES[k].maximum: raise ValueError('invalid list state')
        for u in vs: url(u)
    for u,e in s['latest'].items():
        url(u);date.fromisoformat(e['day'])
        if not isinstance(e['hash'],str) or not re.fullmatch('[0-9a-f]{64}',e['hash']): raise ValueError('invalid latest hash')
    if set(s['latest'])!=set(by_url): raise ValueError('latest/event URL mismatch')
    for u,e in s['latest'].items():
        history=by_url[u]
        if e['day']!=max(x['day'] for x in history) or event_id(u,e['day'],e['hash']) not in ids:
            raise ValueError('latest/event fingerprint or date mismatch')
    if len(s['events'])>LEDGER_MAX or len(s['latest'])>LEDGER_MAX: raise ValueError('ledger cap')
    return s

def generate(fetch, now, previous=None, aliases=None):
    # aliases are reviewed old->current mapping, never inferred from title alone.
    now=now.astimezone(TZ); today=now.date()
    if previous is not None: validate_state(previous,now)
    lists={k:list_rows(fetch(BASE+s.path),s) for k,s in SOURCES.items()}
    guard(lists,previous['lists'] if previous else {})
    articles={}; mismatch=[]; sources={}
    for k, rows in lists.items():
        for u,(title,md) in rows.items():
            sources.setdefault(u,[]).append(k)
            if u not in articles: articles[u]=detail(fetch(u),u,today)
            d=date.fromisoformat(articles[u]['day'])
            if (d.month,d.day)!=md: mismatch.append(dict(url=u,source=k,label=md,detail=str(d)))
            if 'list_title' not in articles[u]: articles[u]['list_title']=title
    # A list date different from detail can be legitimate but must be reviewed before
    # automatic release; fail closed instead of silently normalizing.
    if mismatch: raise ValueError('list/detail month-day mismatch: '+json.dumps(mismatch,ensure_ascii=False))
    old_body=fetch(OLD_RSS)
    old=old_items(old_body)
    if hashlib.sha256(old_body).hexdigest()!=OLD_BASELINE_SHA or (previous is not None and previous.get('old_sha256')!=OLD_BASELINE_SHA):
        raise ValueError('official feed changed: review possible recovery before continuing')
    previous=previous or {'events':[],'latest':{},'lists':{}}
    floor=max(CUT,today-timedelta(days=DAYS))
    old_by_current={}
    for oldurl,cur in (aliases or {}).items():
        url(oldurl,legacy=True);url(cur)
        if oldurl not in old: continue
        old_by_current[cur]=max(old_by_current.get(cur,''),old[oldurl]['day'])
    for u,e in old.items():
        if u.startswith(BASE+'/kita/'): old_by_current[u]=max(old_by_current.get(u,''),e['day'])
    # Keep all event IDs for the 90-day date window, including items no longer
    # exposed in the 200-item RSS. Older dates never re-enter, even after eviction.
    events=[e.copy() for e in previous['events'] if date.fromisoformat(e['day'])>=floor]
    ids={e['guid'] for e in events}
    latest={u:e.copy() for u,e in previous['latest'].items() if date.fromisoformat(e['day'])>=floor}
    added=[]; excluded=[]
    for u,a in articles.items():
        d=date.fromisoformat(a['day']); g=event_id(u,a['day'],a['hash']); prev=latest.get(u)
        if prev and a['day']<prev['day']: raise ValueError('article date rollback: '+u)
        if d<floor: excluded.append((u,'past')); continue
        if a['day']<=old_by_current.get(u,''): excluded.append((u,'old RDF known')); continue
        if g not in ids:
            e=dict(url=u,title=a['list_title'],day=a['day'],hash=a['hash'],guid=g,detected=now.isoformat())
            events.append(e);ids.add(g);added.append(g)
        latest[u]={'day':a['day'],'hash':a['hash']}
    if len(events)>LEDGER_MAX or len(latest)>LEDGER_MAX: raise ValueError('ledger limit; review needed')
    events.sort(key=lambda e:(datetime.fromisoformat(e['detected']),e['day'],e['guid']),reverse=True)
    state=dict(feed=FEED,version=1,old_sha256=hashlib.sha256(old_body).hexdigest(),events=events,latest=latest,lists={k:list(v) for k,v in lists.items()})
    validate_state(state,now)
    if not events: raise ValueError('empty candidate feed; preserve previous')
    rss=render(state)
    audit=dict(counts={k:len(v) for k,v in lists.items()},short_only={k:sorted(set(v)-set(lists['long'])) for k,v in lists.items() if k!='long'},articles=articles,excluded=excluded,added=added,feed_count=min(len(events),MAX_EVENTS),old_count=len(old),known_aliases=old_by_current)
    return state,rss,audit

def render(state):
    validate_state(state)
    events=state['events']
    root=ET.Element('rss',version='2.0'); ch=ET.SubElement(root,'channel')
    for k,v in [('title',TITLE),('link',BASE+SOURCES['long'].path),('description','北区新着情報（補完RSS候補）。pubDateは検知時刻、本文の日付は公式更新日。')]: ET.SubElement(ch,k).text=v
    for e in events[:MAX_EVENTS]:
        item=ET.SubElement(ch,'item')
        for k,v in [('title',e['title']),('link',e['url']),('description','公式更新日：'+e['day']),('pubDate',format_datetime(datetime.fromisoformat(e['detected'])))]: ET.SubElement(item,k).text=v
        ET.SubElement(item,'guid',isPermaLink='false').text=e['guid']
    ET.indent(root)
    rss=ET.tostring(root,encoding='utf-8',xml_declaration=True)
    return rss

class Live:
    def __init__(self):
        self.last=0.; self.robots=None; self.cache={}
        robots=self._get(BASE+'/robots.txt','text/plain')
        self.robots=RobotFileParser();self.robots.parse(robots.decode('utf-8').splitlines())
    def _get(self,u,accept):
        # Use curl's verified TLS defaults. No cross-host redirect.
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)
            for attempt in range(2):
                time.sleep(max(0,1-(time.monotonic()-self.last))); self.last=time.monotonic()
                r=subprocess.run(['curl','--silent','--show-error','--connect-timeout','10','--max-time','35',
                    '--max-filesize','5000000','--user-agent',USER_AGENT,
                    '--cookie',str(p/'cookies'),'--cookie-jar',str(p/'cookies'),
                    '-o',str(p/'body'),'-w','%{http_code}\t%{content_type}\t%{redirect_url}',u],
                    capture_output=True,text=True)
                if r.returncode:
                    if attempt==0 and r.returncode in (7,28,56):
                        time.sleep(3);continue
                    raise ValueError('HTTP transport failed '+u+' '+r.stderr)
                code,ct,redirect=r.stdout.split('\t',2)
                if code in ('301','302','303','307','308') and redirect==u and attempt==0: continue
                if code!='200' or not any(t in ct.lower() for t in accept.split('|')):
                    raise ValueError('wrong HTTP response '+code+' '+u)
                body=(p/'body').read_bytes()
                if not body: raise ValueError('empty response '+u)
                return body
            raise ValueError('redirect loop '+u)
    def __call__(self,u):
        if not self.robots.can_fetch(USER_AGENT,u): raise ValueError('robots disallows '+u)
        if u not in self.cache: self.cache[u]=self._get(u,'xml|rdf' if u==OLD_RSS else 'text/html')
        return self.cache[u]

def write_new(out,state,rss,audit):
    out=Path(out)
    if out.exists(): raise ValueError('output must be a new directory')
    tmp=Path(tempfile.mkdtemp(dir=out.parent))
    try:
        (tmp/'state.json').write_text(json.dumps(state,ensure_ascii=False,indent=2))
        (tmp/'kita-candidate.xml').write_bytes(rss)
        (tmp/'audit.json').write_text(json.dumps(audit,ensure_ascii=False,indent=2))
        os.rename(tmp,out)
    finally:
        if tmp.exists(): shutil.rmtree(tmp)

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--snapshot',type=Path);p.add_argument('--now');p.add_argument('--previous',type=Path)
    p.add_argument('--previous-rss',type=Path);p.add_argument('--aliases',type=Path);p.add_argument('--out',type=Path,required=True)
    a=p.parse_args()
    now=datetime.fromisoformat(a.now) if a.now else datetime.now(TZ)
    if now.utcoffset() is None: raise ValueError('timezone required')
    prior=json.loads(a.previous.read_text()) if a.previous else None
    if bool(a.previous)!=bool(a.previous_rss): raise ValueError('state/RSS pair required')
    if a.previous_rss:
        validate_state(prior,now.astimezone(TZ))
        if render(prior)!=a.previous_rss.read_bytes(): raise ValueError('prior RSS/state mismatch')
    if a.out.exists(): raise ValueError('output must be a new directory')
    if a.snapshot:
        if not a.now: raise ValueError('snapshot acquisition timestamp required')
        files=json.loads(a.snapshot.read_text())
        fetch=lambda u:(a.snapshot.parent/files[u]).read_bytes()
    else:
        if a.now: raise ValueError('cannot override live acquisition date')
        fetch=Live()
    s,r,audit=generate(fetch,now,prior,json.loads(a.aliases.read_text()) if a.aliases else None)
    write_new(a.out,s,r,audit)
    print(json.dumps({k:v for k,v in audit.items() if k not in ('articles','excluded','added')},ensure_ascii=False))
if __name__=='__main__': main()
