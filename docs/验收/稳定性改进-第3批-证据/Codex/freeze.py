from pathlib import Path as P
import json,hashlib,subprocess,shutil
c=P(__file__).resolve().parent.relative_to(P.cwd())
d=c.parent/'Gemini'
h=lambda b:hashlib.sha256(b).hexdigest()
def git(*a):
    return subprocess.run([shutil.which('git'),*a],capture_output=True,check=True,shell=False).stdout
def manifest(name,files):
    paths=sorted({p.as_posix() for p in files})
    data=''.join(f'{h(P(p).read_bytes())}  {p}\n' for p in paths).encode()
    (c/name).write_bytes(data)
    return {'count':len(paths),'sha256':h(data)}
def verify():
    for name in ['product.sha256','evidence.sha256']:
        for line in (c/name).read_text('utf8').splitlines():
            expected,path=line.split('  ',1)
            assert h(P(path).read_bytes())==expected,path
    print('all entries verified')
paths=[P(l.split('  ',1)[1]) for l in (d/'product.sha256').read_text('utf8').splitlines()]
paths.extend(f for f in P('docs/specs').glob('*') if f.is_file())
paths.extend(P(p.decode()) for p in git('ls-files','--others','--exclude-standard','-z').split(b'\0') if p and not p.startswith(b'docs/'))
prod=manifest('product.sha256',paths)
delta=git('diff','--binary','HEAD')
meta={'branch':git('branch','--show-current').decode().strip(),'head':git('rev-parse','HEAD').decode().strip(),'diff_bytes':len(delta),'diff_sha256':h(delta),'product':prod,'dist':{p.as_posix():h(p.read_bytes()) for root in ['web/dist','desktop/dist'] for p in sorted(P(root).rglob('*')) if p.is_file()}}
for l in (d/'evidence.sha256').read_text('utf8').splitlines():
    x,p=l.split('  ',1)
    assert h(P(p).read_bytes())==x,p
(c/'status.log').write_bytes(git('-c','core.quotepath=false','status','--short','--branch','-uall'))
(c/'snapshot.json').write_bytes((json.dumps(meta,ensure_ascii=False,indent=2)+'\n').encode())
e=manifest('evidence.sha256',[f for f in c.rglob('*') if f.is_file() and f!=c/'evidence.sha256'])
verify()
print(meta['branch'],meta['head'],len(delta),h(delta),prod,h((c/'snapshot.json').read_bytes()),e)

