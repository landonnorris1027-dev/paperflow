import { useCallback, useEffect, useRef, useState } from "react";

import { api, toApiError, type ApiError } from "../api/client";
import type {
  DocumentHistoryCommit,
  DocumentSnapshot,
  DocumentSourceMode,
} from "../api/types";
import type { DocumentSaveStatus } from "../components/workbench/DocumentCanvas";
import type { EditorSelectionInfo } from "../components/workbench/TiptapDocumentEditor";

export function useDocumentEditor({
  onSectionSelectionSync,
}: {
  onSectionSelectionSync: (sections: DocumentSnapshot["sections"]) => void;
}) {
  const [docState, setDocState] = useState<DocumentSnapshot | null>(null);
  const [activeFilePath, setActiveFilePath] = useState<string | null>(null);
  const [editorMarkdown, setEditorMarkdown] = useState("");
  const [editorDocKey, setEditorDocKey] = useState("init-0");
  const [saveStatus, setSaveStatus] = useState<DocumentSaveStatus>("saved");
  const [saveError, setSaveError] = useState<ApiError | null>(null);
  const [conflictDocSha256, setConflictDocSha256] = useState<string | null>(null);
  const [editorSelection, setEditorSelection] = useState<EditorSelectionInfo | null>(null);
  const [historyCommits, setHistoryCommits] = useState<DocumentHistoryCommit[]>([]);

  const isDirtyRef = useRef(false);
  const latestMarkdownRef = useRef("");
  const activeFilePathRef = useRef<string | null>(null);
  const docSha256Ref = useRef<string | null>(null);
  const docSourceModeRef = useRef<DocumentSourceMode | null>(null);
  const saveTimerRef = useRef<number | null>(null);
  const saveRequestRef = useRef<Promise<boolean> | null>(null);
  const docVersionSeqRef = useRef(0);

  const loadHistory = useCallback(async () => {
    try {
      const res = await api.documentHistory();
      setHistoryCommits(res.commits);
    } catch {
      // Ignore if workspace has no git history yet
    }
  }, []);

  const applyServerDocument = useCallback(
    (snap: DocumentSnapshot, targetFile: string | null, forceReplaceEditor: boolean) => {
      const resolvedFile = targetFile ?? snap.file_path ?? snap.files[0] ?? null;
      docSourceModeRef.current = snap.source_mode;
      if (!forceReplaceEditor && isDirtyRef.current && resolvedFile !== activeFilePathRef.current) {
        return;
      }
      setDocState(snap);
      if (forceReplaceEditor || !isDirtyRef.current) {
        const contentOrFileChanged =
          forceReplaceEditor ||
          resolvedFile !== activeFilePathRef.current ||
          snap.content !== latestMarkdownRef.current;
        if (contentOrFileChanged) {
          setEditorSelection(null);
        }
        activeFilePathRef.current = resolvedFile;
        docSha256Ref.current = snap.doc_sha256;
        latestMarkdownRef.current = snap.content;
        isDirtyRef.current = false;
        setActiveFilePath(resolvedFile);
        setEditorMarkdown(snap.content);
        setSaveStatus("saved");
        setSaveError(null);
        setConflictDocSha256(null);
        if (contentOrFileChanged) {
          docVersionSeqRef.current += 1;
          setEditorDocKey(`${resolvedFile ?? "doc"}:${docVersionSeqRef.current}`);
        }
      } else if (docSha256Ref.current && snap.doc_sha256 !== docSha256Ref.current) {
        setSaveStatus("conflict");
        setConflictDocSha256(snap.doc_sha256);
      }
      onSectionSelectionSync(snap.sections);
    },
    [onSectionSelectionSync],
  );

  const flushSave = useCallback(
    async function save(overrideExpectedSha256?: string): Promise<boolean> {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current);
        saveTimerRef.current = null;
      }
      if (saveRequestRef.current) {
        const saved = await saveRequestRef.current;
        if (!saved || (!isDirtyRef.current && !overrideExpectedSha256)) return saved;
        return save(overrideExpectedSha256);
      }
      const expected = overrideExpectedSha256 ?? docSha256Ref.current;
      if (!expected) return false;
      const content = latestMarkdownRef.current;
      const filePath = activeFilePathRef.current;
      setSaveStatus("saving");
      setSaveError(null);
      const request = (async () => {
        try {
          const res = await api.saveDocument({
            content,
            file_path: filePath,
            expected_doc_sha256: expected,
          });
          if (activeFilePathRef.current !== filePath) return false;
          docSha256Ref.current = res.doc_sha256;
          isDirtyRef.current = latestMarkdownRef.current !== content;
          setSaveStatus(isDirtyRef.current ? "dirty" : "saved");
          setConflictDocSha256(null);
          setDocState((prev) => (prev ? { ...prev, doc_sha256: res.doc_sha256 } : prev));
          try {
            const outlineRes = await api.documentOutline();
            setDocState((prev) => (prev ? { ...prev, sections: outlineRes.sections } : prev));
          } catch {
            // Outline refresh failure does not fail save
          }
          return true;
        } catch (cause) {
          const err = toApiError(cause);
          if (err.code === "ERR_DOC_VERSION_CONFLICT") {
            setSaveStatus("conflict");
            try {
              const latest = await api.document(filePath ?? undefined);
              setConflictDocSha256(latest.doc_sha256);
            } catch {
              setConflictDocSha256(expected);
            }
            return false;
          }
          setSaveStatus("dirty");
          setSaveError(err);
          return false;
        }
      })();
      saveRequestRef.current = request;
      try {
        return await request;
      } finally {
        saveRequestRef.current = null;
      }
    },
    [],
  );

  const handleChangeMarkdown = useCallback(
    (nextMarkdown: string) => {
      if (nextMarkdown === latestMarkdownRef.current) return;
      latestMarkdownRef.current = nextMarkdown;
      isDirtyRef.current = true;
      setEditorMarkdown(nextMarkdown);
      setSaveStatus((prev) => (prev === "conflict" ? "conflict" : "dirty"));
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current);
      }
      saveTimerRef.current = window.setTimeout(() => {
        saveTimerRef.current = null;
        if (docSha256Ref.current && isDirtyRef.current) {
          void flushSave();
        }
      }, 800);
    },
    [flushSave],
  );

  const handleForceOverwrite = useCallback(
    async (latestSha256: string) => {
      await flushSave(latestSha256);
    },
    [flushSave],
  );

  useEffect(() => {
    return () => {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current);
      }
    };
  }, []);

  return {
    docState,
    setDocState,
    activeFilePath,
    editorMarkdown,
    editorDocKey,
    saveStatus,
    saveError,
    setSaveError,
    conflictDocSha256,
    editorSelection,
    setEditorSelection,
    historyCommits,
    isDirtyRef,
    latestMarkdownRef,
    activeFilePathRef,
    docSha256Ref,
    docSourceModeRef,
    loadHistory,
    applyServerDocument,
    flushSave,
    handleChangeMarkdown,
    handleForceOverwrite,
  };
}
