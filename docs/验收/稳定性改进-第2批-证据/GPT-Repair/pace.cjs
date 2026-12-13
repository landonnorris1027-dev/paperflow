// Pace browser actions only. No changes to assertions, timeouts, routes or responses.
const path = require("node:path");
const { chromium } = require(require.resolve("playwright", {paths: [
  process.env.PLAYWRIGHT_PATH, process.cwd(), path.resolve("web"), path.resolve("desktop"),
  "D:/DeepSeekHarness/dsh-home/profiles/desktop/node_modules"
].filter(Boolean)}));
const launch = chromium.launch.bind(chromium);
chromium.launch = options => launch({ ...options, slowMo: 350 });
