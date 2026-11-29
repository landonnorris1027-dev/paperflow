type SelectorState = {
  busy: boolean;
  error: string;
  log: string;
  retry: boolean;
};

declare const paperflowDesktop: {
  readState(): Promise<SelectorState>;
  choose(): Promise<void>;
  retry(): Promise<void>;
  showLog(): Promise<void>;
  onState(callback: (state: SelectorState) => void): void;
};

const choose = document.querySelector<HTMLButtonElement>("#choose")!;
const retry = document.querySelector<HTMLButtonElement>("#retry")!;
const log = document.querySelector<HTMLButtonElement>("#log")!;
const progress = document.querySelector<HTMLProgressElement>("#progress")!;
const errorText = document.querySelector<HTMLElement>("#error")!;
const logPath = document.querySelector<HTMLElement>("#log-path")!;

function update(state: SelectorState): void {
  choose.disabled = state.busy;
  retry.disabled = state.busy;
  retry.hidden = !state.retry;
  progress.hidden = !state.busy;
  log.hidden = !state.error;
  if (errorText.textContent !== state.error) errorText.textContent = state.error;
  logPath.textContent = state.error ? state.log : "";
}

paperflowDesktop.onState(update);
void paperflowDesktop.readState().then(update);
choose.addEventListener("click", () => { void paperflowDesktop.choose(); });
retry.addEventListener("click", () => { void paperflowDesktop.retry(); });
log.addEventListener("click", () => { void paperflowDesktop.showLog(); });
