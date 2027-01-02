const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fsSync = require("node:fs");
const fs = require("node:fs/promises");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { test } = require("node:test");

const { Backend, samePath } = require("../dist/backend");
const root = path.resolve(__dirname, "../..");

function canonicalPath(target) {
  const resolved = fsSync.realpathSync.native(target);
  return process.platform === "win32" ? resolved.toLowerCase() : resolved;
}

function windowsShortPath(target) {
  if (process.platform !== "win32") return null;
  try {
    const script = [
      "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8",
      "$fso = New-Object -ComObject Scripting.FileSystemObject",
      "if (Test-Path -LiteralPath $env:PF_SHORT_TARGET -PathType Container) {",
      "  $fso.GetFolder($env:PF_SHORT_TARGET).ShortPath",
      "} else {",
      "  $fso.GetFile($env:PF_SHORT_TARGET).ShortPath",
      "}",
    ].join("; ");
    const value = execFileSync(
      "powershell.exe",
      ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
      { env: { ...process.env, PF_SHORT_TARGET: target }, encoding: "utf8", timeout: 15_000 },
    ).trim();
    return value || null;
  } catch {
    return null;
  }
}

test("samePath validates absolute paths and keeps different link targets distinct", async () => {
  const temporary = await fs.mkdtemp(path.join(os.tmpdir(), "PaperFlow-paths-"));
  try {
    const workspace = path.join(temporary, "Long Workspace Name");
    const outsideA = path.join(temporary, "Outside Target A");
    const outsideB = path.join(temporary, "Outside Target B");
    await fs.mkdir(workspace);
    await fs.mkdir(outsideA);
    await fs.mkdir(outsideB);
    const file = path.join(workspace, "note.txt");
    await fs.writeFile(file, "fixture", "utf8");

    assert.equal(samePath(workspace, workspace), true);
    assert.equal(samePath(workspace, file), false);
    assert.equal(samePath(".", workspace), false);
    assert.equal(samePath("", workspace), false);
    assert.equal(samePath(workspace, ""), false);
    assert.equal(samePath("relative", workspace), false);
    assert.equal(samePath(path.join(temporary, "missing-a"), path.join(temporary, "missing-b")), false);
    assert.equal(samePath(path.join(temporary, "missing-a"), path.join(temporary, "missing-a")), true);

    if (process.platform === "win32") {
      assert.equal(samePath(workspace, workspace.replace(/\\/g, "/")), true);
      assert.equal(samePath(workspace, workspace.toLowerCase()), true);
      const missing = path.join(temporary, "Missing Long Name");
      assert.equal(samePath(missing, missing.toUpperCase()), true);

      const junctionA = path.join(temporary, "junction-a");
      const junctionB = path.join(temporary, "junction-b");
      await fs.symlink(outsideA, junctionA, "junction");
      await fs.symlink(outsideB, junctionB, "junction");
      try {
        assert.equal(samePath(junctionA, outsideA), true);
        assert.equal(samePath(junctionA, outsideB), false);
        assert.equal(samePath(junctionA, junctionB), false);
        assert.equal(samePath(junctionA, workspace), false);
      } finally {
        await fs.rm(junctionA, { recursive: true, force: true });
        await fs.rm(junctionB, { recursive: true, force: true });
      }
    } else {
      // POSIX keeps the existing lexical comparison, so symlinks are not
      // resolved and linkA compares unequal to its target.
      const linkA = path.join(temporary, "link-a");
      const linkB = path.join(temporary, "link-b");
      await fs.symlink(outsideA, linkA, "dir");
      await fs.symlink(outsideB, linkB, "dir");
      assert.equal(samePath(linkA, outsideA), false);
      assert.equal(samePath(linkA, outsideB), false);
      assert.equal(samePath(linkA, linkB), false);
      assert.equal(samePath(linkA, workspace), false);
      assert.equal(samePath(linkA, linkA), true);
    }
  } finally {
    await fs.rm(temporary, { recursive: true, force: true });
  }
});

test("samePath rejects Windows root-relative paths without a drive or UNC prefix", async (t) => {
  if (process.platform !== "win32") {
    t.skip("Windows root-relative paths are Windows-specific");
    return;
  }
  const temporary = await fs.mkdtemp(path.join(os.tmpdir(), "PaperFlow-root-relative-"));
  try {
    const workspace = path.join(temporary, "Workspace");
    await fs.mkdir(workspace);
    const driveStripped = workspace.replace(/^[A-Za-z]:/, "");
    assert.match(driveStripped, /^\\/);
    assert.equal(samePath(driveStripped, workspace), false);
    assert.equal(samePath(workspace, driveStripped), false);
    assert.equal(samePath(driveStripped, driveStripped), false);
    assert.equal(samePath("\\Users\\someone", "C:\\Users\\someone"), false);
    assert.equal(samePath("\\\\?\\C:\\Users\\someone", "C:\\Users\\someone"), false);
    assert.equal(samePath("\\\\.\\pipe\\paperflow", "\\\\.\\pipe\\paperflow"), false);
    assert.equal(samePath(workspace, workspace.toLowerCase()), true);
  } finally {
    await fs.rm(temporary, { recursive: true, force: true });
  }
});

test("samePath expands real Windows 8.3 short names", async (t) => {
  if (process.platform !== "win32") {
    t.skip("Windows 8.3 short names are Windows-specific");
    return;
  }
  const temporary = await fs.mkdtemp(path.join(os.tmpdir(), "PaperFlow-short-paths-"));
  try {
    const workspace = path.join(temporary, "Long Workspace Name");
    await fs.mkdir(workspace);
    const file = path.join(workspace, "Long Note File.txt");
    await fs.writeFile(file, "fixture", "utf8");
    const shortWorkspace = windowsShortPath(workspace);
    const shortFile = windowsShortPath(file);
    if (!shortWorkspace || !shortFile ||
        (shortWorkspace.toLowerCase() === workspace.toLowerCase() &&
         shortFile.toLowerCase() === file.toLowerCase())) {
      t.skip("8.3 short names are unavailable for this temporary volume");
      return;
    }
    assert.notEqual(shortWorkspace.toLowerCase(), workspace.toLowerCase());
    assert.equal(samePath(shortWorkspace, workspace), true);
    assert.equal(samePath(shortFile, file), true);
    assert.equal(samePath(shortFile, path.join(shortWorkspace, "other.txt")), false);
  } finally {
    await fs.rm(temporary, { recursive: true, force: true });
  }
});

test("samePath fails closed when Windows resolution raises a non-not-found error", async (t) => {
  if (process.platform !== "win32") {
    t.skip("Windows path resolution is Windows-specific");
    return;
  }
  const temporary = await fs.mkdtemp(path.join(os.tmpdir(), "PaperFlow-path-errors-"));
  const original = fsSync.realpathSync.native;
  try {
    const workspace = path.join(temporary, "Workspace");
    await fs.mkdir(workspace);
    for (const code of ["EACCES", "EPERM", "EIO"]) {
      fsSync.realpathSync.native = () => {
        const error = new Error(`simulated ${code}`);
        error.code = code;
        throw error;
      };
      assert.equal(samePath(workspace, workspace), false);
    }
    fsSync.realpathSync.native = () => {
      const error = new Error("simulated ENOENT");
      error.code = "ENOENT";
      throw error;
    };
    assert.equal(samePath(workspace, workspace.toLowerCase()), true);
  } finally {
    fsSync.realpathSync.native = original;
    await fs.rm(temporary, { recursive: true, force: true });
  }
});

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
    assert.equal(samePath(health.workspace, workspace), true);
    assert.equal(canonicalPath(health.workspace), canonicalPath(workspace));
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

test("verify rejects health or workspace responses for a different workspace", async () => {
  const workspace = path.join(os.tmpdir(), "PaperFlow-expected-workspace");
  const other = path.join(os.tmpdir(), "PaperFlow-other-workspace");
  let healthWorkspace = other;
  let workspacePath = workspace;
  const server = http.createServer((request, response) => {
    if (request.url === "/api/health") {
      response.setHeader("content-type", "application/json");
      response.end(JSON.stringify({ ok: true, workspace: healthWorkspace }));
    } else if (request.url === "/api/workspace") {
      response.setHeader("content-type", "application/json");
      response.end(JSON.stringify({ ok: true, initialized: true, path: workspacePath }));
    } else {
      response.setHeader("content-type", "text/html");
      response.end("<!doctype html><html></html>");
    }
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  try {
    const address = server.address();
    const backend = Object.create(Backend.prototype);
    backend.origin = `http://127.0.0.1:${address.port}`;
    backend.workspace = workspace;
    await assert.rejects(
      backend.verify(AbortSignal.timeout(5_000)),
      /工作区健康检查失败/,
    );
    healthWorkspace = workspace;
    workspacePath = other;
    await assert.rejects(
      backend.verify(AbortSignal.timeout(5_000)),
      /工作区健康检查失败/,
    );
  } finally {
    await new Promise(resolve => server.close(resolve));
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

test("writing preferences survive relaunch, strip other fields and stay per workspace", async () => {
  const {WritingPreferencesStore} = require("../dist/writing-preferences");
  const userData = await fs.mkdtemp(path.join(os.tmpdir(), "pf-writing-"));
  const workspaceA = path.join(userData, "论文A");
  const workspaceB = path.join(userData, "论文B");
  const prefs = { auto: true, pinned: { runner: "opencode", model: "relay/a/test", effort: "high" } };
  try {
    const storeA = new WritingPreferencesStore(userData, workspaceA);
    assert.deepEqual(storeA.read(), { auto: false });
    assert.equal(storeA.write({ ...prefs, content: "manuscript secret", token: "secret" }), true);
    assert.deepEqual(new WritingPreferencesStore(userData, workspaceA).read(), prefs);

    const dir = path.join(userData, "writing-preferences");
    assert.equal((await fs.readdir(dir)).filter(name => name.endsWith(".json")).length, 1);
    const files = (await fs.readdir(dir)).filter(name => name.endsWith(".json"));
    const raw = await fs.readFile(path.join(dir, files[0]), "utf8");
    assert.deepEqual(JSON.parse(raw), prefs);
    assert.equal(raw.includes("secret"), false);
    assert.equal(files[0].includes("论文A"), false);
    assert.deepEqual((await fs.readdir(dir)).filter(name => name.endsWith(".tmp")), []);

    const storeB = new WritingPreferencesStore(userData, workspaceB);
    assert.deepEqual(storeB.read(), { auto: false });
    assert.equal(storeB.write({ auto: false, pinned: { runner: "codex", model: "m", effort: null } }), true);
    assert.deepEqual(new WritingPreferencesStore(userData, workspaceB).read(),
      { auto: false, pinned: { runner: "codex", model: "m", effort: null } });
    assert.deepEqual(new WritingPreferencesStore(userData, workspaceA).read(), prefs);
    assert.equal((await fs.readdir(dir)).filter(name => name.endsWith(".json")).length, 2);

    assert.equal(storeA.write({ auto: false }), true);
    assert.deepEqual(new WritingPreferencesStore(userData, workspaceA).read(), { auto: false });
    assert.deepEqual(storeB.read(), { auto: false, pinned: { runner: "codex", model: "m", effort: null } });
  } finally {
    await fs.rm(userData, { recursive: true, force: true });
  }
});

test("writing preferences reject malformed, oversized and tampered input without clobbering", async () => {
  const {
    WritingPreferencesStore, MAX_WRITING_PREFERENCES_BYTES, MAX_WRITING_MODEL_LENGTH,
  } = require("../dist/writing-preferences");
  const userData = await fs.mkdtemp(path.join(os.tmpdir(), "pf-writing-bad-"));
  const workspace = path.join(userData, "workspace");
  const prefs = { auto: true, pinned: { runner: "codex", model: "gpt-5", effort: "medium" } };
  try {
    const store = new WritingPreferencesStore(userData, workspace);
    assert.equal(store.write(prefs), true);
    const circular = { auto: true };
    circular.self = circular;
    const invalid = [
      null, undefined, true, "x", [], {}, { auto: "true" },
      { auto: true, pinned: [] },
      { auto: true, pinned: { runner: "unknown", model: "m" } },
      { auto: true, pinned: { runner: "codex", model: 42 } },
      { auto: true, pinned: { runner: "codex", model: "m".repeat(MAX_WRITING_MODEL_LENGTH + 1) } },
      { auto: true, pinned: { runner: "codex", model: "m", effort: "e".repeat(65) } },
      { auto: true, pinned: { runner: "codex", model: "m", effort: 3 } },
      { auto: true, content: "x".repeat(MAX_WRITING_PREFERENCES_BYTES) },
      circular,
    ];
    for (const value of invalid) {
      assert.equal(store.write(value), false);
      assert.deepEqual(store.read(), prefs);
    }
    assert.equal(store.write({ auto: true, pinned: null }), true);
    assert.deepEqual(store.read(), { auto: true });

    const dir = path.join(userData, "writing-preferences");
    const [file] = (await fs.readdir(dir)).filter(name => name.endsWith(".json"));
    await fs.writeFile(path.join(dir, file), "{broken", "utf8");
    assert.deepEqual(store.read(), { auto: false });
    await fs.writeFile(path.join(dir, file), JSON.stringify({ auto: true, pinned: { runner: "codex", model: "m" } }), "utf8");
    assert.deepEqual(store.read(), { auto: true, pinned: { runner: "codex", model: "m" } });
    await fs.writeFile(path.join(dir, file), "x".repeat(MAX_WRITING_PREFERENCES_BYTES + 1), "utf8");
    assert.deepEqual(store.read(), { auto: false });
  } finally {
    await fs.rm(userData, { recursive: true, force: true });
  }
});

test("writing preferences IPC only accepts a bound main frame with matching origin and exact arity", () => {
  const {
    authorizeWritingPreferencesIpc,
    handleWritingPreferencesIpc,
  } = require("../dist/writing-preferences-ipc");
  let reads = 0;
  const writes = [];
  const journal = {
    origin: "http://127.0.0.1:8765",
    preferences: {
      read: () => {
        reads += 1;
        return { auto: true };
      },
      write: (value) => {
        writes.push(value);
        return Boolean(value && value.auto === true);
      },
    },
  };
  const mainFrame = { url: "http://127.0.0.1:8765/workbench?tab=write" };
  const childFrame = { url: "http://127.0.0.1:8765/child" };

  assert.deepEqual(
    authorizeWritingPreferencesIpc(journal, mainFrame, mainFrame, "read", []),
    { allowed: true, operation: "read" },
  );
  assert.deepEqual(
    authorizeWritingPreferencesIpc(journal, mainFrame, mainFrame, "write", [{ auto: true }]),
    { allowed: true, operation: "write", value: { auto: true } },
  );
  assert.deepEqual(handleWritingPreferencesIpc(journal, mainFrame, mainFrame, []), { auto: true });
  assert.equal(handleWritingPreferencesIpc(journal, mainFrame, mainFrame, [{ auto: true }]), true);
  assert.equal(reads, 1);
  assert.deepEqual(writes, [{ auto: true }]);

  // Unregistered senders are rejected before touching the store.
  assert.deepEqual(
    authorizeWritingPreferencesIpc(undefined, mainFrame, mainFrame, "read", []),
    { allowed: false, reason: "unregistered_sender" },
  );
  assert.equal(handleWritingPreferencesIpc(undefined, mainFrame, mainFrame, []), false);

  // Subframes and missing frames are rejected.
  assert.deepEqual(
    authorizeWritingPreferencesIpc(journal, childFrame, mainFrame, "read", []),
    { allowed: false, reason: "not_main_frame" },
  );
  assert.deepEqual(
    authorizeWritingPreferencesIpc(journal, null, mainFrame, "read", []),
    { allowed: false, reason: "not_main_frame" },
  );
  assert.deepEqual(
    authorizeWritingPreferencesIpc(journal, mainFrame, null, "read", []),
    { allowed: false, reason: "not_main_frame" },
  );

  // External origins, lookalike ports, embedded credentials and non-http URLs are rejected.
  for (const url of [
    "http://127.0.0.1:9999/",
    "http://127.0.0.1:87650/",
    "http://127.0.0.1:8765@evil.example/",
    "https://127.0.0.1:8765/",
    "file:///C:/paperflow/web/dist/index.html",
    "http://localhost:8765/",
  ]) {
    const frame = { url };
    assert.deepEqual(
      authorizeWritingPreferencesIpc(journal, frame, frame, "read", []),
      { allowed: false, reason: "origin_mismatch" },
    );
  }

  // Extra or missing arguments are rejected, including explicit write with no value.
  assert.deepEqual(
    authorizeWritingPreferencesIpc(journal, mainFrame, mainFrame, "read", [1]),
    { allowed: false, reason: "invalid_arguments" },
  );
  assert.deepEqual(
    authorizeWritingPreferencesIpc(journal, mainFrame, mainFrame, "write", []),
    { allowed: false, reason: "invalid_arguments" },
  );
  assert.deepEqual(
    authorizeWritingPreferencesIpc(journal, mainFrame, mainFrame, "write", [{}, {}]),
    { allowed: false, reason: "invalid_arguments" },
  );
  assert.deepEqual(
    authorizeWritingPreferencesIpc(journal, mainFrame, mainFrame, "write", [undefined]),
    { allowed: false, reason: "invalid_arguments" },
  );
  assert.equal(handleWritingPreferencesIpc(journal, mainFrame, mainFrame, [{}, {}]), false);
  assert.equal(handleWritingPreferencesIpc(journal, mainFrame, mainFrame, [undefined]), false);
  assert.equal(reads, 1);
  assert.deepEqual(writes, [{ auto: true }]);
});

test("writing preferences reject oversized depth, key counts, cycles and non-plain objects before serialization", async () => {
  const {
    WritingPreferencesStore,
    parseWritingPreferences,
  } = require("../dist/writing-preferences");
  const userData = await fs.mkdtemp(path.join(os.tmpdir(), "pf-writing-shape-"));
  const workspace = path.join(userData, "workspace");
  const base = { auto: true };
  try {
    const store = new WritingPreferencesStore(userData, workspace);
    assert.equal(store.write(base), true);

    const deep = { auto: true };
    let cursor = deep;
    for (let i = 0; i < 40; i += 1) {
      cursor.child = {};
      cursor = cursor.child;
    }
    const manyKeys = { auto: true };
    for (let i = 0; i < 100; i += 1) manyKeys["k" + i] = i;
    const circular = { auto: true };
    circular.self = circular;
    class BoxedPreferences {
      constructor() {
        this.auto = true;
      }
    }
    let getterRan = false;
    const getterBomb = {};
    Object.defineProperty(getterBomb, "auto", {
      enumerable: true,
      get() {
        getterRan = true;
        throw new Error("getter must not run");
      },
    });
    const deepPinned = { runner: "codex", model: "m" };
    let pinnedCursor = deepPinned;
    for (let i = 0; i < 10; i += 1) {
      pinnedCursor.nested = {};
      pinnedCursor = pinnedCursor.nested;
    }
    const invalid = [
      deep,
      manyKeys,
      circular,
      new Date(),
      new Map(),
      new BoxedPreferences(),
      { auto: true, huge: "x".repeat(1024 * 1024) },
      { auto: true, pinned: deepPinned },
      getterBomb,
    ];
    for (const value of invalid) {
      assert.equal(parseWritingPreferences(value), null);
      assert.equal(store.write(value), false);
      assert.deepEqual(store.read(), base);
    }
    assert.equal(getterRan, false);
  } finally {
    await fs.rm(userData, { recursive: true, force: true });
  }
});

test("writing preferences store rejects linked directories, symlinked files and non-regular targets", async (t) => {
  const { WritingPreferencesStore } = require("../dist/writing-preferences");
  const base = await fs.mkdtemp(path.join(os.tmpdir(), "pf-writing-links-"));
  const outside = await fs.mkdtemp(path.join(os.tmpdir(), "pf-writing-outside-"));
  try {
    // 1. writing-preferences is a directory junction/symlink pointing elsewhere.
    const junctionRoot = path.join(base, "junction-root");
    await fs.mkdir(junctionRoot);
    const dirLink = path.join(junctionRoot, "writing-preferences");
    await fs.symlink(outside, dirLink, process.platform === "win32" ? "junction" : "dir");
    const linkedStore = new WritingPreferencesStore(junctionRoot, path.join(junctionRoot, "论文"));
    assert.deepEqual(linkedStore.read(), { auto: false });
    assert.equal(linkedStore.write({ auto: true }), false);
    assert.deepEqual(
      (await fs.readdir(outside)).filter((name) => name.endsWith(".json") || name.endsWith(".tmp")),
      [],
    );
    await fs.rm(dirLink, { recursive: true, force: true });

    // 2. target file is a symlink (skip only when the OS denies symlink creation).
    const fileRoot = path.join(base, "file-link-root");
    const fileDir = path.join(fileRoot, "writing-preferences");
    await fs.mkdir(fileDir, { recursive: true });
    const fileStore = new WritingPreferencesStore(fileRoot, path.join(fileRoot, "论文"));
    assert.equal(fileStore.write({ auto: true }), true);
    const [fileName] = (await fs.readdir(fileDir)).filter((name) => name.endsWith(".json"));
    const targetFile = path.join(fileDir, fileName);
    const outsideFile = path.join(outside, "outside.json");
    await fs.writeFile(outsideFile, JSON.stringify({ auto: true }), "utf8");
    await fs.rm(targetFile);
    let symlinkCreated = false;
    try {
      await fs.symlink(outsideFile, targetFile, "file");
      symlinkCreated = true;
    } catch (failure) {
      if (!["EPERM", "EACCES", "ENOSYS", "UNKNOWN"].includes(failure.code)) throw failure;
      t.diagnostic(`file symlink creation skipped on this account: ${failure.code}`);
    }
    if (symlinkCreated) {
      assert.deepEqual(fileStore.read(), { auto: false });
      assert.equal(fileStore.write({ auto: false }), false);
      assert.equal(JSON.parse(await fs.readFile(outsideFile, "utf8")).auto, true);
    }

    // 3. target path is a directory instead of a regular file.
    const dirTargetRoot = path.join(base, "dir-target-root");
    const dirTargetDir = path.join(dirTargetRoot, "writing-preferences");
    await fs.mkdir(dirTargetDir, { recursive: true });
    const dirTargetStore = new WritingPreferencesStore(dirTargetRoot, path.join(dirTargetRoot, "论文"));
    assert.equal(dirTargetStore.write({ auto: true }), true);
    const [dirTargetName] = (await fs.readdir(dirTargetDir)).filter((name) => name.endsWith(".json"));
    const dirTargetPath = path.join(dirTargetDir, dirTargetName);
    await fs.rm(dirTargetPath);
    await fs.mkdir(dirTargetPath);
    assert.deepEqual(dirTargetStore.read(), { auto: false });
    assert.equal(dirTargetStore.write({ auto: true }), false);

    // 4. writing-preferences itself is a regular file rather than a directory.
    const nonDirRoot = path.join(base, "non-dir-root");
    await fs.mkdir(nonDirRoot);
    const nonDirPath = path.join(nonDirRoot, "writing-preferences");
    await fs.writeFile(nonDirPath, "not a directory", "utf8");
    const nonDirStore = new WritingPreferencesStore(nonDirRoot, path.join(nonDirRoot, "论文"));
    assert.deepEqual(nonDirStore.read(), { auto: false });
    assert.equal(nonDirStore.write({ auto: true }), false);
    assert.equal(await fs.readFile(nonDirPath, "utf8"), "not a directory");
  } finally {
    await fs.rm(base, { recursive: true, force: true });
    await fs.rm(outside, { recursive: true, force: true });
  }
});
