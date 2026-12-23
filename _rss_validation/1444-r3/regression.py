from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import chdir,redirect_stdout
from unittest.mock import patch
from xml.etree import ElementTree as ET
from io import StringIO
import re, before, initial, scrape_municipality_1444_nishinoshima as r
L,D=map(lambda n: Path(n+'.html').read_text(),['list','detail'])
old=Path('before.xml').read_bytes()
T=r.html.fromstring(D).xpath('//h1')[0].text
rows=re.findall('<li class="pagelist-item.*?</li>',L,re.S)
assert len(rows)==20
def page(parts,normal=False):
 x=L[:L.index(rows[0])]+"\n".join(parts)+L[L.index(rows[-1])+len(rows[-1]):]
 return x.replace('2014"></a>', '2014">'+T+'</a>') if normal else x
seven=page(rows[:7])
assert seven.endswith(L[L.index('</ul>',L.index(rows[-1])):])
def count(b): return len(ET.fromstring(b).findall('./channel/item'))
def case(label,first,expected,mod=r,again=None,p2=None,baseline=old,reason='',calls=None):
 seen=[]
 def fetch(url):
  if url==r.SOURCE_URL:
   value=first if 'list' not in seen or again is None else again
   seen.append('list')
  elif url==r.SOURCE_URL+'2014':seen.append('detail');value=D
  elif url==r.SOURCE_URL+'?page=2':seen.append('page2');value=p2
  else: raise AssertionError(url)
  if value is None:raise TimeoutError('unavailable')
  return value
 with TemporaryDirectory() as td,chdir(td),patch.object(mod,'fetch',fetch):
  f=Path(mod.OUTPUT_FILE)
  if baseline is not None:f.write_bytes(baseline)
  try:
   with redirect_stdout(StringIO()):mod.main()
  except (RuntimeError,TimeoutError,ET.ParseError) as e:
   assert expected is None and reason in str(e),(label,e)
   assert f.read_bytes()==baseline and not Path(str(f)+'.tmp').exists()
   result='STOP unchanged '+str(e)
  else:
   assert expected==count(f.read_bytes()),label
   result='write '+str(expected)
  if calls is not None:assert seen==calls,(label,seen)
  print('PASS',label,result,seen)
case('main-7',seven,None,before,reason='Missing article')
case('initial-7',seven,7,initial)
case('initial-normal-7',page(rows[:7],True),7,initial)
def second(parts,last=False):
 x=page(parts,True)
 a=x.index('<nav class="pagination"')
 b=x.index('</nav>',a)
 return x[:a]+'<nav class="pagination"><span class="page current">2</span>'+('' if last else '<a rel="next" href="/news/?page=3">3</a>')+x[b:]
def single(x):return re.sub('<nav class="pagination".*?</nav>','',x,flags=re.S)
def fake(n):
 return [re.sub('/news/[0-9]+','/news/'+str(9000+i),rows[-1]) for i in range(n)]
full=second(fake(20))
short=second(rows[7:14])
verify=['list','list','page2']
case('R2-seven',seven,None,p2=full,reason='sizes',calls=verify)
case('R2-normal-seven',page(rows[:7],True),None,p2=full,reason='sizes',calls=verify)
case('R2-repeated-first',seven,None,p2=seven,reason='Wrong page')
case('R2-restored',seven,None,again=L,reason='changed',calls=['list','list'])
case('R2-middle-loss',page(rows[:8]+rows[9:]),None,p2=full,reason='sizes')
case('R2-tail-loss',page(rows[:19]),None,p2=full,reason='sizes')
case('R2-second-down',seven,None,reason='unavailable')
case('R2-overlap',seven,None,p2=second(rows[6:13]),reason='Overlapping')
case('R2-both-short',seven,None,p2=second(fake(7)),reason='displaced')
case('R2-valid-resize-7',seven,7,p2=short,calls=verify+['detail'])
case('R2-valid-resize-19',page(rows[:19]),19,p2=second([rows[-1]]+fake(18)))
case('R2-valid-resize-10',page(rows[:10],True),10,p2=second(rows[10:]),calls=verify)
case('R2-last-page',page(rows[:18]),18,p2=second(rows[18:],True))
case('R2-single-small',single(page(rows[:19])),19,calls=['list','list','detail'])
case('R2-single-large',single(seven),None,reason='Large loss')
case('R2-first-run',single(page(rows[:6])),6,baseline=None)
case('R2-change-title',seven,None,again=seven.replace('町営住宅','変更'),reason='changed')
case('R2-change-order',seven,None,again=page(rows[:7][::-1]),reason='changed')
case('R2-change-date',seven,None,again=seven.replace('12月21日','12月20日'),reason='changed')
case('R2-bad-next',seven.replace('/news/?page=2','https://bad.example/'),None,reason='Unexpected pagination',calls=['list'])
case('R2-same-size',L,20,calls=['list','detail'])
case('R2-no-detail',page(rows,True),20,calls=['list'])
case('R2-all-new',page(fake(20)),20,calls=['list','list'])
case('R2-empty-baseline',L,None,baseline=b'<rss/>',reason='channel')
case('R2-corrupt-baseline',L,None,baseline=b'<rss>')
base=ET.fromstring(old)
channel=base.find('channel')
for item in channel.findall('item')[7:]: channel.remove(item)
case('R2-small-baseline',single(page(rows[:6],True)),6,baseline=ET.tostring(base),calls=['list','list'])
case('R2-same-count-replaced',page(fake(20)),None,again=L,reason='changed')
