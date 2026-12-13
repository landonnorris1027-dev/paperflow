"""Read only provider queries. No login/start, no inference. Temporary workspace only."""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import json, os, sys, shutil, time
from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
from paperflow.api.app import create_app
from paperflow.core.db import init_workspace
from paperflow.core.agent_runner import load_runtime_config
from paperflow.core.agent_programs import identify
from paperflow.core.models import AgentRunnerKind as Kind


def log(**data):
    print(json.dumps(data,ensure_ascii=False),flush=True)

def brief(a):
    fields="runner version identity available launcher executable mode login account_type authorization model_status capabilities cached login_methods last_call".split()
    return {**{k:a.get(k) for k in fields},"model_count":len(a["models"])}

def get(c,url):
    ts=perf_counter()
    result=c.get("/api/"+url)
    elapsed=round(perf_counter()-ts,3)
    assert result.status_code==200,result.status_code
    data=result.json()
    log(get=url,seconds=elapsed,status=result.status_code,runners=[brief(a) for a in data.get("runners",[])],
        checks={i["key"]:i["status"] for i in data.get("checks",[])})
    return data

def probe(c,k):
    body={"runner":k,"online":True,"refresh":True}
    start=perf_counter()
    r=c.post("/api/agent/probe",json=body)
    log(post="agent/probe",body=body,seconds=round(perf_counter()-start,3),status=r.status_code,report=brief(r.json()))
    return r.json()

with TemporaryDirectory() as d:
    root=Path(d)
    init_workspace(root)
    (root/"manuscript").mkdir(exist_ok=True)
    (root/"manuscript"/"paper.md").write_bytes(b"# Test\r\n\r\nSynthetic text.\r\n")
    app=create_app(root)
    with TestClient(app,base_url="http://127.0.0.1") as c:
        cold=get(c,"agent/options")
        get(c,"agent/options")
        get(c,"agent/options?refresh=true")
        for k in ["codex","opencode","antigravity","cursor","claude_code"]:
            a=probe(c,k)
            if k=="codex":
                assert a["login"]=="logged_in" and a["models"] and a["last_call"] is None
        for token in ["codex",shutil.which("codex"),None]:
            body={"runner":"codex","executable":token}
            response=c.put("/api/agent/options",json=body)
            assert response.status_code==200,response.status_code
            cfg=load_runtime_config(root)[1]
            checked=identify(Kind.CODEX,cfg)
            log(put="agent/options",body=body,selection=response.json()["selection"],protocol=bool(cfg.protocol),
                signed_readonly=checked.verified_readonly)
            assert not cfg.protocol
        get(c,"agent/capabilities?runner=codex")
        home=root/"isolated"
        home.mkdir()
        os.environ["CODEX_HOME"]=str(home)
        assert probe(c,"codex")["login"]=="logged_out"
        if sys.platform=="win32":
            stub=root/"slow.cmd"
            stub.write_text(f'@echo off\r\n"{sys.executable}" -c "import time;time.sleep(30)"\r\n',encoding="utf-8")
            with ThreadPoolExecutor(max_workers=1) as pool:
                start=perf_counter()
                pending=pool.submit(c.post,"/api/agent/probe",json={"runner":"codex","executable":str(stub),"online":False})
                time.sleep(0.3)
                for resource in ["refs","figures","document"]:
                    before=perf_counter()
                    r=c.get("/api/"+resource)
                    log(resource=resource,status=r.status_code,seconds=round(perf_counter()-before,3),still_pending=not pending.done())
                slow=pending.result()
                log(slow=brief(slow.json()),seconds=round(perf_counter()-start,3))
                assert slow.json()["identity"]=="timeout"

