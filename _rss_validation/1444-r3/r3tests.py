import r2
from regression import *
mixed=[rows[i] for i in [1,2,3,4,5,7,8,9,10,11]]+fake(10)
assert len(set(r.read_rows(second(mixed))[1])&{i.findtext('guid') for i in ET.fromstring(old).findall('.//item')})==10
one_move=second(rows[7:8]+fake(6))
last_one=second(rows[7:8],True)
for mod in (r2,r):
 prior=mod is r2
 for label,x in [('same',second(rows)),('half',second(mixed))]:
  case(mod.__name__+'-'+label,x,20 if prior else None,mod,reason='Wrong page',calls=['list'])
 for label,x in [('one-mid',one_move),('one-final',last_one)]:
  case(mod.__name__+'-'+label,seven,7 if prior else None,mod,p2=x,reason='displaced',calls=verify+(['detail'] if prior else []))
for label,x in [('page2',second(rows)),('index',L.replace('  1\n</span>','  0\n</span>')),('no-current',L.replace('page current','page')),('dup',L.replace('<span class="page current">','<span class="page current">1</span><span class="page current">')),('prev',L.replace('<nav class="pagination" role="navigation" aria-label="pager">','<nav class="pagination"><a rel="prev" href="/news/">前</a>')),('no-nav',L.replace('class="pagination"','class="other"')),('bad-next',L.replace('?page=2','?page=9')),('lost-next',L.replace('rel="next"','')),('dup-nav',L.replace('</nav>','</nav><nav class="pagination"></nav>'))]:
 for tag,b in [('first',None),('existing',old)]:
  seen=[]
  with TemporaryDirectory() as td,chdir(td),patch.object(r,'fetch',lambda u: seen.append(u) or x):
   f=Path(r.OUTPUT_FILE)
   if b:f.write_bytes(b)
   try:r.main()
   except RuntimeError as e:
    assert (not f.exists() if not b else f.read_bytes()==b) and not Path(str(f)+'.tmp').exists()
    assert seen==[r.SOURCE_URL]
    print('PASS',label,tag,e)
   else: raise AssertionError(label)
for n in (2,3,4,5):
 case('mid-'+str(n),seven,7 if n>=4 else None,p2=second(rows[7:7+n]+fake(7-n)),reason='displaced')
case('final-short',seven,None,p2=second(rows[7:14],True),reason='displaced')
case('final-enough',page(rows[:9]),9,p2=second(rows[9:17],True))
case('first-valid',L,20,baseline=None,calls=['list','detail'])
case('larger-wrong',second(rows+fake(1)),None,reason='Wrong page',calls=['list'])
