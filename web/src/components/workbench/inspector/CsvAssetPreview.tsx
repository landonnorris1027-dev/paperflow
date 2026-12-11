import { useEffect, useState } from "react";

import { api, toApiError, type ApiError } from "../../../api/client";
import type { ExperimentAsset, ManifestInfo } from "../../../api/types";
import { ErrorBanner } from "../../Feedback";
import { Button } from "../../ui/button";
import { StatusDot } from "../../ui/status-dot";

export function CsvAssetPreview({
  assetId,
  assets,
  onUsePrompt,
}: {
  assetId: string;
  assets: ExperimentAsset[];
  onUsePrompt: (prompt: string) => void;
}) {
  const [detail, setDetail] = useState<(ManifestInfo & { asset: ExperimentAsset }) | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  const targetId = assetId || assets[0]?.asset_id;

  useEffect(() => {
    if (!targetId) {
      setDetail(null);
      return;
    }
    let active = true;
    setLoading(true);
    setError(null);
    void api
      .asset(targetId)
      .then((res) => {
        if (active) setDetail(res);
      })
      .catch((cause: unknown) => {
        if (active) setError(toApiError(cause));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [targetId]);

  const activeAsset = detail && detail.asset.asset_id === targetId ? detail.asset : null;

  if (!activeAsset) {
    return (
      <div className="space-y-3">
        <div className="flex items-center justify-between gap-2">
          <strong className="text-[13px] font-semibold text-fg">实验数据表 (CSV) · 预览</strong>
          <span className="inline-flex items-center gap-1.5 text-[11px] text-muted">
            <StatusDot kind="neutral" />
            {targetId ? "未读取详情" : "暂无数据表"}
          </span>
        </div>
        <div className="rounded-md border border-line bg-surface p-3.5">
          <span className="mb-2 inline-block rounded bg-surface-raised px-2 py-0.5 text-[10.5px] font-semibold text-muted">
            CSV 结构化指标行 · SHA-256 只读校验
          </span>
          {error ? <ErrorBanner title="无法读取实验表详情" code={error.code} message={error.message} hint={error.hint} />
            : targetId ? <p role="status" className="text-xs text-muted">正在读取实验指标行…</p>
            : <p className="text-xs leading-6 text-muted">当前工作区尚未登记实验数据表。</p>}
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <strong className="min-w-0 truncate text-[13px] font-semibold text-fg" title={activeAsset.source_file}>
          {activeAsset.description || activeAsset.source_file}
        </strong>
        <span className="inline-flex shrink-0 items-center gap-1.5 text-[11px] text-muted">
          <StatusDot kind="metric" />
          已锁定校验
        </span>
      </div>

      {error ? (
        <ErrorBanner title="无法读取实验表详情" code={error.code} message={error.message} hint={error.hint} />
      ) : null}

      <div className="space-y-2 rounded-md border border-line bg-surface p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="inline-block rounded bg-surface-raised px-2 py-0.5 text-[10.5px] font-semibold text-muted">
            CSV 结构化指标行 · SHA-256 只读校验
          </span>
          {detail?.manifest_sha256 ? (
            <span className="font-mono text-[10.5px] text-muted">
              {detail.manifest_sha256.slice(0, 12)}…
            </span>
          ) : null}
        </div>

        <p className="truncate font-mono text-[11px] text-muted">{activeAsset.source_file}</p>

        {loading && !detail ? (
          <p role="status" className="text-xs text-muted">读取实验指标行…</p>
        ) : activeAsset.metrics.length === 0 ? (
          <p className="text-xs text-muted">该数据表暂未提取到结构化指标。</p>
        ) : (
          <div className="overflow-x-auto rounded border border-line">
            <table className="w-full border-collapse text-left text-[11.5px]">
              <thead>
                <tr className="border-b border-line bg-sidebar text-muted">
                  <th className="px-2 py-1.5 font-semibold">指标名</th>
                  <th className="px-2 py-1.5 font-semibold">数值</th>
                  <th className="px-2 py-1.5 font-semibold">单位</th>
                  <th className="px-2 py-1.5 font-semibold">口径</th>
                </tr>
              </thead>
              <tbody>
                {activeAsset.metrics.map((metric) => (
                  <tr key={metric.metric_key} className="border-b border-line last:border-b-0">
                    <td className="px-2 py-1.5 font-mono text-fg">{metric.metric_key}</td>
                    <td className="px-2 py-1.5 font-mono font-semibold text-fg">{metric.value}</td>
                    <td className="px-2 py-1.5 text-muted">{metric.unit || "—"}</td>
                    <td className="px-2 py-1.5 text-muted">{metric.stat_method || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div>
        <Button
          variant="outline"
          size="xs"
          className="border-accent-border text-accent hover:bg-accent-soft"
          onClick={() =>
            onUsePrompt(`基于实验数据表 ${activeAsset.source_file} 补充或核对本节实验数值解读`)
          }
        >
          一键转为修改指令
        </Button>
      </div>
    </div>
  );
}
