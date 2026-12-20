import { Plugin, PluginKey, Selection } from "@tiptap/pm/state";
import { Decoration, DecorationSet } from "@tiptap/pm/view";

import type { AuditAnnotation, ReviewAnnotation } from "../api/types";
import { getMarkdownCodePointIndex, markdownRangeToPm } from "./editorMarkdownSource";
import { cn } from "./utils";

export interface EditorSelectionMeta {
  anchorEl: HTMLSpanElement | null;
  showAnchor: boolean;
  fallbackRange: { start: number; end: number; text: string } | null;
  markdown: string;
  annotations: ReviewAnnotation[];
  auditAnnotations?: AuditAnnotation[];
  onOpenAuditAnnotation?: (item: AuditAnnotation) => void;
  focusedAnnotationId: string | null;
}

export const editorSelectionKey = new PluginKey<EditorSelectionMeta>("paperflowSelectionAnchor");

function findQuoteRangeInDoc(
  doc: Parameters<typeof markdownRangeToPm>[1],
  quote: string,
): { from: number; to: number } | null {
  const needle = quote.trim();
  if (!needle) return null;
  let found: { from: number; to: number } | null = null;
  let count = 0;
  doc.descendants((node, pos) => {
    if (!node.isTextblock) return;
    const text = node.textBetween(0, node.content.size, " ");
    const idx = text.indexOf(needle);
    if (idx < 0) return;
    if (idx !== text.lastIndexOf(needle)) {
      count += 2;
      found = null;
      return;
    }
    // Map text offset inside textblock to PM position
    let charCursor = 0;
    let pmStart: number | null = null;
    let pmEnd: number | null = null;
    node.descendants((child, childPos) => {
      if (!child.isText || !child.text) return;
      const cStart = charCursor;
      const cEnd = cStart + child.text.length;
      charCursor = cEnd;
      const targetStart = idx;
      const targetEnd = idx + needle.length;
      if (targetEnd <= cStart || targetStart >= cEnd) return;
      pmStart ??= pos + 1 + childPos + Math.max(0, targetStart - cStart);
      pmEnd = pos + 1 + childPos + Math.min(child.text.length, targetEnd - cStart);
    });
    if (pmStart !== null && pmEnd !== null && pmStart < pmEnd) {
      count += 1;
      if (count === 1) {
        found = { from: pmStart, to: pmEnd };
      } else {
        found = null;
      }
    }
  });
  return count === 1 ? found : null;
}

function resolveInlineAnchorPos(
  doc: Parameters<typeof markdownRangeToPm>[1],
  pos: number,
): number {
  const clamped = Math.max(0, Math.min(pos, doc.content.size));
  const resolved = doc.resolve(clamped);
  if (resolved.parent.inlineContent) {
    return clamped;
  }
  const nearest = Selection.findFrom(resolved, -1, true);
  return nearest ? nearest.to : clamped;
}

export function createEditorSelectionPlugin() {
  return new Plugin<EditorSelectionMeta>({
    key: editorSelectionKey,
    state: {
      init: () => ({
        anchorEl: null,
        showAnchor: false,
        fallbackRange: null,
        markdown: "",
        annotations: [],
        focusedAnnotationId: null,
      }),
      apply: (transaction, previous) => transaction.getMeta(editorSelectionKey) ?? previous,
    },
    props: {
      decorations(state) {
        const meta = editorSelectionKey.getState(state);
        if (!meta) return DecorationSet.empty;
        const decorations: Decoration[] = [];
        const cpIdx = getMarkdownCodePointIndex(meta.markdown);

        for (const ann of meta.annotations) {
          if (ann.status === "orphaned" || ann.status === "resolved") continue;
          const validBounds =
            ann.char_start >= 0 &&
            ann.char_end <= cpIdx.codePointLength &&
            ann.char_start < ann.char_end;
          const exactOffsets =
            validBounds &&
            meta.markdown.slice(
              cpIdx.cpToUtf16[ann.char_start],
              cpIdx.cpToUtf16[ann.char_end],
            ) === ann.selected_text;
          const range =
            (exactOffsets ? markdownRangeToPm(meta.markdown, state.doc, ann.char_start, ann.char_end) : null) ??
            findQuoteRangeInDoc(state.doc, ann.selected_text);
          if (!range || range.from >= range.to) continue;
          decorations.push(
            Decoration.inline(range.from, range.to, {
              class: cn(
                "pf-ann-mark",
                `pf-ann-${ann.color}`,
                meta.focusedAnnotationId === ann.annotation_id && "pf-ann-focused",
              ),
              "data-pf-ann-id": ann.annotation_id,
            }),
          );
        }

        for (const item of meta.auditAnnotations ?? []) {
          const text = item.target_text;
          if (!text) continue;
          const context = item.context_before + text + item.context_after;
          const contextOffset = meta.markdown.indexOf(context);
          const textOffset = meta.markdown.indexOf(text);
          const offset = contextOffset >= 0 && contextOffset === meta.markdown.lastIndexOf(context)
            ? contextOffset + item.context_before.length
            : textOffset === meta.markdown.lastIndexOf(text) ? textOffset : -1;
          if (offset < 0) continue;
          const start = cpIdx.utf16ToCp[offset];
          const end = cpIdx.utf16ToCp[offset + text.length];
          const range = markdownRangeToPm(meta.markdown, state.doc, start, end);
          if (!range) continue;
          decorations.push(Decoration.widget(range.to, () => {
            const badge = document.createElement("button");
            badge.type = "button";
            badge.className = "pf-audit-dot pf-audit-" + item.status;
            badge.title = item.summary;
            badge.setAttribute("aria-label", item.summary);
            badge.addEventListener("mousedown", (event) => event.preventDefault());
            badge.addEventListener("click", () => meta.onOpenAuditAnnotation?.(item));
            return badge;
          }, {
            key: "audit-" + item.annotation_id + "-" + item.updated_at,
            side: 1,
            stopEvent: () => true,
            ignoreSelection: true,
          }));
        }

        // The task target survives focus changes and dismissal of the floating toolbar.
        // Keep it out of the document and never guess by matching a repeated phrase.
        const target = meta.fallbackRange;
        if (target && target.start >= 0 && target.end <= cpIdx.codePointLength) {
          const range = markdownRangeToPm(meta.markdown, state.doc, target.start, target.end);
          if (range && state.doc.textBetween(range.from, range.to, "\n\n", "\n") === target.text) {
            decorations.push(Decoration.inline(range.from, range.to, {
              class: "pf-writing-selection",
            }));
          }
        }

        if (meta.showAnchor && meta.anchorEl) {
          let anchorPos: number | null = null;
          if (!state.selection.empty && state.selection.to > state.selection.from) {
            anchorPos = resolveInlineAnchorPos(state.doc, state.selection.to);
          } else if (meta.fallbackRange) {
            const mapped =
              markdownRangeToPm(
                meta.markdown,
                state.doc,
                meta.fallbackRange.start,
                meta.fallbackRange.end,
              ) ?? findQuoteRangeInDoc(state.doc, meta.fallbackRange.text);
            if (mapped) {
              anchorPos = resolveInlineAnchorPos(state.doc, mapped.to);
            } else {
              anchorPos = resolveInlineAnchorPos(state.doc, state.doc.content.size);
            }
          }
          if (anchorPos !== null) {
            decorations.push(
              Decoration.widget(anchorPos, meta.anchorEl, {
                key: "pf-sel-anchor",
                side: 1,
                ignoreSelection: true,
                stopEvent: () => true,
              }),
            );
          }
        }

        return decorations.length ? DecorationSet.create(state.doc, decorations) : DecorationSet.empty;
      },
    },
  });
}
