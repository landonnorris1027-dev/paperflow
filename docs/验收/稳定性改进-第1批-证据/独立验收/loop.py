from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from contextlib import ExitStack
import threading, json, secrets, tempfile
from pathlib import Path
from fastapi.testclient import TestClient
from paperflow.api.app import create_app
from paperflow.core.agent_runner import OpenAICompatibleApiRunner, load_runtime_config
from paperflow.core.credentials import forget
from paperflow.core.db import init_workspace
key="synthetic-"+secrets.token_hex(12)
seen=[]
class Service(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        auth=self.headers.get("Authorization")
        seen.append((self.server.server_port,self.path,auth==("Bearer "+key),auth is None))
        value=auth or "OK"
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"data":[{"id":value}],"choices":[{"message":{"content":value}}]}).encode())
    do_POST=do_GET
with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
    root=Path(tmp).resolve()
    init_workspace(root)
    def create():
        srv=stack.enter_context(ThreadingHTTPServer(("127.0.0.1",0), Service))
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        stack.callback(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_port}/v1"
    a,b=create(),create()
    c=stack.enter_context(TestClient(create_app(root), base_url="http://127.0.0.1"))
    def body(url,k,model):
        return dict(runner="openai_compat",openai_compat=dict(base_url=url,model=model,api_key=k))
    def save(url,k,model):
        r=c.put("/api/agent/options",json=body(url,k,model))
        assert r.status_code==200 and key not in r.text
        return load_runtime_config(root)
    def generate(path,config):
        OpenAICompatibleApiRunner().run(root,"Synthetic check",runtime_path=path,config=config)
    p,cfg=save(a," "+key+" ","initial")
    stack.callback(forget,root,cfg.openai_compat)
    p,cfg2=save(a.replace("http:","HTTP:")+"/","***","changed")
    assert cfg2.openai_compat.model=="changed" and cfg.openai_compat.credential_ref==cfg2.openai_compat.credential_ref
    resp=c.post("/api/agent/probe",json=body(a,"***","changed"))
    assert resp.status_code==200 and resp.json()["available"]
    generate(p,cfg2)
    n=len(seen)
    for method,endpoint in (("put","options"),("post","probe")):
        r=c.request(method,"/api/agent/"+endpoint,json=body(b,"***","changed"))
        assert r.status_code==422 and r.json()["error_code"]=="ERR_AGENT_CREDENTIAL_MISMATCH"
    assert n==len(seen)
    p,cfg3=save(b,"","anonymous")
    assert c.post("/api/agent/probe",json=body(b,"","anonymous")).status_code==200
    generate(p,cfg3)
    print("port, path, matched synthetic bearer, anonymous",seen)
    assert len(seen)==4 and all(e[2] for e in seen[:2]) and all(e[3] for e in seen[2:])
    leaks=[str(f.relative_to(root)) for f in root.rglob("*") if f.is_file() and key.encode() in f.read_bytes()]
    print("probe response contains bearer value:",key in resp.text,"file hits:",leaks)
    assert key not in resp.text and not leaks, "response or filesystem redaction failed"
