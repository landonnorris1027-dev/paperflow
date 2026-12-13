import subprocess,sys,hashlib,json
from pathlib import Path
r=Path(__file__).resolve().relative_to(Path.cwd()).parent
e=r.parent.parent
f=e/"Final-Acceptance"
def git(*args):
    return subprocess.check_output(["git",*args],stderr=subprocess.DEVNULL)
def files(*args):
    return {Path(p.decode()) for p in git(*args,"-z").split(b"\x00") if p}
def digest(b):
    return hashlib.sha256(b).hexdigest()
print(git("branch","--show-current").decode().strip(),git("rev-parse","HEAD").decode().strip())
d=digest(git("diff","--binary","HEAD"))
print("diff",d)
assert d=="326d28537dccdadb968bcdca495f32201537223780be3f0b8c6e214cf39678c8"
product={p for p in files("ls-files","--cached","--others","--exclude-standard") if p.parts[0]!="docs" or p.parts[1]=="specs"}|{f/"verify.cjs",f/"suite.ps1"}
man=e/"Batch2-Integrated.sha256"
changed=files("diff","--name-only","HEAD")|files("ls-files","--others","--exclude-standard")
expected={p for p in changed if not p.is_relative_to(r)}-{man}
for target,paths in [(f/"product.sha256",product),(man,expected)]:
    entries={Path(l[66:]):l[:64] for l in target.read_text(encoding="utf-8-sig").splitlines() if not l.startswith("#")}
    print(target.name,digest(target.read_bytes()),len(entries),"missing",paths-entries.keys(),"unexpected",entries.keys()-paths)
    assert entries.keys()==paths
    assert all(digest(p.read_bytes())==h for p,h in entries.items())
for folder in [*(r/"run"/("chrome"+str(i)) for i in range(1,4)),r/"direct"]:
    doc=json.loads((folder/"e2e-summary.json").read_text(encoding="utf-8"))
    s=doc["summary"]
    assert doc["ok"] and all(s["checks"][field]=="passed" for field in ("capabilityDiagnosticsBackend","controlledAuthUi","outboundPreviewAndRow21","delayedEditAnd760","corruptConfigRecovery"))
    assert {(p["width"],p["height"],p["status"]) for p in s["viewports"]}=={(1440,900,"passed"),(760,550,"passed")}
    assert all(s[field]==0 for field in ("cspViolations","consoleErrors","pageErrors","inlineStyleCount"))
    assert (folder/"diagnostics-backend-1440.png").read_bytes()[:8]==b"\x89PNG\r\n\x1a\n"
    print(folder.name,"all checks passed",s["delivery"])
