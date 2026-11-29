import { spawn, type ChildProcess } from "node:child_process";
import { randomUUID } from "node:crypto";
import { closeSync, openSync } from "node:fs";
import { join, normalize } from "node:path";
import { createInterface } from "node:readline";
import type { Writable } from "node:stream";
import { setTimeout as delay } from "node:timers/promises";

type Frame = {
  event: string;
  id?: string;
  workspace?: string;
  port?: number;
  pid?: number;
  active?: number;
  request?: string;
  message?: string;
};

export function samePath(first: string, second: string): boolean {
  const key = (path: string) => {
    const value = normalize(path);
    return process.platform === "win32" ? value.toLowerCase() : value;
  };
  return key(first) === key(second);
}

export class Backend {
  private readonly id = randomUUID();
  private readonly child: ChildProcess;
  private readonly stdin: Writable;
  private readonly lines;
  private readonly closed: Promise<void>;
  private pending?: {
    request?: string;
    resolve: (frame: Frame) => void;
    reject: (error: Error) => void;
  };
  private stopPromise?: Promise<void>;
  alive = true;
  origin = "";

  constructor(readonly workspace: string, root: string, log: string, initialize: boolean) {
    const python = process.platform === "win32"
      ? join(root, ".venv", "Scripts", "python.exe")
      : join(root, ".venv", "bin", "python");
    const args = [
      "-m", "paperflow.cli", "web", "serve", "--workspace", workspace,
      "--desktop-session", this.id,
    ];
    if (initialize) args.push("--desktop-init");

    const fd = openSync(log, "a");
    try {
      this.child = spawn(python, args, {
        cwd: root,
        env: { ...process.env, PYTHONIOENCODING: "utf-8" },
        stdio: ["pipe", "pipe", fd],
        windowsHide: true,
      });
    } finally {
      closeSync(fd);
    }
    const { stdin, stdout } = this.child;
    if (!stdin || !stdout) throw new Error("无法打开后端控制管道。");
    this.stdin = stdin;
    stdin.on("error", (error) => this.pending?.reject(error));
    this.lines = createInterface({ input: stdout });
    this.lines.on("line", (line) => {
      try {
        const frame: Frame = JSON.parse(line);
        const pending = this.pending;
        if (pending && pending.request === frame.request) pending.resolve(frame);
      } catch {
        this.pending?.reject(new Error("后端返回了无效的启动协议消息。"));
      }
    });
    this.child.on("error", (error) => this.pending?.reject(error));
    this.closed = new Promise((resolve) => {
      this.child.once("close", (code, signal) => {
        this.alive = false;
        this.pending?.reject(new Error(`后端提前退出（${signal ?? code ?? "启动失败"}）。`));
        resolve();
      });
    });
  }

  async start(signal: AbortSignal): Promise<"ready" | "uninitialized"> {
    const frame = await this.read(signal);
    if (frame.id !== this.id) throw new Error("启动标识不匹配。");
    if (frame.event === "error") throw new Error(frame.message ?? "后端启动失败。");
    if (!frame.workspace || !samePath(frame.workspace, this.workspace)) {
      throw new Error("后端绑定的目录与所选工作区不一致。");
    }
    if (frame.event === "uninitialized") return "uninitialized";
    if (frame.event !== "ready" || !frame.port || !Number.isInteger(frame.port) ||
        frame.port < 1 || frame.port > 65535 || !Number.isSafeInteger(frame.pid)) {
      throw new Error("后端未返回有效的监听信息。");
    }
    this.origin = `http://127.0.0.1:${frame.port}`;
    return "ready";
  }

  async verify(signal: AbortSignal): Promise<void> {
    const get = async (path: string) => {
      const result = await fetch(this.origin + path, { signal, redirect: "error" });
      if (!result.ok) throw new Error(`读取 ${path} 失败（HTTP ${result.status}）。`);
      return result;
    };
    const [health, workspace, entry] = await Promise.all([
      get("/api/health").then((reply) => reply.json()),
      get("/api/workspace").then((reply) => reply.json()),
      get("/").then((reply) => reply.text()),
    ]);
    if (health.ok !== true || typeof health.workspace !== "string" ||
        !samePath(health.workspace, this.workspace) ||
        workspace.ok !== true || workspace.initialized !== true ||
        typeof workspace.path !== "string" || !samePath(workspace.path, this.workspace)) {
      throw new Error("工作区健康检查失败或数据库不可用。");
    }
    const script = entry.match(/<script\b[^>]*\btype="module"[^>]*\bsrc="(\/assets\/[^"]+\.js)"/);
    if (!script) throw new Error("生产页面入口缺失，请在 web/ 中运行 npm run build。");
    const styles = entry.matchAll(/<link\b[^>]*\brel="stylesheet"[^>]*\bhref="(\/assets\/[^"]+\.css)"/g);
    const verifyAsset = async (path: string, mediaType: string) => {
      const asset = await get(path);
      await asset.body?.cancel();
      if (!asset.headers.get("content-type")?.includes(mediaType)) {
        throw new Error(`生产页面资源不可用：${path}`);
      }
    };
    await Promise.all([
      verifyAsset(script[1], "javascript"),
      ...Array.from(styles, (style) => verifyAsset(style[1], "text/css")),
    ]);
  }

  async pause(): Promise<number> {
    const response = await this.read(AbortSignal.timeout(5_000), "pause");
    if (response.event !== "paused" || typeof response.active !== "number") {
      throw new Error("无法读取后台作业状态。");
    }
    return response.active;
  }

  async resume(): Promise<void> {
    const response = await this.read(AbortSignal.timeout(5_000), "resume");
    if (response.event !== "resumed") throw new Error("无法恢复后台作业提交。");
  }

  stop(graceful = true): Promise<void> {
    if (this.stopPromise) return this.stopPromise;
    this.stopPromise = (async () => {
      if (!this.alive) return;
      if (graceful && this.stdin.writable) this.stdin.write("stop\n");
      const timeout = new AbortController();
      try {
        if (graceful) await Promise.race([this.closed, delay(5_000, null, { signal: timeout.signal })]);
      } finally {
        timeout.abort();
      }
      if (!this.alive) return;
      this.stdin.destroy();
      const cleanup = new AbortController();
      try {
        await Promise.race([this.closed, delay(2_000, null, { signal: cleanup.signal })]);
      } finally {
        cleanup.abort();
      }
      if (this.alive) {
        this.child.kill();
        await this.closed;
      }
    })();
    return this.stopPromise;
  }

  onExit(callback: () => void): void {
    void this.closed.then(callback);
  }

  private async read(signal: AbortSignal, command?: string): Promise<Frame> {
    signal.throwIfAborted();
    if (!this.alive || this.pending) throw new Error("后端暂时无法接收指令。");
    let abort: () => void = () => {};
    try {
      return await new Promise<Frame>((resolve, reject) => {
        abort = () => reject(signal.reason);
        signal.addEventListener("abort", abort, { once: true });
        const request = command ? randomUUID() : undefined;
        this.pending = { request, resolve, reject };
        if (command) this.stdin.write(`${command} ${request}\n`);
      });
    } finally {
      signal.removeEventListener("abort", abort);
      this.pending = undefined;
    }
  }
}
