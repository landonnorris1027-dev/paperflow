import { app, BrowserWindow, dialog, ipcMain, Menu, shell } from "electron";
import type { IpcMainInvokeEvent } from "electron";
import { randomUUID } from "node:crypto";
import { appendFile, mkdir, readFile, realpath, rename, writeFile } from "node:fs/promises";
import { dirname, join, resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { pathToFileURL } from "node:url";

import { Backend, samePath } from "./backend";
import { confirmEditorSave, RecoveryStore } from "./recovery";
import { handleWritingPreferencesIpc } from "./writing-preferences-ipc";
import { WritingPreferencesStore } from "./writing-preferences";

const root = app.isPackaged ? process.resourcesPath : resolve(__dirname, "../..");
const bundledRuntime = app.isPackaged ? {
  executable: join(root, "backend", "python.exe"),
  dist: join(root, "web"),
} : undefined;
const selectorUrl = pathToFileURL(join(__dirname, "../ui/index.html")).href;
const preferences = join(app.getPath("userData"), "recent-workspace.txt");
const log = join(app.getPath("userData"), "logs", "desktop.log");
const backends = new Set<Backend>();
let current: BrowserWindow | undefined;
let binding: Backend | undefined;
let pending: Promise<void> | undefined;
let retryPath: string | undefined;
let error = "";
let quitting = false;
let exited = false;
let waitForJobs: AbortController | undefined;
let papilotWindow: BrowserWindow | undefined;
let papilotOpening: Promise<unknown> | undefined;

function state() {
  return { busy: Boolean(pending), error, log, retry: Boolean(retryPath && error) };
}

function updateSelector(): void {
  if (current?.webContents.getURL() === selectorUrl) {
    current.webContents.send("desktop:state", state());
  }
}

async function record(message: string): Promise<void> {
  await appendFile(log, `${new Date().toISOString()} ${message}\n`, { encoding: "utf8" });
}

function report(message: string): void {
  void record(message).catch((failure) => console.error(failure));
}

const journals = new WeakMap<Electron.WebContents, {
  origin: string;
  store: RecoveryStore;
  preferences: WritingPreferencesStore;
}>();

async function saveBeforeLeaving(): Promise<boolean> {
  const active = current;
  const service = binding;
  if (!active || !service) return true;
  if (active.isDestroyed() || active.webContents.isCrashed()) return true;
  // Freeze input across both the flush and the subsequent backend drain.
  active.setEnabled(false);
  const token = randomUUID();
  const saved = await confirmEditorSave(finish => {
    const reply = (event: Electron.IpcMainEvent, nonce: unknown, ok: unknown) => {
      if (nonce !== token || active.isDestroyed() || event.sender !== active.webContents ||
          !event.senderFrame || event.senderFrame !== event.sender.mainFrame ||
          !event.senderFrame.url.startsWith(service.origin + "/")) return;
      finish(ok === true);
    };
    active.webContents.send("paperflow:save", token);
    ipcMain.on("paperflow:saved", reply);
    return () => ipcMain.removeListener("paperflow:saved", reply);
  });
  if (!saved && !active.isDestroyed()) {
    active.setEnabled(true);
    await dialog.showMessageBox(active, {
      type:"warning", message:"尚未确认正文已保存，请先处理保存错误或版本冲突。",
      buttons:["返回文稿"],
    });
  }
  return saved && current === active && binding === service;
}

function makeWindow(origin?: string, papilot = false): BrowserWindow {
  const window = new BrowserWindow({
    ...(current?.getBounds() ?? { width: 1260, height: 840 }),
    minWidth: 760,
    minHeight: 550,
    show: false,
    autoHideMenuBar: false,
    backgroundColor: "#f3f5f8",
    title: "PaperFlow",
    webPreferences: {
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      webSecurity: true,
      ...(papilot ? { partition: "paperflow-papilot-" + randomUUID() }
        : { preload: join(__dirname, origin ? "workbench-preload.js" : "preload.js") }),
    },
  });
  const allowed = (url: string) => {
    if (!origin) return url === selectorUrl;
    try {
      const parsed = new URL(url);
      return parsed.protocol === "http:" && parsed.origin === origin;
    } catch {
      return false;
    }
  };
  window.webContents.on("will-frame-navigate", (event) => {
    if (!event.isMainFrame || !allowed(event.url)) event.preventDefault();
  });
  window.webContents.on("will-redirect", (event) => {
    if (!event.isMainFrame || !allowed(event.url)) event.preventDefault();
  });
  window.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  window.webContents.session.setPermissionRequestHandler((_contents, _permission, callback) => {
    callback(false);
  });
  window.webContents.session.setPermissionCheckHandler(() => false);
  window.on("close", (event) => {
    if (window === current && !exited) {
      event.preventDefault();
      app.quit();
    }
  });
  return window;
}

function destroyPapilotWindow(): void {
  const window = papilotWindow;
  papilotWindow = undefined;
  window?.destroy();
}

async function openPapilot(service: Backend, migrationId: string) {
  const session = await service.openPapilot(migrationId);
  if (binding !== service || quitting) {
    await service.closePapilot();
    throw new Error("工作区已切换或退出。");
  }
  if (papilotWindow?.webContents.getURL().startsWith(session.origin + "/")) {
    if (papilotWindow.isMinimized()) papilotWindow.restore();
    papilotWindow.focus();
    return { main: session.main, version: session.version };
  }
  destroyPapilotWindow();
  const window = makeWindow(session.origin, true);
  papilotWindow = window;
  window.on("closed", () => {
    if (papilotWindow !== window) return;
    papilotWindow = undefined;
    void service.closePapilot().catch((failure) => report(String(failure)));
  });
  try {
    await window.loadURL(session.origin);
    window.show();
  } catch (failure) {
    destroyPapilotWindow();
    await service.closePapilot();
    throw failure;
  }
  return { main: session.main, version: session.version };
}

async function showSelector(): Promise<void> {
  if (quitting) return;
  const previous = current;
  const selector = makeWindow();
  current = selector;
  await selector.loadURL(selectorUrl);
  if (quitting) {
    selector.destroy();
    return;
  }
  selector.show();
  previous?.destroy();
  updateSelector();
}

async function waitUntilIdle(service: Backend, operation: "切换" | "退出"): Promise<boolean> {
  let count = await service.pause();
  if (!count) return true;
  const answer = await dialog.showMessageBox(current!, {
    type: "question",
    title: `等待后台作业后${operation}`,
    message: `当前工作区还有 ${count} 个作业。`,
    detail: `可以等待作业结束，或取消${operation}并继续使用当前工作区。`,
    buttons: ["等待作业", `取消${operation}`],
    defaultId: 0,
    cancelId: 1,
    noLink: true,
  });
  if (answer.response !== 0) return false;

  const controller = new AbortController();
  waitForJobs = controller;
  try {
    while (count) {
      await delay(350, null, { signal: controller.signal });
      count = await service.pause();
    }
  } catch (failure) {
    if (controller.signal.aborted) return false;
    throw failure;
  } finally {
    waitForJobs = undefined;
  }
  if (controller.signal.aborted) return false;
  const confirm = await dialog.showMessageBox(current!, {
    type: "info",
    title: "后台作业已完成",
    message: `可以${operation}工作区，也可以留在当前窗口查看作业结果。`,
    buttons: [`继续${operation}`, "留在当前窗口"],
    defaultId: 1,
    cancelId: 1,
    noLink: true,
  });
  return confirm.response === 0;
}

async function activate(path: string): Promise<void> {
  let stage = "读取目录";
  let candidate: Backend | undefined;
  let nextWindow: BrowserWindow | undefined;
  let paused: Backend | undefined;
  retryPath = path;
  try {
    const workspace = await realpath(path);
    if (binding && samePath(binding.workspace, workspace)) {
      current?.focus();
      return;
    }

    stage = "启动后端";
    const start = async (initialize: boolean, signal: AbortSignal) => {
      candidate = new Backend(workspace, root, log, initialize, bundledRuntime);
      backends.add(candidate);
      const owned = candidate;
      candidate.onExit(() => backends.delete(owned));
      return candidate.start(signal);
    };

    let deadline = AbortSignal.timeout(30_000);
    if (await start(false, deadline) === "uninitialized") {
      await candidate?.stop();
      candidate = undefined;
      if (quitting) return;
      const { response } = await dialog.showMessageBox(current!, {
        type: "question",
        title: "初始化 PaperFlow 工作区",
        message: "在此目录创建 PaperFlow 工作区？",
        detail: workspace,
        buttons: ["初始化", "取消"],
        defaultId: 1,
        cancelId: 1,
        noLink: true,
      });
      if (response !== 0 || quitting) return;
      stage = "初始化工作区";
      deadline = AbortSignal.timeout(30_000);
      if (await start(true, deadline) !== "ready") throw new Error("初始化后未能读取数据库。");
    }
    if (!candidate || quitting) return;
    const service = candidate;
    stage = "核对工作区及生产页面";
    await service.verify(deadline);
    stage = "加载桌面窗口";
    nextWindow = makeWindow(service.origin);
    journals.set(nextWindow.webContents, {
      origin:service.origin,
      store:new RecoveryStore(app.getPath("userData"), service.workspace),
      preferences:new WritingPreferencesStore(app.getPath("userData"), service.workspace),
    });
    const stagingWindow = nextWindow;
    const cancelLoad = () => {
      if (!stagingWindow.isDestroyed()) stagingWindow.destroy();
    };
    deadline.throwIfAborted();
    deadline.addEventListener("abort", cancelLoad, { once: true });
    try {
      await nextWindow.loadURL(service.origin);
      deadline.throwIfAborted();
    } catch (failure) {
      deadline.throwIfAborted();
      throw failure;
    } finally {
      deadline.removeEventListener("abort", cancelLoad);
    }

    stage = "确认当前文稿已保存";
    if (!await saveBeforeLeaving()) return;
    stage = "等待当前工作区作业";
    if (binding?.alive) {
      paused = binding;
      if (!await waitUntilIdle(paused, "切换")) return;
    }
    stage = "切换窗口";
    if (!service.alive) throw new Error("候选后端在切换前退出。");
    if (quitting) return;

    const previous = current;
    const old = binding;
    if (previous?.isMaximized()) nextWindow.maximize();
    current = nextWindow;
    binding = service;
    nextWindow = undefined;
    candidate = undefined;
    paused = undefined;
    current.show();
    current.focus();
    previous?.destroy();
    destroyPapilotWindow();
    service.onExit(() => {
      if (binding !== service || quitting) return;
      destroyPapilotWindow();
      binding = undefined;
      retryPath = service.workspace;
      error = "运行后端：服务已退出。请重试或选择其他工作区。";
      report(error);
      void showSelector().catch(fatal);
    });

    report(`Opened ${service.workspace} at ${service.origin}`);
    const temporary = preferences + ".new";
    try {
      await writeFile(temporary, service.workspace, "utf8");
      await rename(temporary, preferences);
    } catch (failure) {
      report(`Could not save recent workspace: ${String(failure)}`);
    }
    await old?.stop();
  } catch (failure) {
    const timedOut = failure instanceof Error && failure.name === "TimeoutError";
    error = `${stage}：${timedOut ? "准备工作区超过 30 秒。" : String(failure)}`;
    report(error);
    if (nextWindow && !nextWindow.isDestroyed()) nextWindow.destroy();
    nextWindow = undefined;
    await candidate?.stop(false);
    candidate = undefined;
    if (paused?.alive) {
      await paused.resume().catch((failure) => report(String(failure)));
    }
    paused = undefined;
    if (binding && !quitting) {
      current?.setEnabled(true);
      const { response } = await dialog.showMessageBox(current!, {
        type: "error",
        title: "无法切换工作区",
        message: error,
        detail: `日志位于 ${log}`,
        buttons: ["返回当前工作区", "重试"],
        defaultId: 0,
        cancelId: 0,
        noLink: true,
      });
      if (response === 1 && !quitting) {
        const failedOperation = pending;
        void failedOperation?.then(() => open(path));
      }
    }
  } finally {
    if (nextWindow && !nextWindow.isDestroyed()) nextWindow.destroy();
    if (paused?.alive) await paused.resume().catch((failure) => report(String(failure)));
    if (current && !current.isDestroyed()) current.setEnabled(true);
    await candidate?.stop(false);
  }
}

function open(path?: string): void {
  if (pending || papilotOpening || quitting || !current) return;
  error = "";
  retryPath = undefined;
  pending = (async () => {
    try {
      const selected = path ?? (await dialog.showOpenDialog(current!, {
        title: "选择论文工作区",
        defaultPath: binding?.workspace,
        properties: ["openDirectory", "dontAddToRecent"],
      })).filePaths[0];
      if (selected && !quitting) await activate(selected);
    } catch (failure) {
      error = `选择目录：${String(failure)}`;
      report(error);
    }
  })().finally(() => {
    pending = undefined;
    updateSelector();
  });
  updateSelector();
}

function handler(action: () => unknown) {
  return (event: IpcMainInvokeEvent, ...args: unknown[]) => {
    const frame = event.senderFrame;
    if (!current || event.sender !== current.webContents ||
        !frame || frame !== event.sender.mainFrame || frame.url !== selectorUrl ||
        args.length !== 0) {
      throw new Error("Desktop IPC request denied.");
    }
    return action();
  };
}

function fatal(failure: unknown): void {
  report(String(failure));
  dialog.showErrorBox("PaperFlow 启动失败", `${String(failure)}\n${log}`);
  app.quit();
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (current?.isMinimized()) current.restore();
    current?.focus();
  });

  app.on("before-quit", (event) => {
    if (exited) return;
    event.preventDefault();
    if (quitting) return;
    quitting = true;
    waitForJobs?.abort();
    void (async () => {
      try {
        // Abort candidate preparation before waiting on current workbench jobs.
        await Promise.all([...backends].filter((service) => service !== binding)
          .map((service) => service.stop(false)));
        await pending;
        await papilotOpening?.catch(() => {});
        if (!await saveBeforeLeaving()) {
          quitting = false;
          return;
        }
        if (binding?.alive && !await waitUntilIdle(binding, "退出")) {
          current?.setEnabled(true);
          await binding.resume();
          quitting = false;
          return;
        }
        await Promise.all([...backends].map((service) => service.stop()));
        destroyPapilotWindow();
      } catch (failure) {
        report(String(failure));
        if (binding?.alive) {
          await binding.resume().catch(() => {});
          current?.setEnabled(true);
          quitting = false;
          return;
        }
        await Promise.allSettled([...backends].map((service) => service.stop(false)));
      }
      exited = true;
      app.quit();
    })();
  });

  void app.whenReady().then(async () => {
    await mkdir(dirname(log), { recursive: true });
    await record("Desktop started");
    ipcMain.on("paperflow:drafts", (event, ...args: unknown[]) => {
      const journal = journals.get(event.sender);
      const frame = event.senderFrame;
      try {
        if (!journal || !frame || frame !== event.sender.mainFrame ||
            !frame.url.startsWith(journal.origin + "/")) {
          event.returnValue = false;
          return;
        }
        event.returnValue = args.length === 0 ? journal.store.list()
          : args.length === 2 && journal.store.update(args[0], args[1]);
      } catch {
        event.returnValue = false;
      }
    });
    ipcMain.on("paperflow:writing-preferences", (event, ...args: unknown[]) => {
      const journal = journals.get(event.sender);
      try {
        event.returnValue = handleWritingPreferencesIpc(
          journal,
          event.senderFrame,
          event.sender.mainFrame,
          args,
        );
      } catch {
        event.returnValue = false;
      }
    });
    ipcMain.handle("desktop:state", handler(state));
    ipcMain.handle("desktop:choose", handler(() => open()));
    ipcMain.handle("desktop:retry", handler(() => {
      if (retryPath) open(retryPath);
    }));
    ipcMain.handle("desktop:log", handler(() => shell.showItemInFolder(log)));
    ipcMain.handle("paperflow:choose-workspace", (event, ...args: unknown[]) => {
      const service = binding;
      const frame = event.senderFrame;
      if (!service || !current || event.sender !== current.webContents ||
          !frame || frame !== event.sender.mainFrame ||
          !frame.url.startsWith(service.origin + "/") || args.length) {
        throw new Error("PaperFlow 桌面请求被拒绝。");
      }
      if (pending || papilotOpening || quitting) {
        throw new Error("请等待当前桌面操作完成。");
      }
      open();
      return true;
    });
    ipcMain.handle("paperflow:papilot-open", async (event, migrationId: unknown, ...extra: unknown[]) => {
      const service = binding;
      const frame = event.senderFrame;
      if (!service || !current || event.sender !== current.webContents ||
          !frame || frame !== event.sender.mainFrame || !frame.url.startsWith(service.origin + "/") ||
          typeof migrationId !== "string" || extra.length ||
          !/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(migrationId)) {
        throw new Error("Papilot 桌面请求被拒绝。");
      }
      if (pending || papilotOpening || quitting) throw new Error("请等待当前桌面操作完成。");
      const operation = openPapilot(service, migrationId);
      papilotOpening = operation;
      try { return await operation; }
      finally { papilotOpening = undefined; }
    });
    Menu.setApplicationMenu(Menu.buildFromTemplate([
      {
        label: "工作区",
        submenu: [
          { label: "打开或切换工作区…", accelerator: "CmdOrCtrl+O", click: () => open() },
          { label: "取消等待作业", click: () => waitForJobs?.abort() },
          { label: "查看诊断日志位置", click: () => shell.showItemInFolder(log) },
          { type: "separator" },
          { label: "退出 PaperFlow", accelerator: "Alt+F4", click: () => app.quit() },
        ],
      },
      { role: "editMenu", label: "编辑" },
    ]));
    await showSelector();
    try {
      const saved = await readFile(preferences, "utf8");
      if (saved) {
        open(saved);
        return;
      }
    } catch (failure) {
      if ((failure as NodeJS.ErrnoException).code !== "ENOENT") report(String(failure));
    }
    open();
  }).catch(fatal);
}
