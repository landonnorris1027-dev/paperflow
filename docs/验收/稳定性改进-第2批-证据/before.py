"""Run only on the Batch1-Review baseline. No model turns or authentication writes."""
import tempfile, os, shutil, time, inspect
from pathlib import Path
from fastapi.testclient import TestClient
from paperflow.api.app import create_app
from paperflow.core.db import init_workspace
from paperflow.core.agent_protocol import _argv, ProtocolAgentConfig
from paperflow.core.agent_runner import load_runtime_config
from paperflow.agents.tasks import _collect_v2_metrics_context
from paperflow.drafting import build_drafting_prompt
with tempfile.TemporaryDirectory() as d:
    root=Path(d)
    init_workspace(root)
    runtime=root/'.paperflow'/'runtime.yaml'
    with TestClient(create_app(root),base_url='http://127.0.0.1') as c:
        def req(method,path,data=None):
            start=time.monotonic()
            r=c.request(method,'/api/'+path,json=data)
            print(method,path,data,r.status_code,round(time.monotonic()-start,3),r.json().get('error_code'))
            return r.json()
        for i in range(2):
            opts=req('GET','agent/options')
        for a in opts['runners']:
            print(a['runner'],a['executable'],a['available'])
        for agent in ['antigravity','opencode']:
            try: print('protocol',agent,_argv(ProtocolAgentConfig(agent=agent))[0])
            except Exception: print(agent,'missing')
        for p in ['agent/login','tasks/preview','agent/capabilities']:
            req('GET',p)
        print('doctor keys',req('GET','doctor').keys())
        print(req('POST','agent/probe',{'runner':'codex'}))
        os.environ['CODEX_HOME']=str(root/'empty')
        print(req('POST','agent/probe',{'runner':'codex'}))
        for p in ['codex',shutil.which('codex'),None]:
            print(req('PUT','agent/options',{'runner':'codex','executable':p}).get('selection'))
            if runtime.exists(): print('protocol',load_runtime_config(root)[1].protocol)
        runtime.write_text('command: [',encoding='utf-8')
        req('GET','agent/options')
        req('POST','agent/probe',{'runner':'codex'})
        req('PUT','agent/options',{'runner':'codex'})
        for f in [build_drafting_prompt,_collect_v2_metrics_context]:
            print([s.strip() for s in inspect.getsource(f).splitlines() if 'LIMIT ' in s or '[:20]' in s])

