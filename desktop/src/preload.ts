import { contextBridge, ipcRenderer } from "electron";

contextBridge.exposeInMainWorld("paperflowDesktop", {
  readState: () => ipcRenderer.invoke("desktop:state"),
  choose: () => ipcRenderer.invoke("desktop:choose"),
  retry: () => ipcRenderer.invoke("desktop:retry"),
  showLog: () => ipcRenderer.invoke("desktop:log"),
  onState: (callback: (state: unknown) => void) => {
    ipcRenderer.on("desktop:state", (_event, state) => callback(state));
  },
});
