from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import chdir,redirect_stdout
from unittest.mock import patch,MagicMock
from xml.etree import ElementTree as ET
from io import StringIO
import before as b, scrape_municipality_1444_nishinoshima as c
L,D=[Path(f+'.html').read_text() for f in ('list','detail')]
old=Path('before.xml').read_bytes()
T=c.html.fromstring(D).xpath('//h1')[0].text
H='/news/2014'
A='href="'+H+'">'
N=L.replace(A,A+T)
U=c.SOURCE_URL+'2014'
count=0
def run(name,l=L,d=D,ok=False,n=1,m=c):
 global count
 calls=[]
 def get(u):
  if u==c.SOURCE_URL:return l
  calls.append(u)
  if d is None:raise TimeoutError()
  return d[u] if isinstance(d,dict) else d
 with TemporaryDirectory() as td,chdir(td),patch.object(m,'fetch',get):
  f=Path(c.OUTPUT_FILE); f.write_bytes(old)
  try:
   with redirect_stdout(StringIO()):m.main()
  except (RuntimeError,TimeoutError,ValueError) as e:
   assert not ok and f.read_bytes()==old and not Path(str(f)+'.tmp').exists(),name
   result='preserved '+str(e)
  else:
   assert ok,name
   result='generated'
  assert len(calls)==n,(name,calls)
  count+=1;print('PASS',name,result,'detail calls',n)
  return f.read_bytes()
run('original-live',m=b,n=0)
ref=run('original-normal',N,ok=True,n=0,m=b)
assert ref==run('normal',N,ok=True,n=0)
assert ref==run('live',ok=True)==Path(c.OUTPUT_FILE).read_bytes()
assert ref==run('repeat',Path('second-list.html').read_text(),Path('second-detail.html').read_text(),True)
assert ref==run('spaces',L.replace(A,A+' 　\t'),ok=True)
assert ref==run('absolute',L.replace(A,'href="'+U+'">'),ok=True)
for i,h in enumerate(['',' ','//bad.example/news/1',U+'?x',U+'#x',U+'/../1','http'+U[5:],'/news/x','javascript:void(0)',U.replace('www','www.bad')]):
 run('url-'+str(i),L.replace(A,'href="'+h+'">'),n=0)
run('normal-bad-url',N.replace(A,'href="">'),n=0)
run('truncated',L[:L.index(A)],n=0)
run('original-spaces',L.replace(A,A+' 　'),n=0,m=b)
run('original-empty-href',L.replace(A,'href="">'),n=0,m=b)
run('timeout',d=None)
for name,x in [('date',D.replace('12月10日','12月11日')),('identity',D.replace(H,H+'1')),('missing',D.replace('<h1>','<h3>')),('ambiguous',D.replace('<h1>','<h1>X</h1><h1>')),('empty',D.replace(T,' ')),('crumb',D.replace('breadCrumb','other')),('canonical',D.replace('</head>','<link rel="canonical" href="/news/1"></head>')),('no-date',D.replace('class="date"','class="other"'))]:
 run(name,d=x)
for name,x in [('future',L.replace('2026年12月10日','2099年12月10日')),('row',L.replace('pagelist-item','other',1)),('list',L.replace('pageList','other')),('missing-href',L.replace(A,'>')),('date-invalid',L.replace('12月10日','13月10日')),('duplicate-conflict',L.replace('/news/1990"',H+'"')),('no-rows','<html/>')]:
 run(name,x,n=0)
row=L[L.rindex('<li',0,L.index(A)):L.index('</li>',L.index(A))+5]
def extra(r):return L.replace(row,row+r)
assert ref==run('identical-duplicate',extra(row),ok=True)
u=U+'1'
multi=extra(row.replace(H,H+'1'))
out=run('two',multi,{U:D,u:D.replace(H,H+'1').replace(T,'テスト')},True,2)
assert ET.fromstring(out).findall('.//item')[7].findtext('title')=='テスト'
run('second-invalid',multi,{U:D,u:D},False,2)
many=extra(''.join(row.replace(H,H+str(i)).replace('></a>','>test</a>') for i in range(20)))
cap=run('limit',many,ok=True)
assert len(ET.fromstring(cap).findall('.//item'))==30
assert cap==run('original-limit',many.replace(A,A+T),ok=True,n=0,m=b)
for code in [301,302,303,307,308]:
 assert c.NoRedirect().redirect_request(None,None,code,'',{},'https://bad.example') is None
 count+=1;print('PASS redirect',code)
for status,url in [(200,U+'1'),(200,'https://bad.example'),(206,U)]:
 response=MagicMock();response.status=status;response.url=url
 with patch.object(c.OPENER,'open') as op,patch.object(c.time,'sleep'):
  op.return_value.__enter__.return_value=response
  try:c.fetch(U)
  except RuntimeError:assert op.call_count==4 and not response.read.called
  else:raise AssertionError()
 count+=1;print('PASS final',status,url)
def data(raw):
 items=ET.fromstring(raw).findall('.//item')
 result={e.findtext('guid'):ET.tostring(e,encoding='utf-8') for e in items}
 assert len(result)==len(items)==20
 return result
a,z=data(old),data(ref)
assert [k for k in a if k in z]==[k for k in z if k in a]
assert sum(a[k]==z[k] for k in a.keys()&z.keys())==18
print('PASS common 18, identical complete items and order')
for k in sorted(z.keys()-a.keys()):print('+',z[k].decode())
for k in sorted(a.keys()-z.keys()):print('-',a[k].decode())
print(count,'cases PASS')
