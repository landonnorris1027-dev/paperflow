import type { ReactNode } from "react";

import type { WorkspaceSnapshot } from "../api/types";
import {
  Badge,
  shortHash,
  toneForBaseline,
  toneForDatabase,
} from "./Badge";

const BASELINE_LABELS: Record<string, string> = {
  match: "匹配",
  mismatch: "不匹配",
  missing: "未批准",
  unavailable: "无法判定",
};

const DATABASE_LABELS: Record<string, string> = {
  ok: "正常",
  missing: "未初始化",
  error: "错误",
};

function Field({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-baseline justify-between gap-3 text-xs">
      <span className="shrink-0 text-muted">{label}</span>
      <span className="truncate font-mono text-fg/90" title={value}>
        {value}
      </span>
    </div>
  );
}

function Panel({
  title,
  badge,
  children,
}: {
  title: string;
  badge: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="rounded-md border border-line bg-surface p-4">
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 className="text-[11px] font-semibold uppercase tracking-[0.16em] text-muted">
          {title}
        </h2>
        {badge}
      </div>
      <div className="space-y-1.5">{children}</div>
    </div>
  );
}

export function StatusStrip({ workspace }: { workspace: WorkspaceSnapshot }) {
  const database = workspace.database;
  const outline = workspace.outline;
  const baseline = outline.baseline;
  const databaseLabel = DATABASE_LABELS[database.status] ?? database.status;

  return (
    <section aria-label="工作区状态" className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
      <Panel
        title="SQLite 工作区"
        badge={<Badge tone={toneForDatabase(database.status)}>{databaseLabel}</Badge>}
      >
        <Field label="数据库" value={database.path} />
        <Field
          label="Schema"
          value={database.schema_version ? `v${database.schema_version}` : "—"}
        />
        <Field
          label="日志模式"
          value={database.journal_mode ? database.journal_mode.toUpperCase() : "—"}
        />
        <Field label="完整性" value={database.integrity ?? "—"} />
      </Panel>

      <Panel
        title="Outline 与草稿"
        badge={
          <Badge tone={outline.status === "ok" ? "ok" : outline.status === "error" ? "error" : "warn"}>
            {outline.status === "ok" ? "已加载" : outline.status === "missing" ? "缺失" : "解析失败"}
          </Badge>
        }
      >
        <Field label="Outline" value={outline.path} />
        <Field label="草稿" value={outline.draft_file ?? "—"} />
        <Field label="槽位" value={String(outline.slot_count)} />
        <Field
          label="Embedding"
          value={
            database.embedding_model
              ? `${database.embedding_model} · ${database.embedding_dim ?? "?"}d`
              : "未记录"
          }
        />
      </Panel>

      <Panel
        title="保护区基线"
        badge={<Badge tone={toneForBaseline(baseline.status)}>{BASELINE_LABELS[baseline.status] ?? baseline.status}</Badge>}
      >
        <Field label="基线文件" value={baseline.path || "—"} />
        <Field label="当前哈希" value={shortHash(baseline.protected_text_sha256)} />
        <Field
          label="已批准哈希"
          value={shortHash(baseline.approved_protected_text_sha256)}
        />
        <p className="pt-1 text-xs leading-5 text-muted">
          {baseline.reason || "围栏外文本由人类基线锁定。"}
        </p>
      </Panel>

      <Panel title="运行边界" badge={<Badge tone="accent">本地</Badge>}>
        <Field label="监听" value="127.0.0.1" />
        <Field label="模型" value="不启动 embedding" />
        <Field label="写操作" value="仅显式批准基线" />
        <Field label="编译校验" value="E1 · 只读" />
      </Panel>
    </section>
  );
}
