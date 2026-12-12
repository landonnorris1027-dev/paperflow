const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { test } = require("node:test");

const { Backend } = require("../dist/backend");
const root = path.resolve(__dirname, "../..");

test("the desktop initializes only after confirmation and owns its listener", async () => {
  const temporary = await fs.mkdtemp(path.join(os.tmpdir(), "PaperFlow-desktop-"));
  const workspace = path.join(temporary, "论文 测试");
  const log = path.join(temporary, "desktop.log");
  await fs.mkdir(workspace);
  let backend;
  try {
    backend = new Backend(workspace, root, log, false);
    assert.equal(await backend.start(AbortSignal.timeout(30_000)), "uninitialized");
    await assert.rejects(fs.access(path.join(workspace, ".paperflow")), { code: "ENOENT" });
    await backend.stop();

    backend = new Backend(workspace, root, log, true);
    const startup = AbortSignal.timeout(30_000);
    assert.equal(await backend.start(startup), "ready");
    await backend.verify(startup);
    assert.equal(await backend.pause(), 0);
    await backend.resume();
    const health = await fetch(backend.origin + "/api/health").then(response => response.json());
    assert.equal(health.workspace, workspace);
    await backend.stop();
    await assert.rejects(fetch(backend.origin + "/api/health", {
      signal: AbortSignal.timeout(3_000),
    }));
  } finally {
    try {
      await backend?.stop(false);
    } finally {
      await fs.rm(temporary, { recursive: true, force: true });
    }
  }
});


test("drafts survive relaunch and are isolated by canonical workspace", async () => {
  const {RecoveryStore} = require("../dist/recovery");
  const dir = await fs.mkdtemp(path.join(os.tmpdir(),"pf-drafts-"));
  const id = require("node:crypto").randomUUID();
  const raw = JSON.stringify({draft_id:id,content:"unsaved"});
  try {
    const first = new RecoveryStore(dir,"A");
    assert.equal(first.update(id,raw), true);
    assert.deepEqual(new RecoveryStore(dir,"A").list(), [raw]);
    assert.deepEqual(new RecoveryStore(dir,"B").list(), []);
    assert.equal(first.update("../unsafe",raw),false);
    assert.equal(first.update(id,null),true);
    assert.deepEqual(first.list(), []);
  } finally {
    await fs.rm(dir, {recursive:true, force:true});
  }
});

test("desktop waits for editor ACK, fails closed and detaches on timeout", async () => {
  const {confirmEditorSave} = require("../dist/recovery");
  let detached = 0;
  for (const answer of [true,false,undefined]) {
    const ok = await confirmEditorSave(done => {
      if (answer !== undefined) queueMicrotask(()=>done(answer));
      return () => { detached++; };
    },50);
    assert.equal(ok,answer === true);
  }
  assert.equal(detached,3);
});
