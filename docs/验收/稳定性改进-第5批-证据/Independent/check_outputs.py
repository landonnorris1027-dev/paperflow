"""Reopen the temporary workspace in a fresh process while the UI is idle."""
import hashlib,json,sqlite3,subprocess,sys,shutil
from pathlib import Path
from docx import Document
from paperflow.agents.tasks import TaskManager
from paperflow.core.events import WorkspaceEventBus
root=Path(sys.argv[1]); tail=sys.argv[2]
out=Path(__file__).resolve().parent
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
m=json.loads((out/"e2e_migration_report.json").read_text("utf8"))
git=shutil.which("git")
assert git
def run(*args):return subprocess.run([git,*args],cwd=root,shell=False,check=True,capture_output=True).stdout
commit=run("rev-parse",m["branch"]).decode().strip()
assert commit==m["handoff_commit"]
assert run("show",commit+":"+m["submission_dir"]+"/main.tex")== (out/"e2e_migration_main.tex").read_bytes()
for key in ["template","class"]:
    assert sha(m[key+"_path"])==m[key+"_sha256"]
assert not m["differences"]
for key in ["formulas","figures","tables","citations","cross_references"]:
    assert m["source"][key]==m["latex"][key]>0
comp=m["compile"]
assert not any(comp[k] for k in ["exit_code","undefined_references","undefined_citations","errors","warnings"])
for k in ["pdf","log"]:
    assert sha(root/comp[k+"_path"])==comp[k+"_sha256"]
shutil.copyfile(root/comp["pdf_path"],out/"journal.pdf")
for p in out.glob("*.docx"):
    assert Document(p).paragraphs
db=root/".paperflow"/"state.sqlite"
with sqlite3.connect(db.as_uri()+"?mode=ro",uri=True) as conn:
    rows=conn.execute("select task_id,item_id,status,draft_path,content,content_sha256 from ai_rebuttal_drafts").fetchall()
    assert len(rows)==2 and len({row[1] for row in rows})==2
    manager=TaskManager(root,WorkspaceEventBus(root))
    try:
        for task,item,status,rel,body,h in rows:
            assert status=="linked" and body.endswith(tail) and sha(root/rel)==h
            assert body==(root/rel).read_text("utf8")==manager.get_task_detail(task)["full_reply"]
            assert conn.execute("select reply from rebuttal_items where item_id=?",(item,)).fetchone()[0]==body
            assert body in (out/"e2e_rebuttal_letter.md").read_text("utf8")
    finally:
        manager.shutdown()
print(json.dumps(dict(commit=commit,docx_opened=3,reopened_tasks=[(r[0],r[1],r[5]) for r in rows])))
