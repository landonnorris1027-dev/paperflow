from pathlib import Path
from tempfile import TemporaryDirectory
from paperflow.core.db import init_workspace
from paperflow.core.events import WorkspaceEventBus
from paperflow.metrics import import_metrics_file
from paperflow.audit_async import AuditManager, list_audit_annotations

with TemporaryDirectory() as d:
    root=Path(d)
    init_workspace(root)
    path=root/"manuscript"/"01.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text("initial", encoding="utf-8")
    def add(name,first):
        r=import_metrics_file(root, filename=name,content=f"Model,Accuracy\nAlpha,{first}\nBeta,71\n".encode(),column_metadata={"Accuracy":{"unit":"%","stat_method":"mean"}})
        print(r.table.name,r.table.table_id)
    def check(phrases):
        path.write_text("\n\n".join(phrases), encoding="utf-8")
        m._execute_audit(file_path=None,section_id=None,mode="fact_check")
        for a in list_audit_annotations(root)[0]:
            if a.metric_ref:
                print(a.target_text, a.status.value, a.metric_ref.experiment, a.metric_ref.table_id, a.metric_ref.table_value, a.metric_ref.candidate_count)
    m=AuditManager(root, WorkspaceEventBus(root))
    try:
        add("trial.csv",92)
        check(["Alpha mean Accuracy = 92%.","Beta mean Accuracy = 92%.","Mean Accuracy = 92%.","Alpha‑X mean Accuracy = 92%.","Alpha and Gamma mean Accuracy = 92%.","Alpha–X mean Accuracy = 92%.","Alpha mean Accuracy = 92% per day."])
        add("Alpha.csv",83)
        check(["Alpha mean Accuracy = 83%.","trial: Alpha mean Accuracy = 92%.","Alpha: Beta mean Accuracy = 71%.","Alpha: Alpha mean Accuracy = 83%."])
    finally:
        m.shutdown()