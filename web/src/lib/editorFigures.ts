import { Plugin, PluginKey } from "@tiptap/pm/state";
import { Decoration, DecorationSet } from "@tiptap/pm/view";

export interface EditorFigureRefItem {
  fig_key: string;
  display_number?: number | null;
  fig_num?: number | null;
  caption?: string;
}

export interface EditorFiguresMeta {
  figures: EditorFigureRefItem[];
  onOpenFigure?: (figKey: string) => void;
}

export const editorFiguresKey = new PluginKey<EditorFiguresMeta>("paperflowFigures");

export const FIG_REF_TOKEN_RE = /\[Fig:(fig:[A-Za-z0-9][A-Za-z0-9_.:-]*)\]/g;

export function getDynamicFigureNumber(
  figures: ReadonlyArray<{ fig_key: string; display_number?: number | null; fig_num?: number | null }>,
  figKey: string,
): number | null {
  const index = figures.findIndex((item) => item.fig_key === figKey);
  if (index < 0) return null;
  const candidate = figures[index]?.display_number ?? figures[index]?.fig_num;
  return typeof candidate === "number" && candidate >= 1 ? candidate : index + 1;
}

export function createEditorFiguresPlugin() {
  return new Plugin<EditorFiguresMeta>({
    key: editorFiguresKey,
    state: {
      init: () => ({
        figures: [],
      }),
      apply: (transaction, previous) => transaction.getMeta(editorFiguresKey) ?? previous,
    },
    props: {
      decorations(state) {
        const meta = editorFiguresKey.getState(state);
        if (!meta) return DecorationSet.empty;

        const decorations: Decoration[] = [];
        state.doc.descendants((node, pos) => {
          if (node.type.name === "codeBlock") return false;
          if (!node.isTextblock) return true;

          const segments: Array<{
            start: number;
            end: number;
            pmStart: number;
          }> = [];
          let fullText = "";
          node.descendants((child, childPos) => {
            if (!child.isText || !child.text) return;
            const start = fullText.length;
            fullText += child.text;
            segments.push({
              start,
              end: fullText.length,
              pmStart: pos + 1 + childPos,
            });
          });
          if (!fullText) return false;

          const mapOffsetToPm = (offset: number): number | null => {
            for (const seg of segments) {
              if (offset >= seg.start && offset <= seg.end) {
                return seg.pmStart + (offset - seg.start);
              }
            }
            return null;
          };

          FIG_REF_TOKEN_RE.lastIndex = 0;
          let match: RegExpExecArray | null;
          while ((match = FIG_REF_TOKEN_RE.exec(fullText)) !== null) {
            const figKey = match[1];
            const pmFrom = mapOffsetToPm(match.index);
            const pmTo = mapOffsetToPm(match.index + match[0].length);
            if (pmFrom === null || pmTo === null || pmFrom >= pmTo) continue;

            const figNum = getDynamicFigureNumber(meta.figures, figKey);
            const resolved = figNum !== null;

            decorations.push(
              Decoration.inline(pmFrom, pmTo, {
                class: resolved ? "pf-fig-ref-raw" : "pf-fig-ref-raw pf-fig-ref-raw-unresolved",
                "data-fig-key": figKey,
              }),
            );

            decorations.push(
              Decoration.widget(
                pmTo,
                () => {
                  const badge = document.createElement("button");
                  badge.type = "button";
                  badge.className = resolved
                    ? "pf-fig-badge"
                    : "pf-fig-badge pf-fig-badge-unresolved";
                  badge.setAttribute("data-fig-badge", figKey);
                  badge.textContent = resolved ? `Fig. ${figNum}` : "Fig. ? · 未解析";
                  const figItem = meta.figures.find((item) => item.fig_key === figKey);
                  badge.title = resolved
                    ? `Fig. ${figNum} (${figKey})${figItem?.caption ? ` · ${figItem.caption}` : ""}`
                    : `未找到插图 ${figKey}（可能已被删除或尚未上传）`;
                  badge.setAttribute(
                    "aria-label",
                    resolved ? `Fig. ${figNum} (${figKey})` : `Fig. ? 未解析 (${figKey})`,
                  );
                  badge.addEventListener("mousedown", (event) => event.preventDefault());
                  badge.addEventListener("click", (event) => {
                    event.preventDefault();
                    event.stopPropagation();
                    meta.onOpenFigure?.(figKey);
                  });
                  return badge;
                },
                {
                  key: `fig-badge-${figKey}-${pmTo}-${resolved ? figNum : "missing"}`,
                  side: 1,
                  stopEvent: () => true,
                  ignoreSelection: true,
                },
              ),
            );
          }
          return false;
        });

        return decorations.length
          ? DecorationSet.create(state.doc, decorations)
          : DecorationSet.empty;
      },
    },
  });
}
