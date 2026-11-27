import { useEffect, useState } from "react";

import { api, toApiError, type ApiError } from "./api/client";
import type { AssetsSnapshot, ExperimentAsset } from "./api/types";
import { ErrorBanner } from "./components/Feedback";

const panel = "rounded-md border border-line bg-surface p-5";
const button = "rounded-sm border border-line-strong px-3 py-2 text-sm hover:bg-surface-raised disabled:opacity-50";
const field = "rounded-sm border border-line-strong bg-canvas px-3 py-2 text-sm";

function Digests({ path, locked, current }: { path: string; locked: string; current?: string }) {
  return (
    <dl className="mt-3 space-y-2 break-all text-xs">
      <div><dt className="text-muted">清单路径</dt><dd className="font-mono">{path}</dd></div>
      <div><dt className="text-muted">已锁定 SHA-256</dt><dd className="font-mono">{locked}</dd></div>
      {current ? (
        <div><dt className="text-muted">磁盘 SHA-256</dt><dd className="font-mono">{current}</dd></div>
      ) : null}
    </dl>
  );
}

function AssetCard({ asset, onOpen, busy }: {
  asset: ExperimentAsset; onOpen: (assetId: string) => void; busy: boolean;
}) {
  return (
    <article className={panel}>
      <h3 className="break-all font-mono text-sm font-semibold">{asset.asset_id}</h3>
      <p className="mt-2 text-sm">{asset.description}</p>
      <p className="mt-1 break-all font-mono text-xs text-muted">{asset.source_file}</p>
      <button type="button" className={button + " mt-3 text-accent"} disabled={busy} onClick={() => onOpen(asset.asset_id)}>
        按 ID 查看 {asset.asset_id}
      </button>
      {asset.metrics.length ? (
        <div className="mt-4 overflow-x-auto">
          <table className="w-full min-w-[28rem] text-left text-sm">
            <caption className="sr-only">{asset.asset_id} 的锁定指标</caption>
            <thead className="border-b border-line text-xs text-muted">
              <tr><th scope="col">指标</th><th scope="col">数值</th><th scope="col">单位</th><th scope="col">统计口径</th></tr>
            </thead>
            <tbody>
              {asset.metrics.map((metric) => (
                <tr key={metric.metric_key} className="border-b border-line last:border-b-0">
                  <th scope="row" className="py-2 pr-3 font-mono text-xs font-normal">{metric.metric_key}</th>
                  <td className="py-2 pr-3 font-mono">{metric.value}</td>
                  <td className="py-2 pr-3">{metric.unit}</td>
                  <td className="py-2">{metric.stat_method}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p className="mt-4 text-sm text-muted">此资产未声明指标。</p>}
    </article>
  );
}

export default function Assets() {
  const [snapshot, setSnapshot] = useState<AssetsSnapshot | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [writeError, setWriteError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(true);
  const [query, setQuery] = useState("");
  const [confirm, setConfirm] = useState("");
  const [notice, setNotice] = useState("");
  const [approvalError, setApprovalError] = useState(false);

  useEffect(() => {
    let active = true;
    void api.assets()
      .then((data) => { if (active) setSnapshot(data); })
      .catch((cause: unknown) => { if (active) setError(toApiError(cause)); })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, []);

  async function read(fetchSnapshot: () => Promise<AssetsSnapshot>) {
    if (busy) return;
    setBusy(true);
    setNotice("");
    setWriteError(null);
    setConfirm("");
    setApprovalError(false);
    try {
      setSnapshot(await fetchSnapshot());
      setError(null);
    } catch (cause) {
      setSnapshot(null);
      setError(toApiError(cause));
    } finally {
      setBusy(false);
    }
  }

  const drift = error?.code === "ERR_MANIFEST_CHANGED" ? error.details : undefined;
  const currentDigest = typeof drift?.current_sha256 === "string" ? drift.current_sha256 : null;

  async function register(relock = false) {
    if (busy) return;
    if (relock && (confirm !== "RELOCK" || !currentDigest)) {
      setApprovalError(true);
      return;
    }
    setBusy(true);
    setNotice("");
    setWriteError(null);
    setApprovalError(false);
    try {
      const report = await api.registerAssets(relock && currentDigest ? {
        confirm, expected_manifest_sha256: currentDigest,
      } : undefined);
      setNotice(report.relocked ? "已重锁清单" : report.already_locked ? "清单已锁定，沿用原登记" : "已注册并锁定清单");
      setQuery("");
      setConfirm("");
      try {
        setSnapshot(await api.assets());
        setError(null);
      } catch (cause) {
        setSnapshot(null);
        setError(toApiError(cause));
      }
    } catch (cause) {
      const failure = toApiError(cause);
      if (failure.code === "ERR_MANIFEST_CHANGED") {
        setSnapshot(null);
        setConfirm("");
        setError(failure);
      } else {
        setWriteError(failure);
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="min-h-screen">
      <header className="border-b border-line bg-surface">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-6 py-6">
          <h1 className="text-2xl font-semibold tracking-tight">实验资产</h1>
          <nav aria-label="工作台导航"><a href="/" className="text-sm text-accent hover:underline">返回工作区</a></nav>
        </div>
      </header>
      <main className="mx-auto max-w-7xl space-y-5 px-6 py-6">
        <section className={panel} aria-labelledby="manifest-heading">
          <h2 id="manifest-heading" className="text-sm font-semibold">实验清单</h2>
          <div className="mt-3 flex flex-wrap gap-2">
            <button type="button" className={button} disabled={busy} onClick={() => void read(() => api.assets())}>重新读取清单</button>
            <button type="button" className={button + " text-accent"} disabled={busy} onClick={() => void register()}>注册清单</button>
          </div>
          <p role="status" className="mt-3 text-sm text-ok">{notice}</p>
          {snapshot ? (
            <>
              <p className="mt-2 text-xs text-muted">已锁定 · 版本 {snapshot.manifest_version} · {snapshot.registered_at ?? "登记时间未知"}</p>
              <Digests path={snapshot.manifest_path} locked={snapshot.manifest_sha256} />
            </>
          ) : null}
          {error?.code === "ERR_MANIFEST_NOT_LOCKED" ? (
            <p className="mt-3 text-sm text-muted">清单尚未锁定。请注册 artifacts/results_manifest.json。</p>
          ) : error ? (
            <ErrorBanner title="无法读取锁定清单" code={error.code} message={error.message} hint={drift ? undefined : error.hint} />
          ) : null}
          {drift && currentDigest ? (
            <>
              <Digests path={String(drift.manifest_path)} locked={String(drift.locked_sha256)} current={currentDigest} />
              <form className="mt-4 flex flex-wrap items-end gap-2" onSubmit={(event) => { event.preventDefault(); void register(true); }}>
                <div className="grid gap-1">
                  <label htmlFor="relock-confirm" className="text-sm">检查磁盘清单后输入 RELOCK</label>
                  <input id="relock-confirm" value={confirm} disabled={busy} autoComplete="off" spellCheck={false}
                    aria-invalid={approvalError || undefined} aria-describedby={approvalError ? "relock-error" : undefined}
                    onChange={(event) => { setConfirm(event.target.value); setApprovalError(false); }} className={field + " font-mono"} />
                </div>
                <button type="submit" disabled={busy} className={button + " text-warn"}>确认重锁</button>
              </form>
              {approvalError ? <p id="relock-error" role="alert" className="mt-2 text-sm text-error">请输入 RELOCK 确认。</p> : null}
            </>
          ) : null}
          {writeError ? <ErrorBanner title="注册失败" code={writeError.code} message={writeError.message} hint={writeError.hint} /> : null}
        </section>
        {snapshot ? (
          <section className="space-y-3" aria-labelledby="assets-heading">
            <h2 id="assets-heading" className="text-sm font-semibold">资产与指标</h2>
            <search>
              <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => { event.preventDefault(); void read(() => api.assets(query)); }}>
                <div className="grid gap-1">
                  <label htmlFor="asset-query" className="text-sm">按关键词查询</label>
                  <input id="asset-query" type="search" className={field} value={query}
                    onChange={(event) => setQuery(event.target.value)} />
                </div>
                <button type="submit" className={button} disabled={busy}>查询</button>
              </form>
            </search>
            <p role="status" className="text-xs text-muted">{snapshot.assets.length} 项资产</p>
            {snapshot.assets.length === 0 ? <p className="text-sm text-muted">未找到匹配的资产。</p> : null}
            {snapshot.assets.map((asset) => (
              <AssetCard key={asset.asset_id} asset={asset} busy={busy} onOpen={(id) => {
                void read(async () => {
                  const { asset: detail, ...manifest } = await api.asset(id);
                  return { ...manifest, assets: [detail] };
                });
              }} />
            ))}
          </section>
        ) : null}
      </main>
    </div>
  );
}
