import hashlib,subprocess,pathlib,json
P=pathlib.Path
g=P(__file__).parent.parent/'Gemini'
h=lambda b:hashlib.sha256(b).hexdigest()
b=subprocess.check_output(['git','diff','--binary','HEAD'],stderr=subprocess.DEVNULL)
print(len(b),h(b))
for name in ['product.sha256','evidence.sha256']:
 f=g/name
 rows=f.read_text('utf8').splitlines()
 print(name,len(rows),h(f.read_bytes()))
 for row in rows:
  sha,path=row.split('  ',1)
  if not P(path).exists() or h(P(path).read_bytes())!=sha: print('mismatch',path)
