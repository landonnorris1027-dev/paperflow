// Wait at the diagnostic screenshot for the workbench refresh after saving.
// Observe real responses only. Do not alter routes, assertions or timeouts.
const path = require("node:path");
const { chromium } = require(require.resolve("playwright", {paths: [
  process.env.PLAYWRIGHT_PATH, process.cwd(), path.resolve("web"), path.resolve("desktop"),
  "D:/DeepSeekHarness/dsh-home/profiles/desktop/node_modules"
].filter(Boolean)}));
const launch = chromium.launch.bind(chromium);
chromium.launch = async options => {
  const browser = await launch(options);
  const newContext = browser.newContext.bind(browser);
  browser.newContext = async opts => {
    const context = await newContext(opts);
    context.on("page", page => {
      let refreshed = 0;
      const match = res => res.url().endsWith("/api/agent/options?refresh=true") && res.status() === 200;
      page.on("response", res => { if (match(res)) refreshed++; });
      const screenshot = page.screenshot.bind(page);
      page.screenshot = async args => {
        const bytes = await screenshot(args);
        if (args.path.endsWith("diagnostics-backend-1440.png")) {
          console.log("Completed option refreshes at screenshot:", refreshed);
          while (refreshed < 2) await page.waitForResponse(match, {timeout:10000});
          console.log("Workbench options refreshed");
        }
        return bytes;
      };
    });
    return context;
  };
  return browser;
};
