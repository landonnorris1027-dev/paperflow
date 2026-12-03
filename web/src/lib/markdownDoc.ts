/**
 * Deterministic Markdown <-> Tiptap HTML conversion preserving `<!-- pf:sec=... -->`
 * section anchors and common academic Markdown blocks.
 */

const ANCHOR_LINE_RE = /^\s*<!--\s*pf:sec=([A-Za-z0-9_.:-]+)\s*-->\s*$/;
const HEADING_LINE_RE = /^(#{1,6})\s+(.+?)\s*$/;
const FENCE_LINE_RE = /^\s*(```|~~~)(.*)$/;

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function inlineMdToHtml(text: string): string {
  let out = escapeHtml(text);
  // Inline code first
  out = out.replace(/`([^`]+)`/g, "<code>$1</code>");
  // Bold **...**
  out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  // Italic *...*
  out = out.replace(/(?<!\*)\*([^*]+)\*(?!\*)/g, "<em>$1</em>");
  return out;
}

export function markdownToTiptapHtml(markdown: string): string {
  const lines = markdown.replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n");
  const blocks: string[] = [];
  let i = 0;
  let pendingAnchor: string | null = null;

  while (i < lines.length) {
    const line = lines[i];

    const anchorMatch = ANCHOR_LINE_RE.exec(line);
    if (anchorMatch) {
      pendingAnchor = anchorMatch[1];
      i += 1;
      continue;
    }

    const fenceMatch = FENCE_LINE_RE.exec(line);
    if (fenceMatch) {
      const fenceToken = fenceMatch[1];
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith(fenceToken)) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      if (pendingAnchor) {
        blocks.push(`<p data-pf-sec="${escapeHtml(pendingAnchor)}"></p>`);
        pendingAnchor = null;
      }
      blocks.push(`<pre><code>${escapeHtml(codeLines.join("\n"))}</code></pre>`);
      continue;
    }

    const headingMatch = HEADING_LINE_RE.exec(line);
    if (headingMatch) {
      const level = headingMatch[1].length;
      const title = headingMatch[2];
      const attr = pendingAnchor ? ` data-pf-sec="${escapeHtml(pendingAnchor)}"` : "";
      pendingAnchor = null;
      blocks.push(`<h${level}${attr}>${inlineMdToHtml(title)}</h${level}>`);
      i += 1;
      continue;
    }

    if (!line.trim()) {
      i += 1;
      continue;
    }

    if (line.trim() === "---" || line.trim() === "***") {
      blocks.push("<hr>");
      i += 1;
      continue;
    }

    if (line.startsWith("> ")) {
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i].startsWith("> ")) {
        quoteLines.push(lines[i].slice(2));
        i += 1;
      }
      blocks.push(`<blockquote><p>${inlineMdToHtml(quoteLines.join("\n"))}</p></blockquote>`);
      continue;
    }

    if (/^\s*[-*+]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        items.push(`<li><p>${inlineMdToHtml(lines[i].replace(/^\s*[-*+]\s+/, ""))}</p></li>`);
        i += 1;
      }
      blocks.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    if (/^\s*\d+\.\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(`<li><p>${inlineMdToHtml(lines[i].replace(/^\s*\d+\.\s+/, ""))}</p></li>`);
        i += 1;
      }
      blocks.push(`<ol>${items.join("")}</ol>`);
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
      !/^\s*[-*+]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i])
    ) {
      paraLines.push(lines[i]);
      i += 1;
    }
    const attr = pendingAnchor ? ` data-pf-sec="${escapeHtml(pendingAnchor)}"` : "";
    pendingAnchor = null;
    blocks.push(`<p${attr}>${paraLines.map(inlineMdToHtml).join("<br>")}</p>`);
  }

  return blocks.join("") || "<p></p>";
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

function serializeInline(nodes: TiptapNode[] | undefined): string {
  if (!nodes || nodes.length === 0) return "";
  return nodes
    .map((node) => {
      if (node.type === "hardBreak") return "\n";
      if (node.type !== "text") return serializeInline(node.content);
      let text = node.text ?? "";
      const marks = node.marks ?? [];
      for (const mark of marks) {
        if (mark.type === "code") text = `\`${text}\``;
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
      const items = (node.content ?? []).map((item) => {
        const inner = (item.content ?? []).map(serializeNode).join("\n").trim();
        return `- ${inner}`;
      });
      return items.join("\n");
    }
    case "orderedList": {
      const start = Number(node.attrs?.start ?? 1);
      const items = (node.content ?? []).map((item, idx) => {
        const inner = (item.content ?? []).map(serializeNode).join("\n").trim();
        return `${start + idx}. ${inner}`;
      });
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
      return `\`\`\`\n${code}\n\`\`\``;
    }
    case "horizontalRule":
      return "---";
    default:
      return (node.content ?? []).map(serializeNode).join("\n\n");
  }
}

export function tiptapJsonToMarkdown(doc: TiptapNode): string {
  const blocks = (doc.content ?? []).map(serializeNode).filter((b) => b.length > 0);
  return blocks.join("\n\n") + "\n";
}
