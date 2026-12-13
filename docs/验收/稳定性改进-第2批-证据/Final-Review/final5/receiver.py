"""Test two receivers with identical model and text but different loopback ports."""
import os,sys,json,hashlib,tempfile
from pathlib import Path
sys.path.insert(0,str(Path.cwd()/"tests"))
from test_m4_runners_tasks import _MockOpenAIServer, _setup_v2_workspace, _wait_for_terminal
from fastapi.testclient import TestClient
from paperflow.api.app import create_app
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    os.environ.update(LOCALAPPDATA=str(root/"profile"),CODEX_HOME=str(root/"noauth"))
    ws=root/"paper"
    ws.mkdir()
    _setup_v2_workspace(ws)
    with _MockOpenAIServer(stream=False) as one, _MockOpenAIServer(stream=False) as two, TestClient(create_app(ws),base_url="http://127.0.0.1",headers={"Sec-Fetch-Mode":"cors"}) as c:
        def save(target):
            payload={"runner":"openai_compat","openai_compat":{"model":"mock-model-alpha","base_url":target.base_url}}
            assert c.put("/api/agent/options",json=payload).status_code==200
            assert target.base_url in (ws/".paperflow"/"runtime.yaml").read_text(encoding="utf-8")
        data={"runner":"openai_compat","skill":"polish","instruction":"Synthetic only","scope":{"section_id":"sec-method"}}
        url="/api/tasks"
        save(one)
        for operation,old,new in [("create",one,two),("retry",two,one)]:
            def preview(target):
                report=c.post("/api/tasks/preview",json=data).json()
                assert report["receiver"]==target.base_url+"/chat/completions"
                assert report["boundary"]=="http_body" and report["model"]=="mock-model-alpha"
                return report
            pre=preview(old)
            save(new)
            req=data if operation=="create" else {}
            stale=c.post(url,json={**req,"preview_sha256":pre["preview_sha256"]})
            assert stale.status_code==409 and stale.json()["error_code"]=="ERR_TASK_PREVIEW_CHANGED"
            assert not new.requests and len(old.requests)==int(operation=="retry")
            current=preview(new)
            assert current["prompt"]==pre["prompt"] and current["preview_sha256"]!=pre["preview_sha256"]
            send=c.post(url,json={**req,"preview_sha256":current["preview_sha256"]})
            assert send.status_code==202, (send.status_code,send.json().get("error_code"))
            tid=send.json()["task"]["task_id"]
            task=_wait_for_terminal(c,tid,timeout=40)
            assert task["status"]=="succeeded"
            assert len(new.requests)==1 and len(old.requests)==int(operation=="retry")
            msg=new.requests[0]
            assert msg["messages"][0]["content"]==current["prompt"] and msg["model"]==current["model"]
            print(json.dumps(dict(operation=operation,previous=pre["receiver"],current=current["receiver"],stale=409,status=task["status"],model=msg["model"],match=True,sha256=hashlib.sha256(current["prompt"].encode()).hexdigest())),flush=True)
            url=f"/api/tasks/{tid}/retry"
