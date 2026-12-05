import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Extension } from "@tiptap/core";
import { EditorContent, useEditor } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import { MessageSquarePlus, ShieldCheck, Sparkles } from "lucide-react";

import type { DocumentSection, ReviewAnnotation } from "../../api/types";
import {
  createEditorDiffsPlugin,
  editorDiffsKey,
  type EditorDiff,
  type EditorDiffWidget,
} from "../../lib/editorDiffs";
import { markdownSelection, updateMarkdown } from "../../lib/editorMarkdownSource";
import { createEditorSelectionPlugin, editorSelectionKey } from "../../lib/editorSelection";
import { markdownToTiptapHtml } from "../../lib/markdownDoc";
import { cn } from "../../lib/utils";

const InlineDiffs = Extension.create({
  name: "paperflowInlineDiffs",
  addProseMirrorPlugins: () => [createEditorDiffsPlugin()],
});

const SelectionAnchor = Extension.create({
  name: "paperflowSelectionAnchor",
  addProseMirrorPlugins: () => [createEditorSelectionPlugin()],
});

export const PfSectionAnchor = Extension.create({
  name: "pfSectionAnchor",
  addGlobalAttributes() {
    return [
      {
        types: ["heading", "paragraph"],
        attributes: {
          pfSec: {
            default: null,
            parseHTML: (element: HTMLElement) => element.getAttribute("data-pf-sec"),
            renderHTML: (attributes: Record<string, unknown>) =>
              typeof attributes.pfSec === "string" && attributes.pfSec
                ? {
                    "data-pf-sec": attributes.pfSec,
                    id: `paper-section-${attributes.pfSec}`,
                  }
                : {},
          },
        },
      },
    ];
  },
});

export interface EditorSelectionInfo {
  text: string;
  sectionId: string | null;
  start: number;
  end: number;
}

export function TiptapDocumentEditor({
  markdown,
  editable,
  docKey,
  diffs,
  sections,
  activeSelection,
  reviewAnnotations = [],
  focusedAnnotationId = null,
  focusAnnotationSeq = 0,
  renderDiff,
  onChangeMarkdown,
  onSaveNow,
  onSelectionChange,
  onActiveSectionChange,
  onOpenAnnotationComposer,
  onSelectionPolish,
  onSelectionVerify,
  onFocusAnnotation,
}: {
  markdown: string;
  editable: boolean;
  docKey: string;
  diffs: EditorDiff[];
  sections: DocumentSection[];
  activeSelection?: EditorSelectionInfo | null;
  reviewAnnotations?: ReviewAnnotation[];
  focusedAnnotationId?: string | null;
  focusAnnotationSeq?: number;
  renderDiff: (diff: EditorDiff) => ReactNode;
  onChangeMarkdown: (nextMarkdown: string) => void;
  onSaveNow: () => void;
  onSelectionChange: (selection: EditorSelectionInfo | null) => void;
  onActiveSectionChange: (sectionId: string | null) => void;
  onOpenAnnotationComposer?: (selection: EditorSelectionInfo) => void;
  onSelectionPolish?: (selection: EditorSelectionInfo) => void;
  onSelectionVerify?: (selection: EditorSelectionInfo) => void;
  onFocusAnnotation?: (annotationId: string) => void;
}) {
  const lastSerializedRef = useRef<string>(markdown);
  const lastDocKeyRef = useRef<string>(docKey);
  const suppressUpdateRef = useRef(false);
  const widgetContainers = useRef(new Map<string, HTMLDivElement>());
  const [widgets, setWidgets] = useState<EditorDiffWidget[]>([]);
  const [localSelection, setLocalSelection] = useState<EditorSelectionInfo | null>(null);
  const [popoverDismissed, setPopoverDismissed] = useState(false);
  const [isPointerSelecting, setIsPointerSelecting] = useState(false);
  const [flipX, setFlipX] = useState(false);
  const [flipY, setFlipY] = useState(false);
  const selAnchorRef = useRef<HTMLSpanElement | null>(null);
  if (!selAnchorRef.current && typeof document !== "undefined") {
    const el = document.createElement("span");
    el.className = "pf-sel-anchor";
    selAnchorRef.current = el;
  }
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const onFocusAnnotationRef = useRef(onFocusAnnotation);
  onFocusAnnotationRef.current = onFocusAnnotation;

  const effectiveSelection =
    activeSelection !== undefined ? activeSelection : localSelection;
  const selectionKey = effectiveSelection
    ? `${effectiveSelection.start}:${effectiveSelection.end}:${effectiveSelection.text}`
    : "";
  const lastSelectionKeyRef = useRef("");
  if (selectionKey !== lastSelectionKeyRef.current) {
    lastSelectionKeyRef.current = selectionKey;
    if (popoverDismissed) {
      setPopoverDismissed(false);
    }
  }

  const editor = useEditor({
    extensions: [StarterKit, PfSectionAnchor, InlineDiffs, SelectionAnchor],
    content: markdownToTiptapHtml(markdown),
    parseOptions: { preserveWhitespace: "full" },
    editable,
    injectCSS: false,
    editorProps: {
      attributes: {
        "aria-label": "论文连续正文编辑器",
        spellcheck: "false",
      },
      handleKeyDown: (_view, event) => {
        if (event.key === "Escape") {
          setPopoverDismissed(true);
        }
        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
          event.preventDefault();
          onSaveNow();
          return true;
        }
        return false;
      },
      handleDOMEvents: {
        mousedown: (_view, event) => {
          const target = event.target as Node | null;
          if (event.button === 0 && (!target || !popoverRef.current?.contains(target))) {
            setIsPointerSelecting(true);
          }
          return false;
        },
        click: (_view, event) => {
          const target = event.target as HTMLElement | null;
          const annEl = target?.closest?.("[data-pf-ann-id]");
          const annId = annEl?.getAttribute("data-pf-ann-id");
          if (annId) {
            onFocusAnnotationRef.current?.(annId);
          }
          return false;
        },
      },
    },
    onUpdate: ({ editor: instance, transaction }) => {
      if (suppressUpdateRef.current || !transaction.docChanged) return;
      const nextMd = updateMarkdown(lastSerializedRef.current, transaction.before, instance.state.doc);
      if (nextMd === lastSerializedRef.current) return;
      lastSerializedRef.current = nextMd;
      onChangeMarkdown(nextMd);
    },
    onSelectionUpdate: ({ editor: instance }) => {
      const { from, to } = instance.state.selection;
      let activeSec: string | null = null;
      instance.state.doc.nodesBetween(0, from, (node) => {
        const pfSec = node.attrs?.pfSec;
        if (typeof pfSec === "string" && pfSec) {
          activeSec = pfSec;
        }
      });
      onActiveSectionChange(activeSec);

      const selection = markdownSelection(lastSerializedRef.current, instance.state.doc, from, to);
      const nextSel = selection ? { ...selection, sectionId: activeSec } : null;
      setLocalSelection(nextSel);
      setPopoverDismissed(false);
      onSelectionChange(nextSel);
    },
  });

  useEffect(() => {
    if (!editor) return;
    if (editor.isEditable !== editable) {
      editor.setEditable(editable, false);
    }
  }, [editor, editable]);

  useEffect(() => {
    if (!editor) return;
    const keyChanged = docKey !== lastDocKeyRef.current;
    const externalChanged = markdown !== lastSerializedRef.current;
    if (keyChanged || externalChanged) {
      lastDocKeyRef.current = docKey;
      lastSerializedRef.current = markdown;
      suppressUpdateRef.current = true;
      editor.commands.setContent(markdownToTiptapHtml(markdown), {
        emitUpdate: false,
        parseOptions: { preserveWhitespace: "full" },
      });
      suppressUpdateRef.current = false;
    }
  }, [editor, markdown, docKey]);

  useEffect(() => {
    if (!editor) return;
    const nextContainers = new Map<string, HTMLDivElement>();
    const nextWidgets = diffs.map((diff) => {
      const key = `${diff.taskId}:${diff.hunk.hunk_id}`;
      const container = widgetContainers.current.get(key) ?? document.createElement("div");
      nextContainers.set(key, container);
      return { ...diff, key, container };
    });
    widgetContainers.current = nextContainers;
    editor.view.dispatch(
      editor.state.tr.setMeta(editorDiffsKey, { widgets: nextWidgets, markdown, sections }),
    );
    setWidgets(nextWidgets);
  }, [editor, diffs, markdown, sections]);

  const showPopover = Boolean(
    effectiveSelection &&
      effectiveSelection.text.trim() &&
      !popoverDismissed &&
      !isPointerSelecting,
  );

  useEffect(() => {
    if (!isPointerSelecting) return;
    const finishPointerSelect = (event?: Event) => {
      setIsPointerSelecting(false);
      const target = event?.target as Node | null;
      if (
        event?.type === "mouseup" &&
        target &&
        editor?.view.dom.contains(target) &&
        !popoverRef.current?.contains(target)
      ) {
        setPopoverDismissed(false);
      }
    };
    window.addEventListener("mouseup", finishPointerSelect);
    window.addEventListener("blur", finishPointerSelect);
    return () => {
      window.removeEventListener("mouseup", finishPointerSelect);
      window.removeEventListener("blur", finishPointerSelect);
    };
  }, [editor, isPointerSelecting]);

  useLayoutEffect(() => {
    if (!editor) return;
    editor.view.dispatch(
      editor.state.tr.setMeta(editorSelectionKey, {
        anchorEl: selAnchorRef.current,
        showAnchor: showPopover,
        fallbackRange: effectiveSelection
          ? {
              start: effectiveSelection.start,
              end: effectiveSelection.end,
              text: effectiveSelection.text,
            }
          : null,
        markdown,
        annotations: reviewAnnotations,
        focusedAnnotationId,
      }),
    );
  }, [editor, showPopover, effectiveSelection, markdown, reviewAnnotations, focusedAnnotationId]);

  useLayoutEffect(() => {
    if (!showPopover || !selAnchorRef.current || !popoverRef.current) {
      setFlipX(false);
      setFlipY(false);
      return;
    }
    const scrollContainer = editor?.view.dom.closest(".overflow-y-auto");
    const recomputeFlip = () => {
      if (!selAnchorRef.current || !popoverRef.current) return;
      const anchorRect = selAnchorRef.current.getBoundingClientRect();
      const popRect = popoverRef.current.getBoundingClientRect();
      if (popRect.width === 0 && popRect.height === 0) return;

      const scrollRect = scrollContainer?.getBoundingClientRect();
      const maxRight =
        scrollRect && scrollRect.width > 0
          ? Math.min(window.innerWidth - 16, scrollRect.right - 8)
          : window.innerWidth - 16;
      const maxBottom =
        scrollRect && scrollRect.height > 0
          ? Math.min(window.innerHeight - 40, scrollRect.bottom - 8)
          : window.innerHeight - 40;
      const minTop =
        scrollRect && scrollRect.height > 0 ? Math.max(52, scrollRect.top + 8) : 52;

      const naturalLeft = anchorRect.left - 24;
      const nextFlipX = naturalLeft + popRect.width > maxRight;
      const naturalBottom = anchorRect.bottom + 8 + popRect.height;
      const nextFlipY =
        naturalBottom > maxBottom && anchorRect.top - popRect.height - 32 > minTop;
      setFlipX(nextFlipX);
      setFlipY(nextFlipY);
    };
    recomputeFlip();
    window.addEventListener("resize", recomputeFlip);
    scrollContainer?.addEventListener("scroll", recomputeFlip, { passive: true });
    return () => {
      window.removeEventListener("resize", recomputeFlip);
      scrollContainer?.removeEventListener("scroll", recomputeFlip);
    };
  }, [editor, showPopover, selectionKey]);

  useEffect(() => {
    if (!showPopover) return;
    const onMouseDown = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (popoverRef.current?.contains(target)) return;
      if (editor?.view.dom.contains(target)) return;
      setPopoverDismissed(true);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setPopoverDismissed(true);
      }
    };
    document.addEventListener("mousedown", onMouseDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [editor, showPopover]);

  useEffect(() => {
    if (!editor || !focusedAnnotationId) return;
    const el = editor.view.dom.querySelector(
      `[data-pf-ann-id="${CSS.escape(focusedAnnotationId)}"]`,
    );
    el?.scrollIntoView?.({ behavior: "smooth", block: "center" });
  }, [editor, focusedAnnotationId, focusAnnotationSeq, docKey]);

  return (
    <>
      <EditorContent editor={editor} />
      {widgets.map((widget) => createPortal(renderDiff(widget), widget.container, widget.key))}
      {showPopover && selAnchorRef.current && effectiveSelection
        ? createPortal(
            <div
              ref={popoverRef}
              role="toolbar"
              aria-label="划词快捷操作"
              className={cn(
                "pf-sel-popover",
                flipX && "pf-sel-popover-flip-x",
                flipY && "pf-sel-popover-flip-y",
              )}
            >
              <button
                type="button"
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => {
                  setPopoverDismissed(true);
                  onOpenAnnotationComposer?.(effectiveSelection);
                }}
                className="pf-sel-btn pf-sel-btn-primary"
              >
                <MessageSquarePlus className="h-3.5 w-3.5" />
                <span>批注修改</span>
              </button>
              <button
                type="button"
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => {
                  setPopoverDismissed(true);
                  onSelectionPolish?.(effectiveSelection);
                }}
                className="pf-sel-btn"
              >
                <Sparkles className="h-3.5 w-3.5" />
                <span>学术润色</span>
              </button>
              <button
                type="button"
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => {
                  setPopoverDismissed(true);
                  onSelectionVerify?.(effectiveSelection);
                }}
                className="pf-sel-btn"
              >
                <ShieldCheck className="h-3.5 w-3.5" />
                <span>核验引用</span>
              </button>
            </div>,
            selAnchorRef.current,
          )
        : null}
    </>
  );
}
