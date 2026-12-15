from paperflow.drafting import validate_candidate_coverage
from paperflow.agents.tasks import _redact_line,TaskManager
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.db import init_workspace
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import closing
import os
base='<!-- pf:sec=start -->\n# Intro\nHello\n<!-- pf:sec=mid -->\n# Method\nMethod\n'
try: print('negation',validate_candidate_coverage(baseline_files={'a':base},candidate_files={'a':base.split('<!-- pf:sec=mid')[0]},instruction='不要删除任何章节'))
except Exception as e:print(type(e).__name__,str(e))
print('credential',_redact_line('token=synthetic_probe_only',None))
with TemporaryDirectory() as tmp:
 w=Path(tmp);(w/'manuscript').mkdir();(w/'manuscript/paper.md').write_text(base,encoding='utf8')
 m=TaskManager(w,WorkspaceEventBus(w));m.start_instance()
 print('fresh instances',len(m.instance_status_summary()))
 if not (w/'.paperflow/state.sqlite').exists():init_workspace(w)
 with closing(m._open_db()) as db:
  db.execute("INSERT INTO task_instances VALUES ('paused',?,'web','2000','2000','2000','active')",(os.getpid(),))
  db.execute("INSERT INTO agent_tasks (task_id,skill,instruction,runner,status,scope_json,ref_keys_json,metric_table_ids_json,logs_json,summary,created_at,owner_instance_id,attempt_token,recovery_state) VALUES ('paused_task','polish','x','codex','running','{}','[]','[]','[]','','2000','paused','t','none')")
  db.commit()
 print('live pid stale lease',m.recover_stale_tasks())
 m.shutdown()
