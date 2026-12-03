import { createContext, useContext, useEffect, useState } from "react";
import type { ReactNode } from "react";

export type PaperFont = "sans" | "serif";

interface TypographyContextValue {
  paperFont: PaperFont;
  setPaperFont: (font: PaperFont) => void;
}

const STORAGE_KEY = "paperflow.typography.font";

const TypographyContext = createContext<TypographyContextValue | null>(null);

function readStoredFont(): PaperFont {
  try {
    const saved = window.localStorage.getItem(STORAGE_KEY);
    return saved === "sans" ? "sans" : "serif";
  } catch {
    return "serif";
  }
}

export function TypographyProvider({ children }: { children: ReactNode }) {
  const [paperFont, setPaperFontState] = useState<PaperFont>(readStoredFont);

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_KEY, paperFont);
    } catch {
      // Ignore storage failures under restricted browser environments.
    }
  }, [paperFont]);

  return (
    <TypographyContext.Provider
      value={{
        paperFont,
        setPaperFont: setPaperFontState,
      }}
    >
      {children}
    </TypographyContext.Provider>
  );
}

export function useTypography(): TypographyContextValue {
  const ctx = useContext(TypographyContext);
  if (!ctx) {
    return {
      paperFont: "serif",
      setPaperFont: () => {},
    };
  }
  return ctx;
}
