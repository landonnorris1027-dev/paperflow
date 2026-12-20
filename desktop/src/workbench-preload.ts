import { contextBridge, ipcRenderer } from "electron";

contextBridge.exposeInMainWorld("paperflowWorkbench", {
  openPapilot: (migrationId: string) => ipcRenderer.invoke("paperflow:papilot-open", migrationId),
  chooseWorkspace: () => ipcRenderer.invoke("paperflow:choose-workspace"),
  drafts: () => {
    const result = ipcRenderer.sendSync("paperflow:drafts");
    if (!Array.isArray(result)) throw new Error("无法读取恢复草稿。");
    return result;
  },
  draft: (id: string, content: string | null) =>
    ipcRenderer.sendSync("paperflow:drafts", id, content) === true,
  readWritingPreferences: () =>
    ipcRenderer.sendSync("paperflow:writing-preferences"),
  writeWritingPreferences: (preferences: unknown) =>
    ipcRenderer.sendSync("paperflow:writing-preferences", preferences) === true,
  onSaveRequest: (save: () => Promise<boolean>) => {
    const listener = async (_: Electron.IpcRendererEvent, token: string) => {
      let saved = false;
      try { saved = await save() === true; }
      finally { ipcRenderer.send("paperflow:saved", token, saved); }
    };
    ipcRenderer.on("paperflow:save", listener);
    return () => ipcRenderer.removeListener("paperflow:save", listener);
  },
});
