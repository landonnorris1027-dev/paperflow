import type { Node as EditorNode } from "@tiptap/pm/model";
import { markdownBlocks, maskInlineDelimiters, tiptapBlockToMarkdown, tiptapJsonToMarkdown } from "./markdownDoc";

const sourceNodesCache = new WeakMap<EditorNode, { node: EditorNode; offset: number }[]>();

export function sourceNodes(doc: EditorNode) {
  const cached = sourceNodesCache.get(doc);
  if (cached) return cached;
  const nodes: { node: EditorNode; offset: number }[] = [];
  doc.forEach((node, offset) => {
    if (node.type.name !== "paragraph" || node.content.size || node.attrs.pfSec) {
      nodes.push({ node, offset });
    }
  });
  sourceNodesCache.set(doc, nodes);
  return nodes;
}

export function updateMarkdown(markdown: string, previous: EditorNode, next: EditorNode): string {
  const blocks = markdownBlocks(markdown);
  const previousNodes = sourceNodes(previous).map(({ node }) => node);
  const nextNodes = sourceNodes(next).map(({ node }) => node);
  if (!blocks.length || blocks.length !== previousNodes.length) {
    return tiptapJsonToMarkdown(next.toJSON());
  }

  let first = 0;
  while (first < Math.min(previousNodes.length, nextNodes.length) && previousNodes[first].eq(nextNodes[first])) {
    first += 1;
  }
  let oldEnd = previousNodes.length;
  let newEnd = nextNodes.length;
  while (oldEnd > first && newEnd > first && previousNodes[oldEnd - 1].eq(nextNodes[newEnd - 1])) {
    oldEnd -= 1;
    newEnd -= 1;
  }
  if (oldEnd === first && newEnd === first) return markdown;

  const unchanged = new Map<EditorNode, string>();
  for (let i = first; i < oldEnd; i += 1) {
    unchanged.set(previousNodes[i], markdown.slice(blocks[i].start, blocks[i].end));
  }
  const changed = [];
  for (let i = first; i < newEnd; i += 1) {
    const node = nextNodes[i];
    changed.push(unchanged.get(node) ?? tiptapBlockToMarkdown(node.toJSON()));
  }
  const replacement = changed.join("\n\n");
  if (first === oldEnd) {
    if (first === blocks.length) {
      const end = blocks[first - 1].end;
      return markdown.slice(0, end) + "\n\n" + replacement + markdown.slice(end);
    }
    const start = blocks[first].start;
    return markdown.slice(0, start) + replacement + "\n\n" + markdown.slice(start);
  }
  return markdown.slice(0, blocks[first].start) + replacement + markdown.slice(blocks[oldEnd - 1].end);
}

function maskedBlockSource(
  markdown: string,
  block: EditorNode,
  bounds: { contentStart: number; end: number },
): string {
  let sourceText = markdown.slice(bounds.contentStart, bounds.end);
  const mask = (prefix: string) => "\0".repeat(prefix.length);
  if (block.type.name === "heading") {
    sourceText = sourceText.replace(/^#{1,6}[ \t]+/, mask);
  } else if (block.type.name === "orderedList" || block.type.name === "bulletList") {
    sourceText = sourceText.replace(/^[ \t]*(?:\d+\.|[-+*])[ \t]+/gm, mask);
  } else if (block.type.name === "blockquote") {
    sourceText = sourceText.replace(/^> /gm, mask);
  }
  if (block.type.name !== "codeBlock") sourceText = maskInlineDelimiters(sourceText);
  return sourceText;
}

export interface MarkdownCodePointIndex {
  codePointLength: number;
  cpToUtf16: Int32Array;
  utf16ToCp: Int32Array;
}

const MAX_CP_INDEX_CACHE = 4;
const codePointIndexCache = new Map<string, MarkdownCodePointIndex>();

export function getMarkdownCodePointIndex(text: string): MarkdownCodePointIndex {
  const cached = codePointIndexCache.get(text);
  if (cached) {
    codePointIndexCache.delete(text);
    codePointIndexCache.set(text, cached);
    return cached;
  }
  const utf16ToCp = new Int32Array(text.length + 1);
  const cpList = new Int32Array(text.length + 1);
  let cp = 0;
  let i = 0;
  while (i < text.length) {
    cpList[cp] = i;
    utf16ToCp[i] = cp;
    const code = text.codePointAt(i) ?? 0;
    const width = code > 0xffff ? 2 : 1;
    if (width === 2 && i + 1 < text.length) {
      utf16ToCp[i + 1] = cp;
    }
    i += width;
    cp += 1;
  }
  cpList[cp] = text.length;
  utf16ToCp[text.length] = cp;
  const index: MarkdownCodePointIndex = {
    codePointLength: cp,
    cpToUtf16: cpList.subarray(0, cp + 1),
    utf16ToCp,
  };
  if (codePointIndexCache.size >= MAX_CP_INDEX_CACHE) {
    const oldest = codePointIndexCache.keys().next().value;
    if (oldest !== undefined) codePointIndexCache.delete(oldest);
  }
  codePointIndexCache.set(text, index);
  return index;
}

export function markdownRangeToPm(
  markdown: string,
  doc: EditorNode,
  charStart: number,
  charEnd: number,
): { from: number; to: number } | null {
  if (charStart >= charEnd) return null;
  const cpIdx = getMarkdownCodePointIndex(markdown);
  const utf16Start = cpIdx.cpToUtf16[Math.max(0, Math.min(charStart, cpIdx.codePointLength))] ?? markdown.length;
  const utf16End = cpIdx.cpToUtf16[Math.max(0, Math.min(charEnd, cpIdx.codePointLength))] ?? markdown.length;
  const blocks = markdownBlocks(markdown);
  const nodes = sourceNodes(doc);
  if (blocks.length !== nodes.length) return null;

  let pmFrom: number | undefined;
  let pmTo: number | undefined;
  nodes.forEach(({ node: block, offset }, index) => {
    const bounds = blocks[index];
    if (bounds.end <= utf16Start || bounds.contentStart >= utf16End) return;
    const sourceText = maskedBlockSource(markdown, block, bounds);
    let cursor = 0;
    block.descendants((node, position) => {
      if (!node.isText || !node.text) return;
      const local = sourceText.indexOf(node.text, cursor);
      if (local < 0) {
        cursor = sourceText.length;
        return;
      }
      cursor = local + node.text.length;
      const source = bounds.contentStart + local;
      const sourceEnd = source + node.text.length;
      const textStart = offset + 1 + position;
      if (utf16End <= source || utf16Start >= sourceEnd) return;
      pmFrom ??= textStart + Math.max(0, utf16Start - source);
      pmTo = textStart + Math.min(node.text.length, utf16End - source);
    });
  });
  if (pmFrom === undefined || pmTo === undefined || pmFrom >= pmTo) return null;
  return { from: pmFrom, to: pmTo };
}

export function markdownSelection(markdown: string, doc: EditorNode, from: number, to: number) {
  if (from >= to) return null;
  const blocks = markdownBlocks(markdown);
  const nodes = sourceNodes(doc);
  if (blocks.length !== nodes.length) return null;

  let start: number | undefined;
  let end: number | undefined;
  nodes.forEach(({ node: block, offset }, index) => {
    if (offset + block.nodeSize <= from || offset >= to) return;
    const bounds = blocks[index];
    const sourceText = maskedBlockSource(markdown, block, bounds);
    let cursor = 0;
    block.descendants((node, position) => {
      if (!node.isText || !node.text) return;
      const local = sourceText.indexOf(node.text, cursor);
      if (local < 0) {
        cursor = sourceText.length;
        return;
      }
      cursor = local + node.text.length;
      const source = bounds.contentStart + local;
      const textStart = offset + 1 + position;
      const textEnd = textStart + node.text.length;
      if (to <= textStart || from >= textEnd) return;
      start ??= source + Math.max(0, from - textStart);
      end = source + Math.min(node.text.length, to - textStart);
    });
  });
  if (start === undefined || end === undefined || start >= end) return null;

  const text = doc.textBetween(from, to, "\n\n", "\n");
  if (!text.trim()) return null;
  return { text, start: Array.from(markdown.slice(0, start)).length, end: Array.from(markdown.slice(0, end)).length };
}
