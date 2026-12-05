import { Plugin, PluginKey, Selection } from "@tiptap/pm/state";
import { Decoration, DecorationSet } from "@tiptap/pm/view";

import type { ReviewAnnotation } from "../api/types";
import { markdownRangeToPm } from "./editorMarkdownSource";
import { cn } from "./utils";

export interface EditorSelectionMeta {
  anchorEl: HTMLSpanElement | null;
  showAnchor: boolean;
  fallbackRange: { start: number; end: number; text: string } | null;
  markdown: string;
  annotations: ReviewAnnotation[];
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

        for (const ann of meta.annotations) {
          if (ann.status === "orphaned" || ann.status === "resolved") continue;
          const range =
            markdownRangeToPm(meta.markdown, state.doc, ann.char_start, ann.char_end) ??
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
