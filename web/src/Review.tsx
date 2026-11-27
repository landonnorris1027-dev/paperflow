import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";

import { api, toApiError, type ApiError } from "./api/client";
import type { WordImport, WordProposal } from "./api/types";
import { Badge } from "./components/Badge";
import { ErrorBanner } from "./components/Feedback";

const panel = "min-w-0 rounded-md border border-line bg-surface p-5";
const button = "rounded-sm border border-line-strong px-3 py-2 text-sm hover:bg-surface-raised disabled:opacity-50";
const field = "w-full rounded-sm border border-line-strong bg-canvas px-3 py-2 font-mono text-sm";
const mappingTone = { mapped: "ok", partial: "warn", protected: "orange", unmapped: "muted" } as const;
const mappingLabel = { mapped: "已映射", partial: "部分映射", protected: "受保护", unmapped: "未映射" } as const;
const kindLabel = { comment: "批注", insert: "插入", delete: "删除", replace: "替换" };
const statusLabel = { pending: "待审批", accepted: "已采纳", rejected: "已拒绝" };

function Failure({ error }: { error: ApiError | null }) {
  return error ? <ErrorBanner title="Word 审阅操作失败" code={error.code} message={error.message} hint={error.hint} /> : null;
}

function Transfer({ onImport }: { onImport: () => Promise<void> }) {
  const [busy, setBusy] = useState<"export" | "import" | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [exported, setExported] = useState<{ docx_path: string; baseline_path: string } | null>(null);
  const [report, setReport] = useState<WordImport | null>(null);

  async function exportDraft(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const path = String(new FormData(event.currentTarget).get("path") ?? "").trim();
    setBusy("export"); setError(null); setExported(null);
    try {
      setExported(await api.wordExport(path || undefined));
    } catch (cause) { setError(toApiError(cause)); }
    finally { setBusy(null); }
  }

  async function importDraft(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const data = new FormData(event.currentTarget);
    const path = String(data.get("path") ?? "").trim();
    const source = String(data.get("source") ?? "").trim();
    setBusy("import"); setError(null); setReport(null);
    try {
      setReport(await api.wordImport(path, source || undefined));
      await onImport();
    } catch (cause) { setError(toApiError(cause)); }
    finally { setBusy(null); }
  }

  return (
    <section aria-label="Word 文件" className={panel}>
      <p className="mb-4 text-xs text-muted">填写当前工作区内的相对 DOCX 路径。</p>
      <div className="grid gap-5 md:grid-cols-2">
        <form aria-labelledby="export-word-title" onSubmit={(event) => void exportDraft(event)} className="space-y-3">
          <h2 id="export-word-title" className="text-sm font-semibold">导出审阅稿</h2>
          <label htmlFor="word-output" className="block text-sm">输出 DOCX（可留空）</label>
          <input id="word-output" name="path" className={field} placeholder="submissions/draft_advisor.docx" disabled={busy !== null} />
          <button type="submit" className={button} disabled={busy !== null}>{busy === "export" ? "导出中…" : "导出 Word"}</button>
          <div role="status" className="break-all text-xs">
            {exported ? <><p>已导出 <code>{exported.docx_path}</code></p><p>导出基线 <code>{exported.baseline_path}</code></p></> : null}
          </div>
        </form>
        <form aria-labelledby="import-word-title" onSubmit={(event) => void importDraft(event)} className="space-y-3">
          <h2 id="import-word-title" className="text-sm font-semibold">导入导师修订稿</h2>
          <label htmlFor="word-input" className="block text-sm">修订 DOCX</label>
          <input id="word-input" name="path" className={field} placeholder="submissions/reviewed.docx" required disabled={busy !== null} />
          <label htmlFor="word-source" className="block text-sm">原导出 DOCX（可留空）</label>
          <input id="word-source" name="source" className={field} disabled={busy !== null} />
          <button type="submit" className="primary-action" disabled={busy !== null}>{busy === "import" ? "导入中…" : "导入提案"}</button>
          <div role="status" className="text-xs">
            {report ? <>
              <p>新增 {report.inserted} · 跳过 {report.skipped}</p>
              <p className="mt-1 text-muted">mapped {report.mapped} / partial {report.partial} / protected {report.protected} / unmapped {report.unmapped}</p>
              {report.warnings.map((warning, index) => <p key={index} className="mt-1 break-words text-warn">{warning}</p>)}
            </> : null}
          </div>
        </form>
      </div>
      <Failure error={error} />
    </section>
  );
}

function Line({ label, children }: { label: string; children: ReactNode }) {
  return <div><dt className="text-xs text-muted">{label}</dt><dd className="mt-1 whitespace-pre-wrap wrap-anywhere text-sm">{children}</dd></div>;
}

function ProposalDiff({ proposal }: { proposal: WordProposal }) {
  const before = proposal.context_before.split("\n").at(-1);
  const after = proposal.context_after.split("\n")[0];
  const comment = proposal.kind === "comment";
  return (
    <div className="my-5 divide-y divide-line overflow-hidden rounded-lg border border-line">
      <div className="px-4 py-4 sm:px-5">
        <h3 className="text-xs font-semibold text-muted">{comment ? "批注锚点" : "− 原文"}</h3>
        <p className="mt-2 font-paper text-lg leading-relaxed whitespace-pre-wrap wrap-anywhere">
          {before}{comment ? (proposal.anchor_text || proposal.original_text || "—") : proposal.original_text
            ? <del className="bg-error/10 text-error">{proposal.original_text}</del>
            : <span className="font-sans text-xs text-muted">［插入位置］</span>}{after}
        </p>
      </div>
      <div className="px-4 py-4 sm:px-5">
        <h3 className="text-xs font-semibold text-muted">{comment ? "Word 批注意见" : "+ 修订后"}</h3>
        <p className="mt-2 font-paper text-lg leading-relaxed whitespace-pre-wrap wrap-anywhere">
          {comment ? proposal.proposed_text : <>{before}{proposal.proposed_text
            ? <ins className="bg-ok/10 text-ok underline-offset-4">{proposal.proposed_text}</ins>
            : <span className="font-sans text-xs text-muted">［已删除］</span>}{after}</>}
        </p>
      </div>
    </div>
  );
}

function ProposalDetail({ id, onDecide }: { id: string; onDecide: () => Promise<void> }) {
  const [proposal, setProposal] = useState<WordProposal | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(false);
  const [replacement, setReplacement] = useState("");
  const [notice, setNotice] = useState("");
  const confirm = useRef<HTMLDialogElement>(null);
  const cancelConfirmation = useRef<HTMLButtonElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const status = useRef<HTMLParagraphElement>(null);
  useEffect(() => { heading.current?.focus(); }, []);
  useEffect(() => { if (notice) status.current?.focus(); }, [notice]);
  useEffect(() => {
    let active = true;
    void api.wordProposal(id).then(({ proposal }) => { if (active) setProposal(proposal); })
      .catch((cause: unknown) => { if (active) setError(toApiError(cause)); });
    return () => { active = false; };
  }, [id]);

  async function decide(action: "apply" | "acknowledge" | "reject") {
    if (!proposal || busy) return;
    if (action === "apply" && proposal.mapping_status === "protected" && !refresh) return;
    setBusy(true); setError(null); setNotice("");
    try {
      if (action === "reject") {
        const result = await api.wordReject(id);
        setProposal(result.proposal);
        setNotice("已拒绝。草稿字节未修改。");
      } else {
        const result = await api.wordApprove(id, action === "acknowledge" ? { acknowledge: true } : {
          replacement: proposal.kind === "comment" ? replacement : undefined,
          refresh_baseline: refresh,
        });
        setProposal({ ...proposal, status: "accepted" });
        setNotice(result.baseline_refreshed ? "已采纳，Word 基线已刷新。"
          : result.draft_changed ? "已采纳，草稿已更新。" : "已确认意见，草稿未修改。");
      }
      await onDecide();
    } catch (cause) { setError(toApiError(cause)); }
    finally { setBusy(false); }
  }

  return (
    <section className="grid min-w-0 bg-surface xl:grid-cols-[minmax(0,1fr)_minmax(14rem,28%)]" aria-labelledby="proposal-title">
      <div className="min-w-0 p-5 sm:p-7">
        <h2 ref={heading} id="proposal-title" tabIndex={-1} className="border-b border-line pb-3 text-lg font-semibold">提案详情</h2>
        <Failure error={error} />
        {!proposal && !error ? <p role="status" className="mt-3 text-sm text-muted">读取提案中…</p> : null}
        {proposal ? <>
          <div className="my-3 flex flex-wrap gap-2">
            <Badge tone={mappingTone[proposal.mapping_status]}>{mappingLabel[proposal.mapping_status]}</Badge>
            <Badge>{kindLabel[proposal.kind]}</Badge><Badge>{statusLabel[proposal.status]}</Badge>
          </div>
          <ProposalDiff proposal={proposal} />
          {proposal.status === "pending" ? (
            <div className="mt-4 space-y-3 border-t border-line pt-4">
              {proposal.mapping_status !== "unmapped" ? (
                <form id="word-apply" aria-label="采纳提案" className="space-y-3" onSubmit={(event) => {
                  event.preventDefault();
                  if (proposal.mapping_status === "protected") {
                    setRefresh(false);
                    const submitter = (event.nativeEvent as SubmitEvent).submitter;
                    if (submitter instanceof HTMLElement) submitter.focus();
                    confirm.current?.showModal();
                    cancelConfirmation.current?.focus();
                  } else {
                    void decide("apply");
                  }
                }}>
                  {proposal.kind === "comment" ? <>
                    <label htmlFor="word-replacement" className="block text-sm">人工替换文本</label>
                    <textarea id="word-replacement" className={field} rows={3} value={replacement}
                      onChange={(event) => setReplacement(event.target.value)} required disabled={busy} />
                  </> : null}
                  {proposal.mapping_status === "protected" ? (
                    <p className="rounded-md border-s-3 border-caution bg-caution/10 p-3 text-sm text-caution">
                      采纳此提案会修改锁定文字，并刷新对应的 Word 导出基线。
                    </p>
                  ) : null}
                </form>
              ) : <p className="text-sm text-muted">未可靠映射的提案可仅确认或拒绝。</p>}
              <div className="flex flex-wrap gap-2 sm:justify-end">
                <button type="button" className={button} disabled={busy} onClick={() => void decide("reject")}>拒绝提案</button>
                {(proposal.kind === "comment" || proposal.mapping_status === "unmapped") ? (
                  <button type="button" className={proposal.mapping_status === "unmapped" ? "primary-action" : button} disabled={busy} onClick={() => void decide("acknowledge")}>仅确认意见</button>
                ) : null}
                {proposal.mapping_status !== "unmapped" ? (
                  <button type="submit" form="word-apply" className="primary-action" disabled={busy}>采纳并写回</button>
                ) : null}
              </div>
            </div>
          ) : null}
          <p ref={status} role="status" tabIndex={-1} className="mt-3 text-sm text-ok">{notice}</p>
        </> : null}
      </div>
      {proposal ? (
        <aside aria-label="来源与映射" className="min-w-0 border-t border-line bg-inspector p-5 xl:border-s xl:border-t-0">
          <h3 className="border-b border-line pb-3 text-lg font-semibold">来源与映射</h3>
          <dl className="mt-4 space-y-3">
            <Line label="Word 来源"><code>{proposal.docx_path}</code>{proposal.author ? " · " + proposal.author : ""}</Line>
            <Line label="映射结果"><Badge tone={mappingTone[proposal.mapping_status]}>{mappingLabel[proposal.mapping_status]}</Badge></Line>
            <Line label="映射原因">{proposal.mapping_reason || "—"}</Line>
            <Line label="关联槽位">{proposal.affected_slots.join("、") || "无"}</Line>
          </dl>
          <details className="mt-4 border-t border-line pt-3">
            <summary className="cursor-pointer text-sm text-accent">Word 锚点与完整上下文</summary>
            <dl className="mt-3 space-y-3">
              <Line label="Word 锚点">{proposal.anchor_text || "—"}</Line>
              <Line label="前文">{proposal.context_before || "—"}</Line>
              <Line label="后文">{proposal.context_after || "—"}</Line>
              <Line label="提案 ID"><code>{proposal.proposal_id}</code></Line>
            </dl>
          </details>
        </aside>
      ) : null}
      <dialog ref={confirm} aria-labelledby="word-confirm-title" aria-describedby="word-confirm-description"
        className="m-auto w-[calc(100%-2rem)] max-w-lg rounded-xl border border-line bg-surface p-6 text-fg shadow-xl backdrop:bg-black/35">
        <form onSubmit={(event) => {
          event.preventDefault();
          if (!refresh) return;
          confirm.current?.close();
          void decide("apply");
        }}>
          <h3 id="word-confirm-title" className="text-lg font-semibold">采纳并写回</h3>
          <p id="word-confirm-description" className="mt-2 text-sm text-muted">修改锁定文字，并更新对应的 Word 导出基线。W2 保护区基线仍走独立审批。</p>
          <label className="mt-4 flex items-start gap-2 rounded-md bg-caution/10 p-3 text-sm text-caution">
            <input type="checkbox" className="mt-1 accent-accent" checked={refresh}
              onChange={(event) => setRefresh(event.target.checked)} required />
            确认修改锁定文字并刷新 Word 导出基线
          </label>
          <div className="mt-4 flex justify-end gap-2">
            <button ref={cancelConfirmation} type="button" className={button} onClick={() => confirm.current?.close()}>取消</button>
            <button type="submit" className="primary-action" disabled={!refresh || busy}>确认写回</button>
          </div>
        </form>
      </dialog>
    </section>
  );
}

export default function Review() {
  const [proposals, setProposals] = useState<WordProposal[] | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const load = useCallback(async () => {
    setError(null);
    try { setProposals((await api.wordProposals()).proposals); }
    catch (cause) { setError(toApiError(cause)); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  return (
    <div className="min-h-screen">
      <header className="border-b border-line bg-surface">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-6 py-6">
          <h1 className="text-2xl font-semibold">Word 审阅</h1>
          <nav aria-label="工作台导航"><a href="/" className="text-sm text-accent hover:underline">返回工作区</a></nav>
        </div>
      </header>
      <main className="mx-auto max-w-[90rem] space-y-4 px-4 py-6 sm:px-6">
        <details className="rounded-lg border border-line bg-surface">
          <summary className="cursor-pointer px-4 py-3 text-sm font-semibold text-accent">导入与导出 Word</summary>
          <Transfer onImport={load} />
        </details>
        <div className="grid min-h-[30rem] rounded-xl border border-line bg-surface lg:grid-cols-[minmax(14rem,21%)_minmax(0,1fr)]">
          <section className="min-w-0 rounded-t-xl border-b border-line bg-sidebar p-4 lg:rounded-s-xl lg:rounded-se-none lg:border-e lg:border-b-0" aria-labelledby="review-proposals-title">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 id="review-proposals-title" className="text-sm font-semibold">审阅提案</h2>
              <button type="button" className={button} onClick={() => { setSelected(null); void load(); }}>重新读取提案</button>
            </div>
            <Failure error={error} />
            {proposals?.length === 0 ? <p className="mt-3 text-sm text-muted">目前没有提案。</p> : null}
            <ul className="mt-3 max-h-64 space-y-2 overflow-auto p-1 lg:max-h-[42rem]">
              {proposals?.map((proposal) => (
                <li key={proposal.proposal_id}>
                  <button type="button" className="w-full rounded-md border border-line bg-surface p-3 text-left hover:bg-surface-raised aria-pressed:border-s-3 aria-pressed:border-line-strong aria-pressed:bg-surface-raised"
                    aria-pressed={selected === proposal.proposal_id} onClick={() => setSelected(proposal.proposal_id)}>
                    <span className="flex flex-wrap gap-1">
                      <Badge tone={mappingTone[proposal.mapping_status]}>{mappingLabel[proposal.mapping_status]}</Badge>
                      <Badge>{kindLabel[proposal.kind]}</Badge><Badge>{statusLabel[proposal.status]}</Badge>
                    </span>
                    <span className="mt-2 block break-words text-xs">{proposal.proposed_text || proposal.original_text}</span>
                    <span className="mt-1 block break-all text-xs text-muted">{proposal.docx_path}</span>
                  </button>
                </li>
              ))}
            </ul>
          </section>
          {selected ? <ProposalDetail key={selected} id={selected} onDecide={load} />
            : <p className={panel + " text-sm text-muted"}>选择一条提案查看详情。</p>}
        </div>
      </main>
    </div>
  );
}
