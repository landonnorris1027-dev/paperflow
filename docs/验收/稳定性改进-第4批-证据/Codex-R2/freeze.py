from pathlib import Path
import subprocess,shutil,json,hashlib
c=Path(__file__).parent
g=c.parent/'Gemini'
git=shutil.which('git')
def run(*args): return subprocess.check_output([git,*args],stderr=subprocess.DEVNULL,shell=False)
def h(b):return hashlib.sha256(b).hexdigest()
def fh(p):return h(p.read_bytes())
def manifest(name,files):
 files=sorted(set(files))
 path=c/(name+'.sha256')
 path.write_text(''.join(f'{fh(p)}  {p.as_posix()}\n' for p in files),'utf8',newline='\n')
 return {'count':len(files),'sha256':fh(path)}
base=json.loads((g/'snapshot.json').read_text('utf8'))
assert fh(g/'snapshot.json')=='1652082e207fb4acc276ff36b6b3b48a96927ad7fb11a2293ead38db5b5c280c'
for name in ['product','evidence']:
 assert fh(g/(name+'.sha256'))==base[name+'_manifest_sha256']
for row in (g/'evidence.sha256').read_text('utf8').splitlines():
 sha,path=row.split('  ',1)
 assert fh(Path(path))==sha,path
diff=run('diff','--binary','HEAD')
prod=[Path(line.split('  ',1)[1]) for line in (g/'product.sha256').read_text('utf8').splitlines()]
dist=[p for folder in ['web/dist','desktop/dist'] for p in Path(folder).rglob('*') if p.is_file()]
status=run('-c','core.quotePath=false','status','--short','--untracked-files=all')
(c/'status.log').write_bytes(status)
data={'head':run('rev-parse','HEAD').decode().strip(),'branch':run('branch','--show-current').decode().strip(),'diff_bytes':len(diff),'diff_sha256':h(diff),'product':manifest('product',prod),'dist':manifest('dist',dist)}
assert data['head']==base['base_head'] and data['branch']==base['branch']
data['evidence']=manifest('evidence',[p for p in c.rglob('*') if p.is_file() and p.name not in ['snapshot.json','evidence.sha256']])
(c/'snapshot.json').write_text(json.dumps(data,indent=2)+'\n','utf8',newline='\n')
print(data,fh(c/'snapshot.json'))
