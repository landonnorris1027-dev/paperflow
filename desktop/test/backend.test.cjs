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
