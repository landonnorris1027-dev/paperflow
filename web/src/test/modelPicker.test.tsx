import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import { ModelPicker } from "../components/workbench/inspector/ModelPicker";
import type { AgentRunnerOption } from "../api/types";

const runners: AgentRunnerOption[] = [
  { runner: "opencode", label: "OpenCode", models: [], available: true },
  { runner: "antigravity", label: "Antigravity", models: [], available: true },
  { runner: "cursor", label: "Cursor", models: [], available: false, discovered: true, identity: "mismatch" },
];
const catalog = {
  entries: [
    {
      runner: "opencode" as const, label: "OpenCode", status: "available",
      models: [
        { id: "relay/a/test", label: "A example", efforts: ["none", "low", "high", "max"], variants: {} },
        { id: "relay/b/test", label: "B example", efforts: ["high", "xhigh"], variants: {} },
      ],
    },
    {
      runner: "antigravity" as const, label: "Antigravity", status: "available",
      models: [
        { id: "group", label: "Merged", efforts: ["low", "xhigh"], variants: { low: "model-low", xhigh: "model-xhigh" } },
      ],
    },
  ],
};

describe("ModelPicker", () => {
  beforeEach(() => { vi.spyOn(api, "agentModelCatalog").mockResolvedValue(catalog); });
  afterEach(() => { vi.restoreAllMocks(); });
  it("keeps runner identity, channel search and strength in the compact trigger", async () => {
    const onSelect = vi.fn();
    render(<ModelPicker compact runner="opencode" model="relay/a/test" effort="high"
      runners={runners} workspaceKey="compact" onSelect={onSelect} />);
    const trigger = screen.getByRole("button", { name: /^选择智能体与模型/ });
    expect(trigger.querySelector("img")).toHaveAttribute("src", "/assets/providers/opencode-light.svg");
    expect(trigger).toHaveTextContent("High");
    expect(screen.queryByRole("button", { name: "思考强度" })).toBeNull();
    fireEvent.click(trigger);
    const panel = within(screen.getByRole("dialog", { name: "智能体和模型" }));
    await panel.findByText("B example");
    fireEvent.change(panel.getByLabelText("搜索模型或渠道"), { target: { value: "relay/a" } });
    fireEvent.click(panel.getByRole("button", { name: "Max" }));
    expect(onSelect).toHaveBeenCalledWith("opencode", "relay/a/test", "max");
  });
  async function show() {
    const onSelect = vi.fn();
    const view = render(<ModelPicker runners={runners} runner="opencode" model="relay/a/test"
      onSelect={onSelect} workspaceKey="example-1" />);
    const trigger = screen.getByRole("button", { name: /^选择智能体与模型/ });
    fireEvent.click(trigger);
    const panel = within(screen.getByRole("dialog", { name: "智能体和模型" }));
    await panel.findByText("B example");
    return { panel, onSelect, trigger, view };
  }
  it("keeps explicit none distinct from default, persists by route and workspace", async () => {
    const { panel, onSelect, view } = await show();
    expect(panel.queryByRole("button", { name: "Cursor" })).toBeNull();
    fireEvent.click(panel.getByRole("button", { name: "收藏 relay/a/test" }));
    fireEvent.click(panel.getByRole("button", { name: "None" }));
    expect(onSelect).toHaveBeenCalledWith("opencode", "relay/a/test", "none");
    view.unmount();
    const restored = vi.fn();
    const next = render(<ModelPicker runner="opencode" model="" onSelect={restored}
      runners={runners} workspaceKey="example-1" />);
    expect(restored).toHaveBeenCalledWith("opencode", "relay/a/test", "none");
    next.unmount();
    restored.mockClear();
    render(<ModelPicker runner="opencode" model="" onSelect={restored} runners={runners} workspaceKey="example-2" />);
    expect(restored).not.toHaveBeenCalled();
  });
  it("searches by complete ID, updates effort menu and restores focus", async () => {
    const { panel, trigger, onSelect } = await show();
    const input = panel.getByRole("searchbox");
    fireEvent.change(input, { target: { value: "relay/b" } });
    expect(panel.queryByRole("button", { name: "None" })).toBeNull();
    fireEvent.click(panel.getByRole("button", { name: "Extra High" }));
    expect(onSelect).toHaveBeenCalledWith("opencode", "relay/b/test", "xhigh");
    expect(trigger).toHaveFocus();
    fireEvent.click(trigger);
    fireEvent.keyDown(screen.getByRole("searchbox"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });
  it("maps effort to a concrete variant without silently choosing the first", async () => {
    const { panel, onSelect } = await show();
    fireEvent.click(panel.getByRole("button", { name: "Antigravity" }));
    fireEvent.click(panel.getByRole("button", { name: "Merged" }));
    expect(onSelect).not.toHaveBeenCalled();
    fireEvent.click(panel.getByRole("button", { name: "Extra High" }));
    expect(onSelect).toHaveBeenCalledWith("antigravity", "model-xhigh", "xhigh");
  });
  it("waits for resolved runner options before restoring saved choice", () => {
    const workspace = "restore-case";
    const hash = Array.from(workspace).reduce(
      (h, c) => BigInt.asUintN(64, (h ^ BigInt(c.codePointAt(0)!)) * 1099511628211n),
      14695981039346656037n,
    ).toString(16);
    const key = `paperflow.picker.v1:workspace:${hash}`;
    localStorage.setItem(key, JSON.stringify({
      favorites: [], recent: [], strengths: {},
      last: [{ runner: "opencode", model: "relay/a/test", effort: "high" }],
    }));
    try {
      const onSelect = vi.fn();
      const pending: AgentRunnerOption[] = [
        { runner: "opencode", label: "OpenCode", available: true, identity: "pending", models: [] },
      ];
      const resolved: AgentRunnerOption[] = [
        { runner: "opencode", label: "OpenCode", available: true, identity: "verified", models: [] },
      ];
      const view = render(<ModelPicker runners={pending} runner="opencode" model="" onSelect={onSelect}
        workspaceKey={workspace} />);
      expect(onSelect).not.toHaveBeenCalled();
      view.rerender(<ModelPicker runners={resolved} runner="opencode" model="" onSelect={onSelect}
        workspaceKey={workspace} />);
      expect(onSelect).toHaveBeenCalledWith("opencode", "relay/a/test", "high");
      view.unmount();
    } finally {
      localStorage.removeItem(key);
    }
  });
  it("returns focus to the effort trigger when its panel closes", () => {
    const view = render(<ModelPicker runners={runners} runner="opencode" model="relay/a/test"
      onSelect={vi.fn()} workspaceKey="focus-case" />);
    const effort = screen.getByRole("button", { name: "思考强度" });
    fireEvent.click(effort);
    expect(screen.getByRole("dialog", { name: "智能体和模型" })).toBeTruthy();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(effort).toHaveFocus();
    view.unmount();
  });
  it("does not overwrite a retry or silently pick a replacement on refresh", async () => {
    const { panel, onSelect } = await show();
    await waitFor(() => expect(panel.getByLabelText("刷新模型目录")).toBeEnabled());
    vi.mocked(api.agentModelCatalog).mockRejectedValueOnce(new Error("offline"));
    fireEvent.click(panel.getByLabelText("刷新模型目录"));
    await panel.findByText(/目录刷新失败/);
    expect(onSelect).not.toHaveBeenCalled();
    fireEvent.click(panel.getByRole("button", { name: "跟随默认" }));
    expect(onSelect).toHaveBeenCalledWith("opencode", "relay/a/test", null);
  });
  it("does not restore remembered choices while discovery is still pending", () => {
    const key = "example-pending";
    const hash = Array.from(key).reduce(
      (h, c) => BigInt.asUintN(64, (h ^ BigInt(c.codePointAt(0)!)) * 1099511628211n),
      14695981039346656037n,
    ).toString(16);
    localStorage.setItem(
      "paperflow.picker.v1:workspace:" + hash,
      JSON.stringify({
        favorites: [], recent: [],
        last: [{ runner: "opencode", model: "relay/a/test", effort: "high" }],
        strengths: {},
      }),
    );
    const pending: AgentRunnerOption[] = [
      { runner: "opencode", label: "OpenCode", available: true, identity: "pending", models: [] },
    ];
    const restored = vi.fn();
    const view = render(<ModelPicker runners={pending} runner="opencode" model="" onSelect={restored}
      workspaceKey={key} />);
    expect(restored).not.toHaveBeenCalled();
    view.rerender(<ModelPicker runners={runners} runner="opencode" model="" onSelect={restored}
      workspaceKey={key} />);
    expect(restored).toHaveBeenCalledWith("opencode", "relay/a/test", "high");
    localStorage.clear();
  });
  it("returns focus to the effort trigger after closing the parameters view", async () => {
    render(<ModelPicker runners={runners} runner="opencode" model="relay/a/test"
      onSelect={vi.fn()} workspaceKey="example-effort-focus" />);
    const trigger = screen.getByRole("button", { name: /^选择智能体与模型/ });
    fireEvent.click(trigger);
    await screen.findByText("B example");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(trigger).toHaveFocus();
    const effort = document.querySelector("button.pf-effort") as HTMLButtonElement;
    fireEvent.click(effort);
    await screen.findByText("B example");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(effort).toHaveFocus();
  });
});
