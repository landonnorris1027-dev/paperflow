"""Run in repository root. Hash actual Windows bytes. Never include a manifest in itself."""
import hashlib
import subprocess
import sys
from pathlib import Path

here = Path(__file__).resolve().relative_to(Path.cwd()).parent
base = here.parent
manifest = base / "Batch2-Integrated.sha256"
def git(*args):
    return subprocess.run(["git", *args], check=True, shell=False, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL).stdout
def files(*args):
    return {Path(p.decode("utf8")) for p in git(*args, "-z").split(b"\0") if p}
def digest(data):
    return hashlib.sha256(data).hexdigest()
def lines(paths):
    return "".join(f"{digest(p.read_bytes())}  {p.as_posix()}\n" for p in sorted(paths,key=lambda p:p.as_posix()) if p.is_file())
def verify(path):
    count=0
    for entry in path.read_text(encoding="utf-8-sig").splitlines():
        if entry.startswith("#"): continue
        expected,name=entry.split("  ",1)
        if digest(Path(name).read_bytes()) != expected.lower(): raise ValueError(name)
        count+=1
    print(path,count,digest(path.read_bytes()))
if sys.argv[1]=="verify":
    for name in sys.argv[2:]: verify(Path(name))
    raise SystemExit
changed=files("diff","--name-only","HEAD")|files("ls-files","--others","--exclude-standard")
head=git("rev-parse","HEAD").decode().strip()
branch=git("branch","--show-current").decode().strip()
diff=digest(git("diff","--binary","HEAD"))
header=f"# {branch} HEAD {head}\n# git diff --binary HEAD SHA256 {diff}\n"
if sys.argv[1]=="product":
    paths=files("ls-files","--cached","--others","--exclude-standard")
    paths={p for p in paths if p.parts[0]!="docs" or p.parts[1]=="specs"}
    paths.update({here/"verify.cjs",here/"suite.ps1"})
    dest=here/"product.sha256"
elif sys.argv[1]=="integrate":
    verify(here/"product.sha256")
    paths=changed-{manifest}
    dest=manifest
else: raise ValueError("product | integrate | verify FILE...")
dest.write_text(header+lines(paths),encoding="utf8",newline="\n")
print(header)
verify(dest)
