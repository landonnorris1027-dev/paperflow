import { contextBridge, ipcRenderer } from "electron";

contextBridge.exposeInMainWorld("paperflowWorkbench", {
  openPapilot: (migrationId: string) => ipcRenderer.invoke("paperflow:papilot-open", migrationId),
});
