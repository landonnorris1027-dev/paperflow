import { useCallback, useEffect, useRef, useState } from "react";

import { api, ApiError, toApiError } from "../api/client";
import type { DocumentHistoryCommit, DocumentSnapshot, DocumentSourceMode } from "../api/types";
import type { DocumentSaveStatus } from "../components/workbench/DocumentCanvas";
import type { EditorSelectionInfo } from "../components/workbench/TiptapDocumentEditor";
import { deleteDraft, readDrafts, writeDraft, type EditorRecoveryDraft } from "../lib/editorRecovery";

function validTarget(snap: DocumentSnapshot, file: string | null): file is string {
  return !!file && snap.file_path === file && snap.files.includes(file)
    && snap.source_mode === "v2_manuscript" && !snap.read_only
    && !!snap.event_cursor?.workspace_id && /^[0-9a-f]{64}$/.test(snap.doc_sha256);
}

export function useDocumentEditor({
  onSectionSelectionSync,
}: {
  onSectionSelectionSync: (
    sections: DocumentSnapshot["sections"],
    activeFilePath: string | null,
  ) => void;
}) {
  const [docState, setDocState] = useState<DocumentSnapshot | null>(null);
  const [activeFilePath, setActiveFilePath] = useState<string | null>(null);
  const [editorMarkdown, setEditorMarkdown] = useState("");
  const [editorDocKey, setEditorDocKey] = useState("init-0");
  const [saveStatus, setSaveStatus] = useState<DocumentSaveStatus>("saved");
  const [saveError, setSaveError] = useState<ApiError | null>(null);
  const [conflictDocSha256, setConflictDocSha256] = useState<string | null>(null);
  const [conflictSnapshot, setConflictSnapshot] = useState<DocumentSnapshot | null>(null);
  const [loadFailure, setLoadFailure] = useState<{file: string | null; error: ApiError} | null>(null);
  const [recoveryDrafts, setRecoveryDrafts] = useState<EditorRecoveryDraft[]>([]);
  const [recoveryError, setRecoveryError] = useState<string | null>(null);
  const [editorSelection, setEditorSelection] = useState<EditorSelectionInfo | null>(null);
  const [historyCommits, setHistoryCommits] = useState<DocumentHistoryCommit[]>([]);

  const isDirtyRef = useRef(false);
  const latestMarkdownRef = useRef("");
  const activeFilePathRef = useRef<string | null>(null);
  // A failed chapter is still the target of background refreshes. Losing
  // the write binding must not silently redirect editing to the next file.
  const refreshFilePathRef = useRef<string | null>(null);
  const docSha256Ref = useRef<string | null>(null);
  const docSourceModeRef = useRef<DocumentSourceMode | null>(null);
  const saveTimerRef = useRef<number | null>(null);
  const saveRequestRef = useRef<Promise<boolean> | null>(null);
  const docVersionSeqRef = useRef(0);
  const baseline = useRef<DocumentSnapshot | null>(null);
  const conflict = useRef<DocumentSnapshot | null>(null);
  const journal = useRef<EditorRecoveryDraft | null>(null);
  const restored = useRef<EditorRecoveryDraft | null>(null);
  const blocked = useRef(true);
  const mounted = useRef(true);

  const loadHistory = useCallback(async () => {
    try {
      const res = await api.documentHistory();
      setHistoryCommits(res.commits);
    } catch { /* Git history is optional. */ }
  }, []);

  const journalEdit = useCallback(() => {
    const file = activeFilePathRef.current;
    const base = baseline.current;
    if (!base || !file || !docSha256Ref.current) return;
    try {
      const draft = {
        draft_id: journal.current?.draft_id ?? crypto.randomUUID(),
        workspace_id: base.event_cursor.workspace_id,
        file_path: file, base_sha256: docSha256Ref.current,
        content: latestMarkdownRef.current, saved_at: new Date().toISOString(),
      };
      writeDraft(draft);
      journal.current = draft;
      setRecoveryError(null);
    } catch {
      setRecoveryError("本地草稿未能写入，请在离开前保存或复制正文。");
    }
  }, []);

  const markConflict = useCallback((disk: DocumentSnapshot | null) => {
    conflict.current = disk;
    setConflictSnapshot(disk);
    setConflictDocSha256(disk?.doc_sha256 ?? null);
    setSaveStatus("conflict");
  }, []);

  const failDocumentLoad = useCallback((file: string | null, cause: unknown) => {
    blocked.current = true;
    refreshFilePathRef.current = file;
    setLoadFailure({file, error: toApiError(cause)});
    setDocState(prev => prev && {...prev, read_only:true});
    if (!isDirtyRef.current) {
      activeFilePathRef.current = null;
      setActiveFilePath(null);
      docSha256Ref.current = null;
    }
  }, []);

  const applyServerDocument = useCallback(
    (snap: DocumentSnapshot, targetFile: string | null, forceReplaceEditor: boolean) => {
      const file = targetFile ?? snap.file_path;
      const base = baseline.current;
      if (!mounted.current || !snap.event_cursor?.workspace_id) return;
      if (base && base.event_cursor.workspace_id !== snap.event_cursor.workspace_id) {
        failDocumentLoad(file, new Error("工作区已变化，请重新打开。"));
        return;
      }
      if (base && base.event_cursor.server_epoch === snap.event_cursor.server_epoch &&
          base.event_cursor.event_id > snap.event_cursor.event_id) return;
      const editable = validTarget(snap, file);
      if (isDirtyRef.current || saveRequestRef.current) {
        if (file !== activeFilePathRef.current || !editable) return;
        if (blocked.current) {
          blocked.current = false;
          refreshFilePathRef.current = file;
          setLoadFailure(null);
          setDocState(prev => prev && {...prev, read_only:false});
        }
        if (snap.doc_sha256 !== docSha256Ref.current && !saveRequestRef.current) markConflict(snap);
        return;
      }
      if (!editable && snap.source_mode === "v2_manuscript") {
        failDocumentLoad(file, new ApiError("ERR_DOC_PATH_INVALID", "未能确认目标章节。", "", 422));
        if (snap.file_path !== null) return;
      } else setLoadFailure(null);
      const resolved = editable ? file : null;
      restored.current = null;
      const changed = forceReplaceEditor || resolved !== activeFilePathRef.current ||
        snap.content !== latestMarkdownRef.current;
      blocked.current = !editable;
      baseline.current = snap;
      docSourceModeRef.current = snap.source_mode;
      activeFilePathRef.current = resolved;
      refreshFilePathRef.current = resolved ?? file;
      docSha256Ref.current = editable ? snap.doc_sha256 : null;
      latestMarkdownRef.current = snap.content;
      setDocState(editable ? snap : {...snap, read_only:true});
      setActiveFilePath(resolved);
      setEditorMarkdown(snap.content);
      setSaveStatus("saved");
      setSaveError(null);
      conflict.current = null;
      setConflictSnapshot(null);
      setConflictDocSha256(null);
      if (changed) {
        setEditorSelection(null);
        setEditorDocKey(`${resolved ?? "preview"}:${++docVersionSeqRef.current}`);
      }
      try {
        setRecoveryDrafts(readDrafts(snap.event_cursor.workspace_id).filter(d =>
          d.file_path !== resolved || d.content !== snap.content));
      } catch {
        setRecoveryError("无法读取本地草稿。");
      }
      onSectionSelectionSync(snap.sections, resolved);
    }, [failDocumentLoad, markConflict, onSectionSelectionSync],
  );

  const flushSave = useCallback(async function save(override?: string): Promise<boolean> {
    if (saveTimerRef.current !== null) window.clearTimeout(saveTimerRef.current);
    saveTimerRef.current = null;
    if (saveRequestRef.current) {
      const ok = await saveRequestRef.current;
      return ok && isDirtyRef.current ? save() : ok;
    }
    const base = baseline.current;
    const file = activeFilePathRef.current;
    const expected = override ?? docSha256Ref.current;
    if (!mounted.current || blocked.current || !base || !validTarget(base,file) || !expected ||
        (conflict.current && override !== conflict.current.doc_sha256) ||
        (override && override !== conflict.current?.doc_sha256)) return false;
    const workspace = base.event_cursor.workspace_id;
    const content = latestMarkdownRef.current;
    setSaveStatus("saving");
    setSaveError(null);
    const request = (async () => {
      try {
        const res = await api.saveDocument({
          content, file_path:file, expected_doc_sha256:expected,
        }, workspace);
        if (!mounted.current || baseline.current !== base || file !== res.file_path ||
            workspace !== res.event_cursor?.workspace_id || !/^[0-9a-f]{64}$/.test(res.doc_sha256)) {
          throw new ApiError("ERR_DOC_PATH_INVALID", "无法确认保存目标和版本。", "", 409);
        }
        const updated = {...base, content, doc_sha256:res.doc_sha256,event_cursor:res.event_cursor};
        baseline.current = updated;
        docSha256Ref.current = res.doc_sha256;
        isDirtyRef.current = latestMarkdownRef.current !== content;
        if (isDirtyRef.current) journalEdit();
        else if (journal.current) {
          try {
            deleteDraft(journal.current);
            if (restored.current) deleteDraft(restored.current);
            setRecoveryDrafts(readDrafts(workspace).filter(d =>
              d.file_path !== file || d.content !== content));
            setRecoveryError(null);
          } catch { setRecoveryError("正文已保存，草稿副本清理失败。"); }
          restored.current = null;
          journal.current = null;
        }
        conflict.current = null;
        setConflictSnapshot(null);
        setConflictDocSha256(null);
        setSaveStatus(isDirtyRef.current ? "dirty" : "saved");
        setDocState({...updated,read_only:blocked.current});
        void api.documentOutline().then(({sections}) => {
          if (baseline.current === updated) setDocState(prev => prev && {...prev, sections});
        }).catch(() => {});
        return true;
      } catch (cause) {
        const err = toApiError(cause);
        setSaveError(err);
        if (err.code === "ERR_DOC_VERSION_CONFLICT") {
          markConflict(null);
          try {
            const disk = await api.document(file);
            if (validTarget(disk, file) && disk.event_cursor.workspace_id === workspace) {
              markConflict(disk);
            } else failDocumentLoad(file, err);
          } catch (error) { failDocumentLoad(file, error); }
        } else {
          if (err.code === "ERR_DOC_PATH_INVALID" || err.status === 404 ||
              err.code === "ERR_WORKSPACE_SWITCH_PENDING") failDocumentLoad(file, err);
          setSaveStatus("dirty");
        }
        return false;
      }
    })();
    saveRequestRef.current = request;
    try { return await request; }
    finally { saveRequestRef.current = null; }
  }, [failDocumentLoad, journalEdit, markConflict]);

  const handleChangeMarkdown = useCallback((next: string) => {
    if (blocked.current || !activeFilePathRef.current || next === latestMarkdownRef.current) return;
    latestMarkdownRef.current = next;
    isDirtyRef.current = true;
    setEditorMarkdown(next);
    journalEdit();
    if (conflict.current) return;
    setSaveStatus("dirty");
    if (saveTimerRef.current !== null) window.clearTimeout(saveTimerRef.current);
    saveTimerRef.current = window.setTimeout(() => {
      saveTimerRef.current = null;
      if (isDirtyRef.current) void flushSave();
    }, 800);
  }, [flushSave, journalEdit]);

  const restoreDraft = useCallback((draft: EditorRecoveryDraft) => {
    const base = baseline.current;
    if (blocked.current || !base || isDirtyRef.current || saveRequestRef.current ||
        !validTarget(base,draft.file_path) || base.event_cursor.workspace_id !== draft.workspace_id ||
        !recoveryDrafts.includes(draft)) return false;
    restored.current = draft;
    latestMarkdownRef.current = draft.content;
    setEditorMarkdown(draft.content);
    setEditorSelection(null);
    setEditorDocKey(`restored:${++docVersionSeqRef.current}`);
    isDirtyRef.current = true;
    docSha256Ref.current = draft.base_sha256;
    journalEdit();
    if (draft.base_sha256 !== base.doc_sha256) markConflict(base);
    else setSaveStatus("dirty");
    return true;
  }, [journalEdit, markConflict, recoveryDrafts]);

  const discardDraft = useCallback((draft: EditorRecoveryDraft) => {
    if (!recoveryDrafts.includes(draft)) return;
    try {
      deleteDraft(draft);
      setRecoveryDrafts(prev => prev.filter(item => item !== draft));
    } catch { setRecoveryError("草稿清理失败。"); }
  }, [recoveryDrafts]);

  const useDiskVersion = useCallback(async () => {
    const file = activeFilePathRef.current;
    if (!file || saveRequestRef.current) return false;
    const before = latestMarkdownRef.current;
    try {
      const disk = await api.document(file);
      const cursor = baseline.current?.event_cursor;
      if (!cursor || !validTarget(disk,file) || disk.event_cursor.workspace_id !== cursor.workspace_id ||
          (cursor.server_epoch === disk.event_cursor.server_epoch &&
           cursor.event_id > disk.event_cursor.event_id) ||
          before !== latestMarkdownRef.current || file !== activeFilePathRef.current ||
          saveRequestRef.current || (isDirtyRef.current && journal.current?.content !== before)) return false;
      // The local alternative remains recoverable after switching to disk.
      isDirtyRef.current = false;
      journal.current = null;
      restored.current = null;
      applyServerDocument(disk,file,true);
      return true;
    } catch (error) { setSaveError(toApiError(error)); return false; }
  }, [applyServerDocument]);

  const handleForceOverwrite = useCallback(async (sha: string): Promise<boolean> => {
    if (conflict.current?.doc_sha256 !== sha) return false;
    return await flushSave(sha);
  }, [flushSave]);

  useEffect(() => {
    mounted.current = true;
    const guard = (event: BeforeUnloadEvent) => {
      if (!isDirtyRef.current && !saveRequestRef.current) return;
      event.preventDefault();
      event.returnValue = true;
    };
    window.addEventListener("beforeunload", guard);
    const off = window.paperflowWorkbench?.onSaveRequest?.(async () => {
      if (!isDirtyRef.current && !saveRequestRef.current) return true;
      return await flushSave() && !isDirtyRef.current;
    });
    return () => {
      mounted.current = false;
      window.removeEventListener("beforeunload", guard);
      off?.();
      if (saveTimerRef.current !== null) window.clearTimeout(saveTimerRef.current);
    };
  }, [flushSave]);

  return {
    docState, activeFilePath, editorMarkdown, editorDocKey, saveStatus, saveError, setSaveError,
    conflictDocSha256, conflictSnapshot, editorSelection, setEditorSelection, historyCommits,
    isDirtyRef, latestMarkdownRef, activeFilePathRef, refreshFilePathRef, docSha256Ref, docSourceModeRef,
    loadHistory, applyServerDocument, failDocumentLoad, flushSave, handleChangeMarkdown,
    handleForceOverwrite, useDiskVersion, recoveryDrafts, recoveryError, restoreDraft, discardDraft,
    loadFailure,
  };
}
