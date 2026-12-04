import { useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Extension } from "@tiptap/core";
import { EditorContent, useEditor } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import type { DocumentSection } from "../../api/types";

import { markdownToTiptapHtml } from "../../lib/markdownDoc";
import { markdownSelection, updateMarkdown } from "../../lib/editorMarkdownSource";
import { createEditorDiffsPlugin, editorDiffsKey, type EditorDiff, type EditorDiffWidget } from "../../lib/editorDiffs";

const InlineDiffs = Extension.create({
  name: "paperflowInlineDiffs",
  addProseMirrorPlugins: () => [createEditorDiffsPlugin()],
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
  renderDiff,
  onChangeMarkdown,
  onSaveNow,
  onSelectionChange,
  onActiveSectionChange,
}: {
  markdown: string;
  editable: boolean;
  docKey: string;
  diffs: EditorDiff[];
  sections: DocumentSection[];
  renderDiff: (diff: EditorDiff) => ReactNode;
  onChangeMarkdown: (nextMarkdown: string) => void;
  onSaveNow: () => void;
  onSelectionChange: (selection: EditorSelectionInfo | null) => void;
  onActiveSectionChange: (sectionId: string | null) => void;
}) {
  const lastSerializedRef = useRef<string>(markdown);
  const lastDocKeyRef = useRef<string>(docKey);
  const suppressUpdateRef = useRef(false);
  const widgetContainers = useRef(new Map<string, HTMLDivElement>());
  const [widgets, setWidgets] = useState<EditorDiffWidget[]>([]);

  const editor = useEditor({
    extensions: [StarterKit, PfSectionAnchor, InlineDiffs],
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
        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
          event.preventDefault();
          onSaveNow();
          return true;
        }
        return false;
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
      onSelectionChange(selection ? { ...selection, sectionId: activeSec } : null);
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
        emitUpdate: false, parseOptions: { preserveWhitespace: "full" },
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
    editor.view.dispatch(editor.state.tr.setMeta(editorDiffsKey, { widgets: nextWidgets, markdown, sections }));
    setWidgets(nextWidgets);
  }, [editor, diffs, markdown, sections]);

  return (
    <>
      <EditorContent editor={editor} />
      {widgets.map((widget) => createPortal(renderDiff(widget), widget.container, widget.key))}
    </>
  );
}
