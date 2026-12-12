import { createHash, randomUUID } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";

// Localhost ports change when the Python service restarts. Never derive the
// recovery directory from the current port or a renderer-supplied path.
export class RecoveryStore {
  private readonly dir: string;
  constructor(userData: string, workspace: string) {
    const scope = createHash("sha256").update(workspace).digest("hex");
    this.dir = join(userData, "recovery", scope);
  }

  list(): string[] {
    if (!existsSync(this.dir)) return [];
    return readdirSync(this.dir)
      .filter(name => /^[0-9a-f-]{36}\.json$/.test(name))
      .map(name => readFileSync(join(this.dir, name), "utf8"));
  }

  update(id: unknown, value: unknown): boolean {
    if (typeof id !== "string" || !/^[0-9a-f-]{36}$/.test(id)) return false;
    const path = join(this.dir, id + ".json");
    if (value === null) {
      rmSync(path, { force:true });
      return true;
    }
    if (typeof value !== "string" || value.length > 16 * 1024 * 1024 ||
        JSON.parse(value)?.draft_id !== id) return false;
    mkdirSync(this.dir, {recursive:true});
    const temp = join(this.dir, randomUUID() + ".tmp");
    try {
      writeFileSync(temp, value, {encoding:"utf8", flag:"wx", flush:true});
      renameSync(temp, path);
      return true;
    } finally {
      rmSync(temp, {force:true});
    }
  }
}

export async function confirmEditorSave(
  send: (finish: (saved: boolean) => void) => () => void,
  timeout = 18000,
): Promise<boolean> {
  let detach: (() => void) | undefined;
  let timer: NodeJS.Timeout | undefined;
  try {
    return await new Promise<boolean>(resolve => {
      timer = setTimeout(() => resolve(false), timeout);
      detach = send(saved => resolve(saved === true));
    });
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
    detach?.();
  }
}
