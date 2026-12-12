/**
 * Deterministic Markdown <-> Tiptap HTML conversion preserving `<!-- pf:sec=... -->`
 * section anchors and common academic Markdown blocks.
 */

const ANCHOR_LINE_RE = /^\s*<!--\s*pf:sec=([A-Za-z0-9_.:-]+)\s*-->\s*$/;
const HEADING_LINE_RE = /^(#{1,6})\s+(.+?)\s*$/;
const FENCE_LINE_RE = /^[ \t]*(`{3,}|~{3,})(.*)$/;
const LIST_LINE_RE = /^([ \t]*)([-*+]|\d+\.)[ \t]+(.*)$/;
const BOLD_ITALIC_RE = /(?<!\*)(\*{3})([^*]+)\1(?!\*)/g;
const BOLD_RE = /(\*\*)([^*]+)\1/g;
const ITALIC_RE = /(?<!\*)(\*)([^*]+)\1(?!\*)/g;

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function findClosingBacktickRun(text: string, from: number, fenceLen: number): number {
  let j = from;
  while (j < text.length) {
    if (text[j] !== "`") {
      j += 1;
      continue;
    }
    let k = j;
    while (k < text.length && text[k] === "`") k += 1;
    if (k - j === fenceLen) return j;
    j = k;
  }
  return -1;
}

function inlineMdToHtml(text: string): string {
  const tokens: string[] = [];
  let sanitized = "";
  let i = 0;
  while (i < text.length) {
    const ch = text[i];
    if (ch === "\\" && i + 1 < text.length && (text[i + 1] === "\\" || text[i + 1] === "*" || text[i + 1] === "`")) {
      const idx = tokens.length;
      tokens.push(escapeHtml(text[i + 1]));
      sanitized += `\0${idx}\0`;
      i += 2;
      continue;
    }
    if (ch === "`") {
      let end = i;
      while (end < text.length && text[end] === "`") end += 1;
      const fenceLen = end - i;
      const closeIdx = findClosingBacktickRun(text, end, fenceLen);
      if (closeIdx >= 0) {
        const code = text.slice(end, closeIdx);
        const payload = /^ .* $/.test(code) && code.trim() ? code.slice(1, -1) : code;
        const idx = tokens.length;
        tokens.push(`<code>${escapeHtml(payload)}</code>`);
        sanitized += `\0${idx}\0`;
        i = closeIdx + fenceLen;
        continue;
      }
      sanitized += text.slice(i, end);
      i = end;
      continue;
    }
    sanitized += ch;
    i += 1;
  }
  let out = escapeHtml(sanitized);
  out = out.replace(BOLD_ITALIC_RE, "<strong><em>$2</em></strong>");
  // Bold **...**
  out = out.replace(BOLD_RE, "<strong>$2</strong>");
  // Italic *...*
  out = out.replace(ITALIC_RE, "<em>$2</em>");
  return out.replace(/\0(\d+)\0/g, (placeholder, index) => tokens[Number(index)] ?? placeholder);
}

export function maskInlineDelimiters(text: string, escapeMask = "\0"): string {
  return text.split("\n").map((line) => {
    const masked = line.split("");
    const mark = (index: number, length: number) => masked.fill("\0", index, index + length);
    let sanitized = "";
    let i = 0;
    while (i < line.length) {
      const ch = line[i];
      if (ch === "\\" && i + 1 < line.length && (line[i + 1] === "\\" || line[i + 1] === "*" || line[i + 1] === "`")) {
        masked[i] = escapeMask;
        sanitized += "\u0001\u0001";
        i += 2;
        continue;
      }
      if (ch === "`") {
        let end = i;
        while (end < line.length && line[end] === "`") end += 1;
        const fenceLen = end - i;
        const closeIdx = findClosingBacktickRun(line, end, fenceLen);
        if (closeIdx >= 0) {
          const code = line.slice(end, closeIdx);
          const padded = /^ .* $/.test(code) && code.trim();
          const length = fenceLen + (padded ? 1 : 0);
          mark(i, length);
          mark(closeIdx + fenceLen - length, length);
          sanitized += "\0".repeat(closeIdx + fenceLen - i);
          i = closeIdx + fenceLen;
          continue;
        }
        sanitized += line.slice(i, end);
        i = end;
        continue;
      }
      sanitized += ch;
      i += 1;
    }
    const markEmphasis = (match: string, delimiter: string, _content: string, index: number) => {
      mark(index, delimiter.length);
      mark(index + match.length - delimiter.length, delimiter.length);
      const mask = "\0".repeat(delimiter.length);
      return mask + match.slice(delimiter.length, -delimiter.length) + mask;
    };
    sanitized.replace(BOLD_ITALIC_RE, markEmphasis).replace(BOLD_RE, markEmphasis).replace(ITALIC_RE, markEmphasis);
    return masked.join("");
  }).join("\n");
}

function listStart(lines: string[], line: number) {
  const match = LIST_LINE_RE.exec(lines[line] ?? "");
  if (!match) return null;
  return {
    indent: match[1].replace(/\t/g, "    ").length,
    ordered: match[2].endsWith("."),
    start: Number.parseInt(match[2], 10),
    text: match[3],
  };
}

function renderList(
  lines: string[], first: number, start: NonNullable<ReturnType<typeof listStart>>,
): { html: string; next: number } {
  let next = first;
  const items: string[] = [];
  while (next < lines.length) {
    const item = listStart(lines, next);
    if (!item || item.indent !== start.indent || item.ordered !== start.ordered) break;
    next += 1;
    const children: string[] = [];
    for (let child = listStart(lines, next); child && child.indent > start.indent; child = listStart(lines, next)) {
      const nested = renderList(lines, next, child);
      children.push(nested.html);
      next = nested.next;
    }
    items.push(`<li><p>${inlineMdToHtml(item.text)}</p>${children.join("")}</li>`);
  }
  const body = items.join("");
  const html = start.ordered ? `<ol start="${start.start}">${body}</ol>` : `<ul>${body}</ul>`;
  return { html, next };
}

interface MarkdownBlock {
  html: string;
  startLine: number;
  endLine: number;
  start: number;
  end: number;
  contentStart: number;
}

const MAX_MARKDOWN_BLOCKS_CACHE = 4;
const markdownBlocksCache = new Map<string, MarkdownBlock[]>();

export function markdownBlocks(markdown: string): MarkdownBlock[] {
  const cached = markdownBlocksCache.get(markdown);
  if (cached) {
    markdownBlocksCache.delete(markdown);
    markdownBlocksCache.set(markdown, cached);
    return cached;
  }
  const computed = computeMarkdownBlocks(markdown);
  if (markdownBlocksCache.size >= MAX_MARKDOWN_BLOCKS_CACHE) {
    const oldest = markdownBlocksCache.keys().next().value;
    if (oldest !== undefined) markdownBlocksCache.delete(oldest);
  }
  markdownBlocksCache.set(markdown, computed);
  return computed;
}

function computeMarkdownBlocks(markdown: string): MarkdownBlock[] {
  const lines = markdown.replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n");
  const lineStarts: number[] = [];
  let offset = 0;
  for (const line of lines) {
    lineStarts.push(offset);
    offset += line.length + 1;
  }
  const blocks: MarkdownBlock[] = [];
  let i = 0;
  let pendingAnchor: string | null = null;
  let anchorLine: number | null = null;

  function add(html: string, first: number, last: number, content = first) {
    blocks.push({
      html,
      startLine: first + 1,
      endLine: last + 1,
      start: lineStarts[first],
      end: lineStarts[last] + lines[last].length,
      contentStart: lineStarts[content],
    });
  }

  function addStandaloneAnchor(before: number) {
    if (pendingAnchor && anchorLine !== null) {
      add(`<p data-pf-sec="${escapeHtml(pendingAnchor)}"></p>`, anchorLine, before - 1);
      pendingAnchor = null;
      anchorLine = null;
    }
  }

  while (i < lines.length) {
    const line = lines[i];

    const anchorMatch = ANCHOR_LINE_RE.exec(line);
    if (anchorMatch) {
      addStandaloneAnchor(i);
      pendingAnchor = anchorMatch[1];
      anchorLine = i;
      i += 1;
      continue;
    }

    const first = i;

    const fenceMatch = FENCE_LINE_RE.exec(line);
    if (fenceMatch) {
      const fenceToken = fenceMatch[1];
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length) {
        const close = FENCE_LINE_RE.exec(lines[i]);
        if (close && close[1][0] === fenceToken[0] && close[1].length >= fenceToken.length && !close[2].trim()) break;
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      addStandaloneAnchor(first);
      const language = fenceMatch[2].trim().split(/\s+/)[0];
      const langClass = language ? ` class="language-${escapeHtml(language)}"` : "";
      add(`<pre><code${langClass}>${escapeHtml(codeLines.join("\n"))}</code></pre>`, first, i - 1, Math.min(first + 1, i - 1));
      continue;
    }

    const headingMatch = HEADING_LINE_RE.exec(line);
    if (headingMatch) {
      const level = headingMatch[1].length;
      const title = headingMatch[2];
      const attr = pendingAnchor ? ` data-pf-sec="${escapeHtml(pendingAnchor)}"` : "";
      add(`<h${level}${attr}>${inlineMdToHtml(title)}</h${level}>`, anchorLine ?? first, first, first);
      pendingAnchor = null;
      anchorLine = null;
      i += 1;
      continue;
    }

    if (!line.trim()) {
      i += 1;
      continue;
    }

    if (line.trim() === "---" || line.trim() === "***") {
      addStandaloneAnchor(first);
      add("<hr>", first, first);
      i += 1;
      continue;
    }

    if (line.startsWith("> ")) {
      addStandaloneAnchor(first);
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i].startsWith("> ")) {
        quoteLines.push(lines[i].slice(2));
        i += 1;
      }
      add(`<blockquote><p>${quoteLines.map(inlineMdToHtml).join("<br>")}</p></blockquote>`, first, i - 1);
      continue;
    }

    const list = listStart(lines, i);
    if (list) {
      addStandaloneAnchor(first);
      const rendered = renderList(lines, first, list);
      i = rendered.next;
      add(rendered.html, first, i - 1);
      continue;
    }

    // Paragraph (consecutive non-empty lines until blank or block starter)
    const paraLines: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !ANCHOR_LINE_RE.test(lines[i]) &&
      !HEADING_LINE_RE.test(lines[i]) &&
      !FENCE_LINE_RE.test(lines[i]) &&
      !lines[i].startsWith("> ") &&
      !LIST_LINE_RE.test(lines[i])
    ) {
      paraLines.push(lines[i]);
      i += 1;
    }
    const attr = pendingAnchor ? ` data-pf-sec="${escapeHtml(pendingAnchor)}"` : "";
    add(`<p${attr}>${paraLines.map(inlineMdToHtml).join("<br>")}</p>`, anchorLine ?? first, i - 1, first);
    pendingAnchor = null;
    anchorLine = null;
  }

  addStandaloneAnchor(lines.length);
  return blocks;
}

export function markdownToTiptapHtml(markdown: string): string {
  return markdownBlocks(markdown).map((block) => block.html).join("") || "<p></p>";
}

interface TiptapMark {
  type: string;
}

interface TiptapNode {
  type: string;
  attrs?: Record<string, unknown>;
  content?: TiptapNode[];
  marks?: TiptapMark[];
  text?: string;
}

function serializeListItem(item: TiptapNode, prefix: string): string {
  const [first, ...continued] = (item.content ?? []).map(serializeNode).join("\n").trim().split("\n");
  return [prefix + first, ...continued.map((line) => " ".repeat(prefix.length) + line)].join("\n");
}

function serializeInline(nodes: TiptapNode[] | undefined): string {
  if (!nodes || nodes.length === 0) return "";
  return nodes
    .map((node) => {
      if (node.type === "hardBreak") return "\n";
      if (node.type !== "text") return serializeInline(node.content);
      let text = node.text ?? "";
      const marks = node.marks ?? [];
      if (!marks.some((mark) => mark.type === "code")) {
        text = text.replace(/\\(?=[\\*`]|$)|[*`]/g, "\\$&");
      }
      if (marks.some((mark) => mark.type === "bold") && marks.some((mark) => mark.type === "italic")) {
        return `***${text}***`;
      }
      for (const mark of marks) {
        if (mark.type === "code") {
          const longest = Math.max(0, ...[...text.matchAll(/`+/g)].map(([ticks]) => ticks.length));
          const delimiter = "`".repeat(longest + 1);
          const padding = /^`|`$/.test(text) || (text.startsWith(" ") && text.endsWith(" ") && text.trim()) ? " " : "";
          text = `${delimiter}${padding}${text}${padding}${delimiter}`;
        }
        else if (mark.type === "bold") text = `**${text}**`;
        else if (mark.type === "italic") text = `*${text}*`;
      }
      return text;
    })
    .join("");
}

function serializeNode(node: TiptapNode): string {
  switch (node.type) {
    case "heading": {
      const level = Number(node.attrs?.level ?? 1);
      const hashes = "#".repeat(Math.max(1, Math.min(6, level)));
      const pfSec = typeof node.attrs?.pfSec === "string" ? node.attrs.pfSec.trim() : "";
      const text = serializeInline(node.content).trim();
      return pfSec ? `<!-- pf:sec=${pfSec} -->\n${hashes} ${text}` : `${hashes} ${text}`;
    }
    case "paragraph": {
      const pfSec = typeof node.attrs?.pfSec === "string" ? node.attrs.pfSec.trim() : "";
      const text = serializeInline(node.content);
      return pfSec ? `<!-- pf:sec=${pfSec} -->\n${text}` : text;
    }
    case "bulletList": {
      const items = (node.content ?? []).map((item) => serializeListItem(item, "- "));
      return items.join("\n");
    }
    case "orderedList": {
      const start = Number(node.attrs?.start ?? 1);
      const items = (node.content ?? []).map((item, idx) => serializeListItem(item, `${start + idx}. `));
      return items.join("\n");
    }
    case "blockquote": {
      const inner = (node.content ?? []).map(serializeNode).join("\n\n");
      return inner
        .split("\n")
        .map((ln) => `> ${ln}`)
        .join("\n");
    }
    case "codeBlock": {
      const code = (node.content ?? []).map((c) => c.text ?? "").join("");
      const language = typeof node.attrs?.language === "string" ? node.attrs.language : "";
      const longest = Math.max(2, ...[...code.matchAll(/^[ \t]*(`{3,})/gm)].map((match) => match[1].length));
      const fence = "`".repeat(longest + 1);
      return `${fence}${language}\n${code}\n${fence}`;
    }
    case "horizontalRule":
      return "---";
    default:
      return (node.content ?? []).map(serializeNode).join("\n\n");
  }
}

export function tiptapBlockToMarkdown(node: TiptapNode): string {
  return serializeNode(node);
}

export function tiptapJsonToMarkdown(doc: TiptapNode): string {
  const blocks = (doc.content ?? []).map(serializeNode).filter((b) => b.length > 0);
  return blocks.join("\n\n") + "\n";
}
