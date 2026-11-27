import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import App, { slotPath } from "./App";
import Assets from "./Assets";
import Library from "./Library";
import Rebuttal from "./Rebuttal";
import Review from "./Review";
import Search from "./Search";
import Submission from "./Submission";
import "./styles.css";

const container = document.getElementById("root");
if (!container) {
  throw new Error("Missing #root container");
}

const libraryRoute = ["/library", "/library/"].includes(window.location.pathname);
const searchRoute = ["/search", "/search/"].includes(window.location.pathname);
const assetsRoute = ["/assets", "/assets/"].includes(window.location.pathname);
const reviewRoute = ["/review", "/review/"].includes(window.location.pathname);
const rebuttalRoute = ["/rebuttal", "/rebuttal/"].includes(window.location.pathname);
const submissionRoute = ["/submission", "/submission/"].includes(window.location.pathname);
const overviewRoute = window.location.pathname === "/" || slotPath(window.location.pathname) !== null;
if (rebuttalRoute) document.title = "PaperFlow · 审稿回复";
if (submissionRoute) document.title = "PaperFlow · 期刊迁徙";
if (reviewRoute) document.title = "PaperFlow · Word 审阅";
if (libraryRoute) document.title = "PaperFlow · 文献库";
if (searchRoute) document.title = "PaperFlow · 索引与检索";
if (assetsRoute) document.title = "PaperFlow · 实验资产";

function NotFound() {
  return (
    <main className="mx-auto max-w-3xl space-y-4 px-6 py-8">
      <h1 className="text-xl font-semibold">找不到此工作台页面</h1>
      <p className="text-muted">请检查地址，或从工作区总览打开对应页面。</p>
      <a href="/" className="text-accent underline">返回工作区</a>
    </main>
  );
}

createRoot(container).render(
  <StrictMode>
    {rebuttalRoute ? <Rebuttal /> : submissionRoute ? <Submission /> : reviewRoute ? <Review /> : assetsRoute ? <Assets /> : libraryRoute ? <Library /> : searchRoute ? <Search /> : overviewRoute ? <App /> : <NotFound />}
  </StrictMode>,
);
