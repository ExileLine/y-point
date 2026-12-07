import assert from "node:assert/strict";
import { chromium, firefox, webkit } from "playwright";

const engines = { chrome: chromium, chromium, firefox, webkit };

export async function launchVerificationBrowser(browserName = process.env.YP_VERIFY_BROWSER || "chrome") {
  assert.ok(Object.hasOwn(engines, browserName), `未知的浏览器 ${browserName}`);
  const browser = await engines[browserName].launch({
    headless: true,
    ...(browserName === "chrome" && (process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" })),
  });
  console.log(`浏览器 ${browserName} ${browser.version()}`);
  return browser;
}
