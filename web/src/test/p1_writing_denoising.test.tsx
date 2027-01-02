import type { ComponentProps } from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api } from "../api/client";
import type {
  AuditCounts,
  BlockDiffDocument,
  DocumentSnapshot,
  EventCursor,
  FigureRecord,
  SlotRow,
  WorkspaceSnapshot,
} from "../api/types";
import { DocumentCanvas } from "../components/workbench/DocumentCanvas";
import { LeftSidebar } from "../components/workbench/LeftSidebar";
import { TypographyProvider } from "../lib/typography";
import { formatOutlineLabel, hasOutlineNumberPrefix } from "../lib/uiText";

const CURSOR: EventCursor = {
  workspace_id: "0123456789abcdef",
  server_epoch: "epoch-p1-1",
  event_id: 3,
};

const JARGON_REGEX =
  /\bslot\b|槽位|\bE1\b|\bE2\b|\bmanifest\b|ERR_MANIFEST_CHANGED|\bpf doctor\b|\bsqlite-vec\b|\bFastEmbed\b|\bMCP\b/i;
const EMOJI_REGEX = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{26FF}\u{2700}-\u{27BF}]/u;

type MatchMediaChangeListener = (event: { matches: boolean; media: string }) => void;

function installControllableMatchMedia(initialDocked: boolean) {
  let matches = initialDocked;
  const changeListeners = new Set<MatchMediaChangeListener>();
  const legacyListeners = new Set<MatchMediaChangeListener>();
  const mediaQueryList = {
    get matches() {
      return matches;
    },
    media: "(min-width: 1024px)",
    onchange: null,
    addEventListener: (_type: string, listener: EventListenerOrEventListenerObject) => {
      if (typeof listener === "function") {
        changeListeners.add(listener as unknown as MatchMediaChangeListener);
      }
    },
    removeEventListener: (_type: string, listener: EventListenerOrEventListenerObject) => {
      if (typeof listener === "function") {
        changeListeners.delete(listener as unknown as MatchMediaChangeListener);
      }
    },
    addListener: (listener: MatchMediaChangeListener) => {
      legacyListeners.add(listener);
    },
    removeListener: (listener: MatchMediaChangeListener) => {
      legacyListeners.delete(listener);
    },
    dispatchEvent: vi.fn(),
  };
  const original = window.matchMedia;
  window.matchMedia = vi.fn((query: string) => {
    if (query.includes("min-width: 1024px")) {
      return mediaQueryList as unknown as MediaQueryList;
    }
    return { ...mediaQueryList, matches: false } as unknown as MediaQueryList;
  }) as unknown as typeof window.matchMedia;
  return {
    setDocked(next: boolean) {
      matches = next;
      const event = { matches: next, media: mediaQueryList.media };
      for (const listener of changeListeners) listener(event);
      for (const listener of legacyListeners) listener(event);
      window.dispatchEvent(new Event("resize"));
    },
    restore() {
      window.matchMedia = original;
    },
  };
}

afterEach(() => {
  vi.restoreAllMocks();
  window.localStorage.clear();
});

function makeWorkspace(overrides: Partial<WorkspaceSnapshot> = {}): WorkspaceSnapshot {
  return {
    ok: true,
    name: "P1 降噪测试工作区",
    path: "D:/p1-workspace",
    initialized: true,
    document_available: true,
    database: {
      status: "ok",
      exists: true,
      path: ".paperflow/state.sqlite",
      schema_version: "1",
      embedding_model: "bge-small",
      embedding_dim: 384,
      journal_mode: "wal",
      integrity: "ok",
      tables: [],
      error: null,
    },
    outline: {
      status: "ok",
      exists: true,
      path: "manuscript/paper.md",
      draft_file: null,
      slot_count: 0,
      baseline: {
        status: "match",
        exists: true,
        path: ".paperflow/outline_baseline.json",
        protected_text_sha256: "abc",
        approved_protected_text_sha256: "abc",
        reason: "",
      },
      error: null,
    },
    warnings: [],
    ...overrides,
  };
}

function makeSlot(overrides: Partial<SlotRow> = {}): SlotRow {
  return {
    slot_id: "slot-1",
    language: "zh",
    unit: "characters",
    count: 12,
    budget: 450,
    limit: 450,
    content_hash: "hash-1",
    topic_sentence: "研究背景。",
    closing_bridge: "下一节讨论方法。",
    allowed_refs: [],
    citations: [],
    citations_outside_allowed_refs: [],
    body: "",
    fence_ok: true,
    error: null,
    ...overrides,
  };
}

function makeFigure(overrides: Partial<FigureRecord> = {}): FigureRecord {
  return {
    fig_key: "fig:study_framework",
    file_path: "figures/study_framework.png",
    original_filename: "study_framework.png",
    caption: "研究设计与变量关系框架图",
    mime_type: "image/png",
    width: 1200,
    height: 800,
    dpi_x: 300,
    dpi_y: 300,
    file_size: 2048,
    gallery_order: 0,
    display_number: 1,
    ai_summary: "",
    created_at: "2026-12-01T09:00:00Z",
    updated_at: "2026-12-01T09:00:00Z",
    ...overrides,
  };
}

function makeSidebarProps(
  overrides: Partial<ComponentProps<typeof LeftSidebar>> = {},
): ComponentProps<typeof LeftSidebar> {
  return {
    open: true,
    onClose: vi.fn(),
    tab: "outline",
    onChangeTab: vi.fn(),
    workspace: makeWorkspace(),
    engineReady: true,
    doctorError: false,
    docSections: [],
    sections: [],
    selectedSectionId: null,
    onSelectSection: vi.fn(),
    onInspectSection: vi.fn(),
    references: [],
    signedCitationKeys: [],
    assets: [],
    materialsLoading: false,
    referencesError: null,
    assetsError: null,
    onRetryMaterials: vi.fn(),
    onOpenSearch: vi.fn(),
    agentTasks: [],
    selectedTaskId: null,
    onSelectAgentTask: vi.fn(),
    onAbortAgentTask: vi.fn().mockResolvedValue(undefined),
    onOpenDiffForTask: vi.fn(),
    trackedJobs: [],
    activeJobId: null,
    onOpenReference: vi.fn(),
    onOpenAsset: vi.fn(),
    onOpenFigureEmpty: vi.fn(),
    onOpenJob: vi.fn(),
    onLookupJob: vi.fn().mockResolvedValue(undefined),
    jobLookupError: null,
    jobLookupBusy: false,
    onOpenSettings: vi.fn(),
    onOpenLibrarySettings: vi.fn(),
    ...overrides,
  };
}

function makeDocState(overrides: Partial<DocumentSnapshot> = {}): DocumentSnapshot {
  return {
    ok: true,
    source_mode: "v2_manuscript",
    read_only: false,
    migration_available: false,
    file_path: "manuscript/paper.md",
    files: ["manuscript/paper.md"],
    content: "<!-- pf:sec=sec-intro -->\n## 1. 引言\n\n正文段落。\n",
    doc_sha256: "a".repeat(64),
    head_commit: "1".repeat(40),
    pending_diff_count: 0,
    sections: [
      {
        section_id: "sec-intro",
        title: "1. 引言",
        file_path: "manuscript/paper.md",
        level: 2,
        start_line: 1,
        end_line: 4,
      },
      {
        section_id: "sec-methods",
        title: "第二章 数据与研究方法",
        file_path: "manuscript/paper.md",
        level: 2,
        start_line: 5,
        end_line: 8,
      },
      {
        section_id: "sec-results",
        title: "研究结论与局限",
        file_path: "manuscript/paper.md",
        level: 2,
        start_line: 9,
        end_line: 12,
      },
    ],
    event_cursor: CURSOR,
    ...overrides,
  };
}

function makeCanvasProps(
  overrides: Partial<ComponentProps<typeof DocumentCanvas>> = {},
): ComponentProps<typeof DocumentCanvas> {
  return {
    workspace: makeWorkspace(),
    docState: makeDocState(),
    activeFilePath: "manuscript/paper.md",
    editorMarkdown: "## 1. 引言\n\n正文段落。\n",
    editorDocKey: "p1-doc-1",
    saveStatus: "saved",
    saveError: null,
    conflictDocSha256: null,
    pendingDiffs: [],
    diffBusy: false,
    historyCommits: [],
    onSelectFile: vi.fn(),
    onChangeMarkdown: vi.fn(),
    onSaveNow: vi.fn(),
    onReloadLatest: vi.fn(),
    onForceOverwrite: vi.fn(),
    onMigrateV1ToV2: vi.fn().mockResolvedValue(undefined),
    onSelectionChange: vi.fn(),
    onAcceptHunk: vi.fn().mockResolvedValue(undefined),
    onRejectHunk: vi.fn().mockResolvedValue(undefined),
    onCommentHunk: vi.fn().mockResolvedValue(undefined),
    onUndoCommit: vi.fn().mockResolvedValue(undefined),
    onLoadHistory: vi.fn().mockResolvedValue(undefined),
    sections: [],
    verifiedSections: null,
    selectedSectionId: "sec-intro",
    loading: false,
    loadError: null,
    onSelectSection: vi.fn(),
    onInspectSection: vi.fn(),
    onClickCitation: vi.fn(),
    onRefresh: vi.fn(),
    onOpenSettings: vi.fn(),
    ...overrides,
  };
}

describe("P1 writing denoising", () => {
  it("deduplicates outline labels only when the title already carries a numbering prefix", () => {
    const numbered = [
      "1. 引言",
      "1.引言",
      "1.1 问题定义",
      "1.1研究背景",
      "2.3.1 方法",
      "2.3.1方法",
      "1、背景",
      "第二章 数据",
      "第 2 节 讨论",
      "第2章 方法",
      "Chapter 1 Introduction",
      "Section 2 Methods",
      "Chapter 1",
    ];
    for (const title of numbered) {
      expect(hasOutlineNumberPrefix(title)).toBe(true);
      expect(formatOutlineLabel(title, 4)).toBe(title);
    }

    expect(formatOutlineLabel("1.引言", 0)).toBe("1.引言");
    expect(formatOutlineLabel("1.1研究背景", 0)).toBe("1.1研究背景");
    expect(formatOutlineLabel("2.3.1方法", 0)).toBe("2.3.1方法");
    expect(formatOutlineLabel("研究结论与局限", 4)).toBe("5. 研究结论与局限");
    expect(formatOutlineLabel("2024 年研究现状", 0)).toBe("1. 2024 年研究现状");
    expect(hasOutlineNumberPrefix("2024 年研究现状")).toBe(false);
    expect(formatOutlineLabel("3D 打印", 0)).toBe("1. 3D 打印");
    expect(hasOutlineNumberPrefix("3D 打印")).toBe(false);
    expect(formatOutlineLabel("1.5% 提升", 0)).toBe("1. 1.5% 提升");
    expect(hasOutlineNumberPrefix("1.5% 提升")).toBe(false);
    expect(formatOutlineLabel("  ", 2)).toBe("3.");
  });

  it("renders deduplicated outline labels for both v2 docSections and v1 sections without mutating titles", () => {
    const v2Sections = [
      {
        section_id: "sec-intro",
        title: "1. 引言与研究背景",
        file_path: "manuscript/paper.md",
        level: 2,
        start_line: 1,
        end_line: 3,
      },
      {
        section_id: "sec-problem",
        title: "1.1研究背景",
        file_path: "manuscript/paper.md",
        level: 3,
        start_line: 4,
        end_line: 6,
      },
      {
        section_id: "sec-methods",
        title: "第二章 数据与研究方法",
        file_path: "manuscript/paper.md",
        level: 2,
        start_line: 7,
        end_line: 9,
      },
      {
        section_id: "sec-results",
        title: "3. 实证结果分析",
        file_path: "manuscript/paper.md",
        level: 2,
        start_line: 10,
        end_line: 12,
      },
      {
        section_id: "sec-conclusion",
        title: "研究结论与局限",
        file_path: "manuscript/paper.md",
        level: 2,
        start_line: 13,
        end_line: 15,
      },
    ];

    const onSelectV2 = vi.fn();
    const onInspectV2 = vi.fn();
    const { rerender } = render(
      <LeftSidebar
        {...makeSidebarProps({
          docSections: v2Sections,
          onSelectSection: onSelectV2,
          onInspectSection: onInspectV2,
        })}
      />,
    );

    const intro = screen.getByRole("button", { name: "1. 引言与研究背景" });
    expect(intro).toHaveAttribute("title", "1. 引言与研究背景 (manuscript/paper.md)");
    expect(screen.getByRole("button", { name: "1.1研究背景" })).toHaveAttribute(
      "title",
      "1.1研究背景 (manuscript/paper.md)",
    );
    expect(screen.getByRole("button", { name: "第二章 数据与研究方法" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "3. 实证结果分析" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "5. 研究结论与局限" })).toBeInTheDocument();
    expect(screen.queryByText("1. 1. 引言与研究背景")).not.toBeInTheDocument();
    expect(screen.queryByText("1. 1.1研究背景")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "使用 AI 起草或查看 5. 研究结论与局限" })).toBeInTheDocument();

    fireEvent.click(intro);
    expect(onSelectV2).toHaveBeenCalledWith("sec-intro", "manuscript/paper.md");
    fireEvent.click(screen.getByRole("button", { name: "1.1研究背景" }));
    expect(onSelectV2).toHaveBeenCalledWith("sec-problem", "manuscript/paper.md");
    fireEvent.click(screen.getByRole("button", { name: "使用 AI 起草或查看 5. 研究结论与局限" }));
    expect(onInspectV2).toHaveBeenCalledWith("sec-conclusion", "ai");

    const onSelectV1 = vi.fn();
    const onInspectV1 = vi.fn();
    rerender(
      <LeftSidebar
        {...makeSidebarProps({
          docSections: [],
          sections: [
            makeSlot({ slot_id: "s1", topic_sentence: "第二章 数据" }),
            makeSlot({ slot_id: "s2", topic_sentence: "研究结论" }),
          ],
          onSelectSection: onSelectV1,
          onInspectSection: onInspectV1,
        })}
      />,
    );

    expect(screen.getByRole("button", { name: "第二章 数据" })).toHaveAttribute("title", "第二章 数据");
    expect(screen.getByRole("button", { name: "2. 研究结论" })).toHaveAttribute("title", "2. 研究结论");
    expect(screen.queryByText("1. 第二章 数据")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "第二章 数据" }));
    expect(onSelectV1.mock.calls[0]?.[0]).toBe("s1");
    fireEvent.click(screen.getByRole("button", { name: "使用 AI 起草或查看 2. 研究结论" }));
    expect(onInspectV1).toHaveBeenCalledWith("s2", "ai");
  });

  it("converges the PDF header to one search entry and keeps figure captions primary with stable keys secondary", async () => {
    const statusSpy = vi.spyOn(api, "searchStatus").mockResolvedValue({
      ok: true,
      offline: true,
      model_loaded: false,
      loaded_model: null,
      idle_unload_seconds: 300,
      last_job: null,
      index: {
        state: "ready",
        ready: true,
        model_name: "bge-small",
        dimension: 384,
        table_dimension: 384,
        chunk_target_chars: 800,
        chunk_overlap_chars: 120,
        chunk_config_version: "1",
        chunks: 12,
        vectors: 12,
        pages: 6,
        references: 1,
        updated_at: "2026-12-01T10:00:00Z",
      },
    });
    const onOpenSearch = vi.fn();
    const onReorderFigures = vi.fn().mockResolvedValue(undefined);
    const figures = [
      makeFigure(),
      makeFigure({
        fig_key: "fig:walk_trend",
        file_path: "figures/walk_trend.svg",
        original_filename: "walk_trend.svg",
        caption: "不同可达性分位组的步行比例变化",
        mime_type: "image/svg+xml",
        gallery_order: 1,
        display_number: 2,
      }),
    ];

    const media = installControllableMatchMedia(true);
    try {
      render(
        <LeftSidebar
          {...makeSidebarProps({
            tab: "sources",
            onOpenSearch,
            references: [{ cite_key: "zhang2024parks", title: "Urban Park Accessibility", year: 2024, page_count: 18 }],
            figures,
            onReorderFigures,
            onInsertFigure: vi.fn(),
            onAttachFigure: vi.fn(),
          })}
        />,
      );

      expect(screen.queryByText("快捷检索")).not.toBeInTheDocument();
      const header = screen.getByRole("region", { name: "文献库 (PDF)" });
      expect(within(header).getByRole("button", { name: "检索" })).toHaveAttribute(
        "aria-expanded",
        "false",
      );
      expect(within(header).getByRole("button", { name: "导入" })).toBeInTheDocument();

      fireEvent.click(within(header).getByRole("button", { name: "检索" }));
      expect(within(header).getByRole("button", { name: "收起" })).toHaveAttribute(
        "aria-expanded",
        "true",
      );
      expect(await screen.findByText("检索关键词或论断语义")).toBeInTheDocument();
      expect(await screen.findByText("全部文献 (1)")).toBeInTheDocument();
      expect(await screen.findByText("索引就绪")).toBeInTheDocument();
      await waitFor(() => expect(statusSpy).toHaveBeenCalled());
      expect(onOpenSearch).not.toHaveBeenCalled();

      fireEvent.click(within(header).getByRole("button", { name: "收起" }));
      expect(within(header).getByRole("button", { name: "检索" })).toBeInTheDocument();
      expect(screen.queryByText("检索关键词或论断语义")).not.toBeInTheDocument();

      const figureRegion = screen.getByRole("region", { name: "论文图片库" });
      expect(within(figureRegion).getByText("Fig. 1")).toBeInTheDocument();
      expect(within(figureRegion).getByText("Fig. 2")).toBeInTheDocument();
      const caption = within(figureRegion).getByText("研究设计与变量关系框架图");
      expect(caption).toHaveAttribute("title", "研究设计与变量关系框架图");
      expect(caption.className).toContain("text-[11.5px]");
      const key = within(figureRegion).getByText("fig:study_framework");
      expect(key.className).toContain("font-mono");
      expect(key.className).toContain("text-[10px]");
      expect(caption.compareDocumentPosition(key) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(within(figureRegion).getByRole("button", { name: "上移 fig:walk_trend" })).toBeInTheDocument();
      expect(within(figureRegion).getByRole("button", { name: "下移 fig:study_framework" })).toBeInTheDocument();
      expect(within(figureRegion).getByRole("button", { name: "删除 fig:study_framework" })).toBeInTheDocument();
      expect(within(figureRegion).getByRole("button", { name: "插入正文 fig:study_framework" })).toBeInTheDocument();
      expect(within(figureRegion).getByRole("button", { name: "引用给 AI fig:study_framework" })).toBeInTheDocument();

      fireEvent.click(within(figureRegion).getByRole("button", { name: "上移 fig:walk_trend" }));
      await waitFor(() =>
        expect(onReorderFigures).toHaveBeenCalledWith(["fig:walk_trend", "fig:study_framework"]),
      );

      // Expanded inline search must collapse cleanly when the window narrows below the dock breakpoint.
      fireEvent.click(within(header).getByRole("button", { name: "检索" }));
      expect(await screen.findByText("检索关键词或论断语义")).toBeInTheDocument();
      expect(within(header).getByRole("button", { name: "收起" })).toHaveAttribute(
        "aria-expanded",
        "true",
      );

      act(() => {
        media.setDocked(false);
      });

      expect(screen.queryByText("检索关键词或论断语义")).not.toBeInTheDocument();
      expect(within(header).queryByRole("button", { name: "收起" })).not.toBeInTheDocument();
      const narrowSearchButton = within(header).getByRole("button", { name: "检索" });
      expect(narrowSearchButton).not.toHaveAttribute("aria-expanded");
      fireEvent.click(narrowSearchButton);
      expect(onOpenSearch).toHaveBeenCalledTimes(1);
      expect(screen.queryByText("检索关键词或论断语义")).not.toBeInTheDocument();
    } finally {
      media.restore();
    }
  });

  it("renders concise status counts, clickable audit capsule, pending Diff indicator, and honest empty status", async () => {
    const onOpenAuditEvidence = vi.fn();
    const auditCounts: AuditCounts = { verified: 4, warning: 0, mismatch: 1, risk: 1 };
    const pendingDiff: BlockDiffDocument = {
      ok: true,
      task_id: "task-p1-diff",
      base_commit: "2".repeat(40),
      current_head_commit: "1".repeat(40),
      current_doc_sha256: "a".repeat(64),
      has_concurrent_user_edits: false,
      hunks: [
        {
          hunk_id: "hunk-1",
          file_path: "manuscript/paper.md",
          section_id: "sec-intro",
          op: "replace",
          before_start_line: 3,
          before_end_line: 3,
          after_start_line: 3,
          after_end_line: 3,
          before_markdown: "正文段落。",
          after_markdown: "修订后的正文段落。",
          unified_patch: "",
          status: "pending",
          comments: [],
        },
      ],
      event_cursor: CURSOR,
    };

    const { container, rerender } = render(
      <TypographyProvider>
        <DocumentCanvas
          {...makeCanvasProps({
            figures: [makeFigure(), makeFigure({ fig_key: "fig:walk_trend" })],
            auditCounts,
            onOpenAuditEvidence,
            pendingDiffs: [pendingDiff],
          })}
        />
      </TypographyProvider>,
    );

    const footer = screen.getByRole("contentinfo");
    expect(footer.className).toContain("h-[30px]");
    expect(footer.textContent).toContain("3 节");
    expect(footer.textContent).toContain("2 图");
    expect(footer.textContent).toContain("已保存");
    expect(footer.textContent).toContain("1 处待审阅 Diff");
    expect(footer.textContent).not.toContain("张插图");
    expect(footer.textContent).not.toContain("核验 4 通过");
    expect(within(footer).getByRole("button", { name: "重新读取" })).toHaveTextContent("刷新");

    const capsule = within(footer).getByRole("button", {
      name: "打开证据溯源：通过 4，冲突 1，风险 1",
    });
    expect(capsule).toHaveAttribute("title", "点击打开证据溯源（通过 4，冲突 1，风险 1）");
    fireEvent.click(capsule);
    expect(onOpenAuditEvidence).toHaveBeenCalledTimes(1);

    rerender(
      <TypographyProvider>
        <DocumentCanvas
          {...makeCanvasProps({
            auditCounts: { verified: 0, warning: 2, mismatch: 0, risk: 0 },
            onOpenAuditEvidence,
          })}
        />
      </TypographyProvider>,
    );
    expect(
      screen.getByRole("button", { name: "打开证据溯源：待复核 2" }),
    ).toBeInTheDocument();

    rerender(
      <TypographyProvider>
        <DocumentCanvas
          {...makeCanvasProps({
            auditCounts: { verified: 0, warning: 0, mismatch: 0, risk: 0 },
            onOpenAuditEvidence,
          })}
        />
      </TypographyProvider>,
    );
    expect(screen.queryByRole("button", { name: /打开证据溯源/ })).not.toBeInTheDocument();

    rerender(
      <TypographyProvider>
        <DocumentCanvas
          {...makeCanvasProps({
            workspace: makeWorkspace({
              initialized: false,
              document_available: false,
              database: { ...makeWorkspace().database, status: "missing", exists: false },
              outline: { ...makeWorkspace().outline, status: "missing", exists: false },
            }),
            docState: null,
            activeFilePath: null,
            editorMarkdown: "",
            auditCounts: undefined,
          })}
        />
      </TypographyProvider>,
    );

    const onboarding = screen.getByRole("region", { name: "开始一篇新论文" });
    expect(within(onboarding).getByText(/真实工作区也不会自动写入演示数据/)).toBeInTheDocument();
    expect(within(onboarding).getByRole("button", { name: "新建空白论文" })).toBeInTheDocument();
    expect(screen.queryByText(/城市公园可达性/)).not.toBeInTheDocument();
    expect(screen.queryByRole("article", { name: "论文正文画布" })).not.toBeInTheDocument();
    const emptyFooter = screen.getByRole("contentinfo");
    expect(emptyFooter.textContent).toContain("空工作区 · 未加载文稿");
    expect(container.querySelectorAll("[style]").length).toBe(0);
    expect(container.textContent ?? "").not.toMatch(JARGON_REGEX);
    expect(container.textContent ?? "").not.toMatch(EMOJI_REGEX);
  });
});
