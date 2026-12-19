import { expect, it } from "vitest";
import { confirmationFor, displayReceiver, withinConfirmation } from "../lib/sendConfirmation";

const selection = (end: number) => ({ selection: { start: 0, end }, section_id: "s" });
const preview = {
  runner: "opencode" as const, receiver: "local", model: "route/a", receiver_revision: "v",
  target_files: ["a.md"], scope: selection(50), prompt: "private prose",
};
it("keeps only a bounded confirmation and checks the receiver, file and read policy", () => {
  const last = confirmationFor(preview);
  expect(JSON.stringify(last)).not.toContain(preview.prompt);
  expect(withinConfirmation(null, preview)).toBe(false);
  expect(withinConfirmation(last, { ...preview, scope: selection(75) })).toBe(true);
  for (const change of [
    { receiver_revision: "new" }, { receiver_revision: undefined }, { model: "route/b" },
    { target_files: ["b.md"] }, { scope: selection(101) }, { scope: {} },
    { scope: { ...selection(50), deny_extra_reads: true } }, { scope: { section_id: "s" } },
  ]) expect(withinConfirmation(last, { ...preview, ...change })).toBe(false);
});

it("shows a safe compatible endpoint without credentials, query, fragment or local CLI paths", () => {
  expect(displayReceiver("openai_compat", "https://one.example/v1/chat/completions"))
    .toBe("https://one.example/v1/chat/completions");
  const unsafe = "https://user:demo-password@two.example:9443/v1/chat/completions?api_key=demo-token#frag";
  const shown = displayReceiver("openai_compat", unsafe);
  expect(shown).toBe("https://two.example:9443/v1/chat/completions");
  expect(shown).not.toContain("user");
  expect(shown).not.toContain("demo-password");
  expect(shown).not.toContain("api_key");
  expect(displayReceiver("openai_compat", "unconfigured")).toBe("未配置服务地址");
  expect(displayReceiver("codex", "C:\\Users\\private\\codex.exe")).toBe("本机程序");
  expect(displayReceiver("claude_code", "unavailable")).toBe("本机程序不可用");
});
