"""Independent observation of a controlled CLI using the same auto and explicit paths."""
import os
import sys
import json
from pathlib import Path
from tempfile import TemporaryDirectory
sys.path.insert(0, str(Path.cwd() / "tests"))
from test_m4_runners_tasks import _setup_v2_workspace, _write_fake_cli_bin, _wait_for_terminal
from fastapi.testclient import TestClient
from paperflow.api.app import create_app

with TemporaryDirectory(prefix="pf-review-") as tmp:
    root = Path(tmp)
    os.environ["LOCALAPPDATA"] = str(root/"profile")
    os.environ["CODEX_HOME"] = str(root/"isolated")
    os.environ["PAPERFLOW_OFFLINE"] = "1"
    dump = root/"input"
    program = _write_fake_cli_bin(root/"bin", "codex", version_text="codex 1.0", prompt_dump=dump)
    os.environ["PATH"] = str(program.parent) + os.pathsep + os.environ["PATH"]
    results = []
    for mode in ["auto", "manual"]:
        ws = root / mode
        ws.mkdir()
        _setup_v2_workspace(ws)
        with TestClient(create_app(ws), base_url="http://127.0.0.1") as c:
            api = "/api/agent/options"
            cfg = {"runner":"codex","model":"synthetic","executable":str(program) if mode=="manual" else None}
            saved = c.put(api,json=cfg)
            assert saved.is_success, saved.status_code
            body = {"runner":"codex","skill":"polish","instruction":"Controlled test","scope":{"section_id":"sec-method"}}
            pre = c.post("/api/tasks/preview", json=body).json()
            assert Path(pre["receiver"]) == program and pre["mode"]=="exec"
            sent = c.post("/api/tasks", json={**body,"preview_sha256":pre["preview_sha256"]})
            assert sent.status_code==202, sent.status_code
            task = _wait_for_terminal(c,sent.json()["task"]["task_id"],timeout=30)
            same = dump.read_text(encoding="utf-8")==pre["prompt"]
            dump.unlink()
            opt = c.get(api+"?runner=codex&refresh=true").json()["runners"][0]
            assert Path(opt["executable"]) == program
            results.append(dict(mode=mode,status=task["status"],same_receiver=True,same_message=same,
                                chosen=opt["selected_model"],last_call=opt["last_call"],text=opt["capabilities"]["text"]))
            print(json.dumps(results[-1]), flush=True)
    assert all(r["status"]=="succeeded" and r["same_message"] and r["last_call"] and r["last_call"]["status"]=="succeeded" for r in results)
