"""Offline-only proof of concept. No HTTP requests or production paths.
Run with a complete verified snapshot directory, not live or partial results.
List dates are day-level update labels, not article publication timestamps.
"""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.utils import format_datetime
from hashlib import sha256
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo
from xml.etree import ElementTree as ET
from lxml import html
import re, os, tempfile
TZ=ZoneInfo('Asia/Tokyo')
BASE='https://www.city.sapporo.jp'
CUT=date(2026,11,24)
NS='urn:jnet21:sapporo:validation:1'
ET.register_namespace('audit',NS)
def tag(s): return '{'+NS+'}'+s
@dataclass(frozen=True)
class Source:
    key:str
    path:str
    heading:str
    kind:str
    count:int
    prefix:str='/'
SOURCES={
 'city-new':[
 Source('business-news','/business/new/237094.html','新着情報一覧','long',60),
 Source('kurashi-news','/kurashi/new/237074.html','新着情報一覧','long',60),
 Source('health-news','/kenkoufukushi/new/237083.html','新着情報一覧','long',60),
 Source('child-news','/kodomo-kyouiku/new/237085.html','新着情報一覧','long',60),
 Source('culture-news','/240722.html','新着情報一覧','long',60),
 Source('gov-news','/shisei/new/237095.html','新着情報一覧','long',60),
 Source('business-support','/business/kigyo/index.html','企業への支援','short',3)],
 'atsu':[
 Source('atsu-news','/atsubetsu/oshirase/index.html','厚別区からのお知らせ','short',3,'/atsubetsu/'),
 Source('atsu-community','/atsubetsu/torikumi/index.html','厚別区の取組・まちづくり','short',3,'/atsubetsu/')],
 'kita':[
 Source('kita-news','/kita/s178/2721.html','北区新着情報','long',60,'/kita/'),
 Source('kita-notice','/kita/oshirase/index.html','北区からのお知らせ','short',3,'/kita/'),
 Source('kita-machi','/kita/machi/index.html','北区の取組・まちづくり','short',3,'/kita/')]
}
OLD={'city-new':'old-city','atsu':'old-atsu','kita':'old-kita'}
def official_url(raw,source):
    u=urlsplit(urljoin(BASE+source.path,raw))
    if (u.scheme,u.netloc)!=('https','www.city.sapporo.jp') or not u.path.startswith(source.prefix) or not u.path.endswith('.html') or u.query:
        raise ValueError('unapproved link '+raw)
    return urlunsplit((u.scheme,u.netloc,u.path,'',''))
def day_of(m,d,asof):
    # Choose most recent calendar occurrence; reject ambiguous future labels within the same month.
    if m==asof.month and d>asof.day: raise ValueError('future day in current month')
    y=asof.year if (m,d)<=(asof.month,asof.day) else asof.year-1
    result=date(y,m,d)
    if not 0 <= (asof-result).days <= 366: raise ValueError('day outside window')
    return result
def extract(body,source,asof):
    h=html.fromstring(body)
    if [' '.join(x.text_content().split()) for x in h.xpath('//h1')]!=[source.heading]:
        raise ValueError('wrong page or changed heading: '+source.key)
    xp='//*[@id="tmp_what_news"]//ul/li' if source.kind=='short' else '//*[@id="tmp_contents"]/ul/li'
    rows=h.xpath(xp)
    if len(rows)!=source.count: raise ValueError('unexpected count: '+source.key)
    output=[]
    for li in rows:
        a=li.xpath('./a[@href]')
        if len(a)!=1: raise ValueError('unrecognized row')
        t=' '.join(a[0].text_content().split())
        m=re.fullmatch(r'(.+)[（(](\d{1,2})月(\d{1,2})日[）)]',t)
        if not m: raise ValueError('unrecognized date '+t)
        url=official_url(a[0].get('href'),source)
        output.append((url,day_of(int(m[2]),int(m[3]),asof),m[1].strip(),source.key))
    if len({(r[0],r[1]) for r in output})!=len(output):
        raise ValueError('duplicate list identity '+source.key)
    return output
def old_items(body):
    root=ET.fromstring(body)
    rss='{http://purl.org/rss/1.0/}'
    dc='{http://purl.org/dc/elements/1.1/}'
    rdf='{http://www.w3.org/1999/02/22-rdf-syntax-ns#}'
    if root.tag!=rdf+'RDF': raise ValueError('old feed format mismatch')
    rows={}
    for i in root.findall(rss+'item'):
        u=i.findtext(rss+'link'); dt=datetime.fromisoformat(i.findtext(dc+'date')).astimezone(TZ).date()
        if not u or u in rows: raise ValueError('bad old item')
        rows[u]=dt
    if not rows: raise ValueError('empty old feed')
    return rows
def identity(feed,url,day):
    return 'urn:jnet21:sapporo:validation:'+sha256(f'{feed}|{url}|{day}'.encode()).hexdigest()
def validate(root,feed):
    if root.tag!='rss' or root.get('version')!='2.0' or len(root.findall('channel'))!=1:
        raise ValueError('bad candidate')
    ch=root.find('channel')
    if ch.findtext(tag('feed'))!=feed: raise ValueError('wrong candidate feed')
    ids={}
    for i in ch.findall('item'):
        u=i.findtext('link'); d=date.fromisoformat(i.findtext(tag('day')))
        g=i.findtext('guid')
        if g!=identity(feed,u,d) or g in ids or i.find('guid').get('isPermaLink')!='false':raise ValueError('bad GUID')
        if not i.findtext('title') or not i.findtext('pubDate'):raise ValueError('bad item')
        ids[g]=i
    if not ids: raise ValueError('empty candidate')
    return ids
def generate(feed,snapshot,now,previous=None):
    if feed=='city-new': raise ValueError('city-new blocked: year resolution and coverage unverified')
    if now.utcoffset() is None: raise ValueError('timezone required')
    now=now.astimezone(TZ)
    src=SOURCES[feed]
    if set(snapshot)!={x.key for x in src}|{OLD[feed]}:raise ValueError('incomplete snapshot')
    old=old_items(snapshot[OLD[feed]])
    rows={}
    for s in src:
        for u,d,t,k in extract(snapshot[s.key],s,now.date()):
            if d<CUT or (u in old and d<=old[u]):continue
            # same URL and listed date is one event even if categories use different titles
            row=rows.setdefault((u,d),[t,[]])
            row[1].append(k)
    if not rows:raise ValueError('empty current post-renewal selection')
    if previous:
        root=ET.fromstring(previous); known=validate(root,feed)
    else:
        root=ET.Element('rss',version='2.0'); ch=ET.SubElement(root,'channel')
        for k,v in [('title','札幌市 検証専用（'+feed+'）'),('link',BASE),('description','非本番・部分補完。pubDateは検知日時。'),(tag('feed'),feed)]:
            ET.SubElement(ch,k).text=v
        known={}
    ch=root.find('channel')
    # Refuse to append older events to a URL once a newer day is in ledger.
    latest={}
    for i in known.values():
        u=i.findtext('link'); d=date.fromisoformat(i.findtext(tag('day')))
        latest[u]=max(latest.get(u,d),d)
    for (u,d),(t,keys) in sorted(rows.items(),key=lambda x:(x[0][1],x[0][0]),reverse=False):
        g=identity(feed,u,d)
        if g in known or (u in latest and d<=latest[u]):continue
        state='旧RSS同一URLの更新' if u in old else ('候補RSS既出URLの更新' if u in latest else '旧RSS URL未一致・新規未確定')
        item=ET.Element('item')
        for k,v in [('title',t),('link',u),('description',state+'／一覧表示日 '+str(d)),('pubDate',format_datetime(now)),(tag('day'),str(d)),(tag('sources'),','.join(sorted(set(keys))))]:
            ET.SubElement(item,k).text=v
        ET.SubElement(item,'guid',isPermaLink='false').text=g
        ch.append(item)
        latest[u]=d
    result=ET.tostring(root,encoding='utf-8',xml_declaration=True)
    after=validate(ET.fromstring(result),feed)
    if any(ET.tostring(v)!=ET.tostring(after[k]) for k,v in known.items()):raise ValueError('history changed')
    return result
def write_candidate(feed,snapshot,now,target):
    target=Path(target)
    if target.name!=f'{feed}-candidate.xml':raise ValueError('validation path only')
    before=target.read_bytes() if target.exists() else None
    result=generate(feed,snapshot,now,before)
    temp=None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent,delete=False) as f:
            temp=f.name;f.write(result);f.flush();os.fsync(f.fileno())
        os.replace(temp,target)
    finally:
        if temp and os.path.exists(temp):os.unlink(temp)
def from_dir(feed,directory):
    root=Path(directory)
    return {k:(root/(k+'.body')).read_bytes() for k in [*[x.key for x in SOURCES[feed]],OLD[feed]]}
if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('feed',choices=('atsu','kita'));p.add_argument('raw');p.add_argument('output');p.add_argument('observed_at')
    a=p.parse_args();write_candidate(a.feed,from_dir(a.feed,a.raw),datetime.fromisoformat(a.observed_at),a.output)
