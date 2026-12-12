// Each editor owns one journal entry per file. A different tab's successful
// save must never delete the draft that lost the version race.
export interface EditorRecoveryDraft {
  draft_id: string;
  workspace_id: string;
  file_path: string;
  base_sha256: string;
  content: string;
  saved_at: string;
}

const prefix = "paperflow:draft:v1:";

function key(draft: EditorRecoveryDraft) {
  return prefix + draft.workspace_id + ":" + draft.draft_id;
}

export function writeDraft(draft: EditorRecoveryDraft) {
  const value = JSON.stringify(draft);
  const desktop = window.paperflowWorkbench;
  if (desktop?.draft) {
    if (!desktop.draft(draft.draft_id, value)) throw new Error("草稿写入失败");
  } else {
    window.localStorage.setItem(key(draft), value);
  }
}

export function readDrafts(workspace: string): EditorRecoveryDraft[] {
  const desktop = window.paperflowWorkbench;
  const entries = desktop?.drafts
    ? desktop.drafts()
    : Object.keys(window.localStorage)
        .filter(k => k.startsWith(prefix + workspace + ":"))
        .map(k => window.localStorage.getItem(k));
  const drafts: EditorRecoveryDraft[] = [];
  for (const value of entries) {
    if (!value) continue;
    try {
      const draft = JSON.parse(value);
      if (draft.workspace_id === workspace && typeof draft.file_path === "string" &&
          typeof draft.content === "string" && typeof draft.saved_at === "string" &&
          /^[0-9a-f]{64}$/.test(draft.base_sha256) && /^[0-9a-f-]{36}$/.test(draft.draft_id)) {
        drafts.push(draft);
      }
    } catch { /* Keep malformed entries intact for manual recovery. */ }
  }
  return drafts.sort((a,b) => b.saved_at.localeCompare(a.saved_at));
}

export function deleteDraft(draft: EditorRecoveryDraft) {
  // Never delete a more recent revision written by another window.
  const current = readDrafts(draft.workspace_id).find(item => item.draft_id === draft.draft_id);
  if (!current || current.content !== draft.content || current.saved_at !== draft.saved_at) return;
  const desktop = window.paperflowWorkbench;
  if (desktop?.draft) {
    if (!desktop.draft(draft.draft_id, null)) throw new Error("草稿清理失败");
  } else {
    window.localStorage.removeItem(key(draft));
  }
}
