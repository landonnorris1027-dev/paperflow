import { useEffect, useRef } from "react";
import { Extension } from "@tiptap/core";
import { EditorContent, useEditor } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";

import { markdownToTiptapHtml, tiptapJsonToMarkdown } from "../../lib/markdownDoc";

const PfSectionAnchor = Extension.create({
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
  onChangeMarkdown,
  onSaveNow,
  onSelectionChange,
  onActiveSectionChange,
}: {
  markdown: string;
  editable: boolean;
  docKey: string;
  onChangeMarkdown: (nextMarkdown: string) => void;
  onSaveNow: () => void;
  onSelectionChange: (selection: EditorSelectionInfo | null) => void;
  onActiveSectionChange: (sectionId: string | null) => void;
}) {
  const lastSerializedRef = useRef<string>(markdown);
  const lastDocKeyRef = useRef<string>(docKey);
  const suppressUpdateRef = useRef(false);

  const editor = useEditor({
    extensions: [StarterKit, PfSectionAnchor],
    content: markdownToTiptapHtml(markdown),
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
      const nextMd = tiptapJsonToMarkdown(instance.getJSON() as { type: string });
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

      if (to > from) {
        const selected = instance.state.doc.textBetween(from, to, "\n\n").trim();
        if (selected) {
          const currentMd = lastSerializedRef.current;
          const idx = currentMd.indexOf(selected);
          const start = idx >= 0 ? idx : 0;
          const end = idx >= 0 ? idx + selected.length : selected.length;
          onSelectionChange({ text: selected, sectionId: activeSec, start, end });
          return;
        }
      }
      onSelectionChange(null);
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
      editor.commands.setContent(markdownToTiptapHtml(markdown), { emitUpdate: false });
      suppressUpdateRef.current = false;
    }
  }, [editor, markdown, docKey]);

  return <EditorContent editor={editor} />;
}
