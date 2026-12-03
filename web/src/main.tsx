import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import App from "./App";
import { TypographyProvider } from "./lib/typography";
import "./styles.css";

const container = document.getElementById("root");
if (!container) {
  throw new Error("Missing #root container");
}

createRoot(container).render(
  <StrictMode>
    <TypographyProvider>
      <App />
    </TypographyProvider>
  </StrictMode>,
);
