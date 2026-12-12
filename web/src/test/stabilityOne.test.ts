// @vitest-environment jsdom
import { act, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { DocumentSnapshot } from "../api/types";
import { useDocumentEditor } from "../hooks/useDocumentEditor";

const first = "manuscript/01.md";
const second = "manuscript/02.md";
const snapshot: DocumentSnapshot = {
  ok: true, file_path:first, files:[first,second], content:"one", read_only:false,
  doc_sha256:"1".repeat(64), source_mode:"v2_manuscript", migration_available:false,
  head_commit:null,pending_diff_count:0, sections:[],
  event_cursor:{workspace_id:"a".repeat(16),server_epoch:"abc",event_id:2},
};
const mount = () => renderHook(() => useDocumentEditor({onSectionSelectionSync:vi.fn()}));
afterEach(() => { vi.restoreAllMocks(); localStorage.clear(); });
it("never saves a composite or wrong chapter against the requested file", async () => {
  const save = vi.spyOn(api,"saveDocument").mockRejectedValue(new Error("unexpected"));
  const {result,unmount} = mount();
  for(const file_path of [null,second]){
    act(()=>result.current.applyServerDocument({...snapshot,file_path,content:"one two"},first,false));
    act(()=>result.current.handleChangeMarkdown("edited"));
    await act(async()=>{ await result.current.flushSave(); });
    expect(save).not.toHaveBeenCalled();
    expect(result.current.docState?.read_only).toBe(true);
  }
  unmount();
});
it("pins a missing chapter for background refresh until a new target succeeds", () => {
  const {result,unmount} = mount();
  act(() => result.current.applyServerDocument(
    {...snapshot, file_path:null, read_only:true, content:"one two"}, first, false,
  ));
  act(() => result.current.failDocumentLoad(first, new Error("chapter moved")));
  expect(result.current.activeFilePathRef.current).toBeNull();
  expect(result.current.refreshFilePathRef.current).toBe(first);
  expect(result.current.docState?.read_only).toBe(true);
  act(() => result.current.applyServerDocument(
    {...snapshot, file_path:second, files:[second], content:"two"}, second, false,
  ));
  expect(result.current.refreshFilePathRef.current).toBe(second);
  expect(result.current.activeFilePathRef.current).toBe(second);
  expect(result.current.loadFailure).toBeNull();
  unmount();
});

it("journals before autosave and guards refresh", () => {
  const {result,unmount} = mount();
  act(()=>result.current.applyServerDocument(snapshot,first,false));
  act(()=>result.current.handleChangeMarkdown("unfinished"));
  const event = new Event("beforeunload",{cancelable:true});
  window.dispatchEvent(event);
  unmount();
  expect([JSON.stringify(localStorage).includes("unfinished"),event.defaultPrevented]).toEqual([true,true]);
});

const saved = {
  ok: true as const, file_path:first, doc_sha256:"2".repeat(64),
  updated_at:new Date().toISOString(), event_cursor:{...snapshot.event_cursor,event_id:3},
};

it("recovers after 100ms without replacing an external revision or another tab's draft", async () => {
  vi.useFakeTimers();
  const save = vi.spyOn(api,"saveDocument").mockResolvedValue(saved);
  vi.spyOn(api,"documentOutline").mockResolvedValue({ok:true,sections:[]});
  try {
    for (const content of ["tab A", "tab B"]) {
      const tab = mount();
      act(()=>tab.result.current.applyServerDocument(snapshot,first,false));
      act(()=>tab.result.current.handleChangeMarkdown(content));
      act(()=>vi.advanceTimersByTime(100));
      tab.unmount();
    }
    const {result,unmount} = mount();
    const disk = {...snapshot,content:"external",doc_sha256:"3".repeat(64)};
    act(()=>result.current.applyServerDocument(disk,first,false));
    expect(result.current.recoveryDrafts).toHaveLength(2);
    const local = result.current.recoveryDrafts.find(d => d.content === "tab A")!;
    act(()=>result.current.applyServerDocument({...disk,file_path:second},second,false));
    expect(result.current.restoreDraft(local)).toBe(false);
    act(()=>result.current.applyServerDocument(disk,first,false));
    act(()=>{ result.current.restoreDraft(result.current.recoveryDrafts.find(d => d.content === "tab A")!); });
    expect(result.current.conflictSnapshot?.content).toBe("external");
    expect(result.current.editorMarkdown).toBe("tab A");
    await act(async()=>{expect(await result.current.flushSave()).toBe(false);});
    expect(save).not.toHaveBeenCalled();
    await act(async()=>result.current.handleForceOverwrite(disk.doc_sha256));
    expect(save).toHaveBeenCalledWith({content:"tab A",file_path:first,
      expected_doc_sha256:disk.doc_sha256},disk.event_cursor.workspace_id);
    expect(result.current.recoveryDrafts.map(d=>d.content)).toEqual(["tab B"]);
    unmount();
    const other = mount();
    act(()=>other.result.current.applyServerDocument({...snapshot,
      event_cursor:{...snapshot.event_cursor,workspace_id:"b".repeat(16)}},first,false));
    expect(other.result.current.recoveryDrafts).toHaveLength(0);
    other.unmount();
  } finally { vi.useRealTimers(); }
});

it("keeps newer typing during save and rejects stale snapshots and misdirected ACKs", async () => {
  let finish!: (res: typeof saved) => void;
  vi.spyOn(api,"saveDocument").mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve;}))
    .mockResolvedValueOnce({...saved,file_path:second});
  vi.spyOn(api,"documentOutline").mockResolvedValue({ok:true,sections:[]});
  const {result,unmount} = mount();
  act(()=>result.current.applyServerDocument(snapshot,first,false));
  act(()=>result.current.handleChangeMarkdown("version A"));
  let request!: Promise<boolean>;
  act(()=>{request = result.current.flushSave();});
  act(()=>result.current.handleChangeMarkdown("version B"));
  await act(async()=>{finish(saved); await request;});
  act(()=>result.current.applyServerDocument(snapshot,first,true));
  expect(result.current.editorMarkdown).toBe("version B");
  expect(result.current.isDirtyRef.current).toBe(true);
  await act(async()=>{expect(await result.current.flushSave()).toBe(false);});
  expect(result.current.saveError?.code).toBe("ERR_DOC_PATH_INVALID");
  expect(JSON.stringify(localStorage)).toContain("version B");
  unmount();
});

it("answers the desktop only after flush and refuses to exit on failed save", async () => {
  let flush!: () => Promise<boolean>;
  window.paperflowWorkbench = {
    openPapilot:vi.fn(),
    onSaveRequest:cb=>{flush=cb;return ()=>{};},
  };
  try {
    const save = vi.spyOn(api,"saveDocument").mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(saved);
    vi.spyOn(api,"documentOutline").mockResolvedValue({ok:true,sections:[]});
    const {result,unmount} = mount();
    act(()=>result.current.applyServerDocument(snapshot,first,false));
    act(()=>result.current.handleChangeMarkdown("typed"));
    await act(async()=>{expect(await flush()).toBe(false);});
    expect(JSON.stringify(localStorage)).toContain("typed");
    await act(async()=>{expect(await flush()).toBe(true);});
    expect(save).toHaveBeenCalledTimes(2);
    expect(JSON.stringify(localStorage)).not.toContain("typed");
    unmount();
  } finally { delete window.paperflowWorkbench; }
});
