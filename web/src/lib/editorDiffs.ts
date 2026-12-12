import { DOMParser as ProseMirrorParser, type Node as EditorNode, type Schema } from "@tiptap/pm/model";
import { Plugin, PluginKey } from "@tiptap/pm/state";
import { Decoration, DecorationSet } from "@tiptap/pm/view";
import type { DiffHunk, DocumentSection } from "../api/types";
import { sourceNodes } from "./editorMarkdownSource";
import { markdownBlocks, markdownToTiptapHtml } from "./markdownDoc";

export interface EditorDiff {
  taskId: string;
  hunk: DiffHunk;
}

export interface EditorDiffWidget extends EditorDiff {
  key: string;
  container: HTMLDivElement;
}

interface EditorDiffState {
  widgets: EditorDiffWidget[];
  markdown: string;
  sections: DocumentSection[];
}

export const editorDiffsKey = new PluginKey<EditorDiffState>("paperflowInlineDiffs");

function blockText(node: EditorNode): string {
  return node.textBetween(0, node.content.size, " ").replace(/\s+/g, " ").trim();
}

interface PositionedBlock {
  offset: number;
  end: number;
  text: string;
  sectionId: string | null;
  startLine?: number;
  endLine?: number;
  explicit: boolean;
}

interface CachedPositionedBlocks {
  markdown: string;
  sectionsKey: string;
  blocks: PositionedBlock[];
}

const positionedBlocksCache = new WeakMap<EditorNode, CachedPositionedBlocks>();
const MAX_BEFORE_TEXT_CACHE = 64;
const beforeTextCache = new WeakMap<Schema, Map<string, string>>();

function getCachedBeforeText(schema: Schema, hunk: DiffHunk): string {
  let cache = beforeTextCache.get(schema);
  if (!cache) {
    cache = new Map<string, string>();
    beforeTextCache.set(schema, cache);
  }
  const key = `${hunk.hunk_id}\0${hunk.before_markdown}`;
  const cached = cache.get(key);
  if (cached !== undefined) {
    cache.delete(key);
    cache.set(key, cached);
    return cached;
  }
  const html = markdownToTiptapHtml(hunk.before_markdown);
  const parsed = ProseMirrorParser.fromSchema(schema).parse(
    new DOMParser().parseFromString(html, "text/html").body,
  );
  const text = blockText(parsed);
  if (cache.size >= MAX_BEFORE_TEXT_CACHE) {
    const oldest = cache.keys().next().value;
    if (oldest !== undefined) cache.delete(oldest);
  }
  cache.set(key, text);
  return text;
}

function positionedBlocks(doc: EditorNode, markdown: string, sections: DocumentSection[]): PositionedBlock[] {
  const sectionsKey = sections
    .map((s) => `${s.section_id}:${s.start_line}:${s.end_line}`)
    .join("|");
  const cached = positionedBlocksCache.get(doc);
  if (cached && cached.markdown === markdown && cached.sectionsKey === sectionsKey) {
    return cached.blocks;
  }
  const source = markdownBlocks(markdown);
  const nodes = sourceNodes(doc);
  const mapped = source.length === nodes.length;
  let sectionId: string | null = null;
  const blocks = nodes.map(({ node, offset }, index) => {
    const block = mapped ? source[index] : undefined;
    const section = block ? sections.find((item) =>
      item.start_line >= block.startLine && item.start_line <= block.endLine,
    ) : undefined;
    sectionId = node.attrs.pfSec ?? section?.section_id ?? sectionId;
    return {
      offset,
      end: offset + node.nodeSize,
      text: blockText(node),
      sectionId,
      startLine: block?.startLine,
      endLine: block?.endLine,
      explicit: Boolean(node.attrs.pfSec),
    };
  });
  positionedBlocksCache.set(doc, { markdown, sectionsKey, blocks });
  return blocks;
}

function contextLine(markdown: string, patch: string, section: PositionedBlock[]): number | undefined {
  const lines = patch.split("\n").slice(3);
  const firstEdit = lines.findIndex((line) => /^[+-]/.test(line));
  if (firstEdit < 0) return undefined;
  let lastEdit = lines.length - 1;
  while (lastEdit > firstEdit && !/^[+-]/.test(lines[lastEdit])) lastEdit -= 1;
  const before = lines.slice(0, firstEdit).map((line) => line.slice(1));
  const after = lines.slice(lastEdit + 1).filter((line) => line.startsWith(" ")).map((line) => line.slice(1));
  const document = markdown.split("\n");
  const startLine = section[0]?.startLine;
  const endLine = section.at(-1)?.endLine;
  function uniqueContext(context: string[], anchorOffset: number) {
    if (!context.some((line) => line.trim())) return undefined;
    const matches = document.flatMap((_, index) => {
      const anchor = index + anchorOffset;
      if (startLine !== undefined && endLine !== undefined && (anchor < startLine - 1 || anchor > endLine)) {
        return [];
      }
      return context.every((line, offset) => document[index + offset] === line) ? [anchor] : [];
    });
    return matches.length === 1 ? matches[0] : undefined;
  }
  return uniqueContext(before, before.length) ?? uniqueContext(after, 0);
}

function diffPosition(doc: EditorNode, state: EditorDiffState, blocks: PositionedBlock[], hunk: DiffHunk): number {
  const section = hunk.section_id ? blocks.filter((block) => block.sectionId === hunk.section_id) : [];
  const candidates = section.length ? section : blocks;

  if (hunk.before_markdown.trim()) {
    const before = getCachedBeforeText(doc.type.schema, hunk);
    const candidateText = candidates.map((block) => block.text).join(" ");
    const start = before ? candidateText.indexOf(before) : -1;
    if (start >= 0 && candidateText.lastIndexOf(before) === start) {
      let cursor = 0;
      for (const block of candidates) {
        cursor += block.text.length;
        if (cursor >= start + before.length) return block.end;
        cursor += 1;
      }
    }
  }

  const anchor = contextLine(state.markdown, hunk.unified_patch, section);
  const line = anchor ?? (hunk.op === "insert" ? hunk.before_start_line - 1 : hunk.before_end_line);
  if (blocks.some((block) => block.startLine !== undefined)) {
    const preceding = blocks.filter((block) => block.startLine !== undefined && block.startLine <= line);
    const position = preceding.at(-1);
    if (position && (anchor !== undefined || !section.length || position.sectionId === hunk.section_id || hunk.op === "insert")) {
      return position.end;
    }
    if (line === 0) return 0;
  }
  return candidates.at(-1)?.end ?? doc.content.size;
}

export function createEditorDiffsPlugin() {
  return new Plugin<EditorDiffState>({
    key: editorDiffsKey,
    state: {
      init: () => ({ widgets: [], markdown: "", sections: [] }),
      apply: (transaction, previous) => transaction.getMeta(editorDiffsKey) ?? previous,
    },
    props: {
      decorations(state) {
        const diffs = editorDiffsKey.getState(state);
        if (!diffs || (!diffs.widgets.length && !diffs.sections.length)) return DecorationSet.empty;
        const blocks = positionedBlocks(state.doc, diffs.markdown, diffs.sections);
        const anchors = diffs.sections.flatMap((section) => {
          const block = blocks.find(({ startLine, endLine }) => startLine !== undefined && endLine !== undefined &&
            section.start_line >= startLine && section.start_line <= endLine);
          return block && !block.explicit ? [Decoration.node(block.offset, block.end, { "data-pf-sec": section.section_id })] : [];
        });
        const widgets = diffs.widgets.map(({ key, container, hunk }) =>
          Decoration.widget(diffPosition(state.doc, diffs, blocks, hunk), container, {
            key,
            side: 1,
            ignoreSelection: true,
            stopEvent: () => true,
          }),
        );
        return DecorationSet.create(state.doc, [...anchors, ...widgets]);
      },
    },
  });
}
