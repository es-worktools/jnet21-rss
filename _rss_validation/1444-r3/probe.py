"""No repository writes. Without --live, replay two saved list pages and a detail."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import chdir
from unittest.mock import patch
from xml.etree import ElementTree as ET
import sys
import before as old
import scrape_municipality_1444_nishinoshima as new
base=Path('before.xml').read_bytes()
root=Path.cwd()
live=sys.argv[1:]==['--live']
assert live or not sys.argv[1:]
source=new.SOURCE_URL
http=new.fetch
def get(u):
    names={source:'live1.html',source+'?page=2':'live2.html',source+'2014':'live2014.html'}
    data=http(u) if live else (root/names[u]).read_bytes().decode('utf-8-sig')
    print('HTTP200' if live else 'fixture',u,sha256(data.encode()).hexdigest())
    return data
first=get(source)
d,a=new.read_rows(first)
assert new.pager(d,1)
second=get(source+'?page=2')
d2,b=new.read_rows(second)
more=new.pager(d2,2)
assert not set(a)&set(b) and (len(a)==len(b) if more else len(b)<=len(a))
print('page sizes',len(a),len(b),'blank titles',sum(not title for title,date in a.values()))
def generate(mod):
    calls=[]
    def read(url):
        calls.append(url)
        if url==source and calls.count(source)==1:return first
        if url==source+'?page=2':return second
        return get(url)
    with TemporaryDirectory() as td,chdir(td),patch.object(mod,'fetch',read):
        path=Path(mod.OUTPUT_FILE)
        path.write_bytes(base)
        try:mod.main()
        except Exception as e:
            assert path.read_bytes()==base and not Path(str(path)+'.tmp').exists()
            if mod is old and str(e)=='Missing article title or URL' and any(not v[0] for v in a.values()):
                print('old stopped, baseline unchanged')
                return None
            raise
        return path.read_bytes()
old_result=generate(old)
result=generate(new)
if old_result is not None: assert old_result==result
def ids(raw):return [x.findtext('guid') for x in ET.fromstring(raw).findall('./channel/item')]
assert ids(result)==list(a)[:new.MAX_ITEMS]
prior=set(ids(base))
print('added',sorted(set(ids(result))-prior),'removed',sorted(prior-set(ids(result))))
print('candidate sha256',sha256(result).hexdigest())
if not live: assert result==Path(new.OUTPUT_FILE).read_bytes()
