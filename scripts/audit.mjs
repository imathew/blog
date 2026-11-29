#!/usr/bin/env node
/**
 * Full browser, accessibility, HTML, and Lighthouse audit against built public/.
 */
import fs from "node:fs";
import http from "node:http";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";
import zlib from "node:zlib";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SITE_ROOT = path.resolve(__dirname, "..");
const TOOLS_PKG = path.join(process.env.TOOLS_DIR || path.join(SITE_ROOT, ".agents/tools"), "package.json");
const require = createRequire(TOOLS_PKG);

const { chromium } = require("playwright");
const AxeBuilder = require("@axe-core/playwright").default;
const lighthouse = require("lighthouse").default;
const { HtmlValidate } = require("html-validate");
const PUBLIC_DIR = path.resolve(process.env.HUGO_OUTPUT_DIR || path.join(SITE_ROOT, "public"));

const MIME_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".webmanifest": "application/manifest+json; charset=utf-8",
  ".xml": "application/xml; charset=utf-8",
  ".txt": "text/plain; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".webp": "image/webp",
  ".avif": "image/avif",
  ".woff2": "font/woff2",
  ".ico": "image/x-icon",
};

function startStaticServer(rootDir) {
  return new Promise((resolve, reject) => {
    const server = http.createServer((req, res) => {
      const urlPath = decodeURIComponent((req.url || "/").split("?")[0]);
      let filePath = path.join(rootDir, urlPath.replace(/^\/+/, ""));
      if (!filePath.startsWith(rootDir)) {
        res.writeHead(403).end();
        return;
      }
      if (fs.existsSync(filePath) && fs.statSync(filePath).isDirectory()) {
        filePath = path.join(filePath, "index.html");
      } else if (!fs.existsSync(filePath) && fs.existsSync(filePath + ".html")) {
        filePath = filePath + ".html";
      }
      if (!fs.existsSync(filePath) || !fs.statSync(filePath).isFile()) {
        res.writeHead(404, { "Content-Type": "text/plain" }).end("Not found");
        return;
      }
      const ext = path.extname(filePath).toLowerCase();
      const contentType = MIME_TYPES[ext] || "application/octet-stream";
      const compressible = [".html", ".css", ".js", ".json", ".webmanifest", ".xml", ".txt", ".svg"].includes(ext);
      const acceptEnc = String(req.headers["accept-encoding"] || "");
      if (compressible && acceptEnc.includes("gzip")) {
        res.writeHead(200, { "Content-Type": contentType, "Content-Encoding": "gzip", Vary: "Accept-Encoding" });
        fs.createReadStream(filePath).pipe(zlib.createGzip()).pipe(res);
      } else {
        res.writeHead(200, { "Content-Type": contentType });
        fs.createReadStream(filePath).pipe(res);
      }
    });
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      resolve({ server, baseUrl: `http://127.0.0.1:${addr.port}` });
    });
  });
}

function collectHtmlFiles(dir) {
  const results = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...collectHtmlFiles(full));
    } else if (entry.name.endsWith(".html")) {
      results.push(full);
    }
  }
  return results.sort();
}

async function runHtmlValidate(htmlFiles) {
  console.log(`\n==> 1/3 HTML validation (${htmlFiles.length} pages)...`);
  const validator = new HtmlValidate({
    extends: ["html-validate:recommended"],
    rules: {
      "void-style": "off",
      "no-trailing-whitespace": "off",
      "attribute-boolean-style": "off",
      "doctype-style": "off",
      // Dynamic Hugo asset URLs in gallery thumbnails + legacy 2012 article tables + Hugo alias pages + long article titles
      "no-inline-style": "off",
      "no-deprecated-attr": "off",
      "long-title": "off",
      "element-required-content": "off",
    },
  });
  let totalErrors = 0;
  let totalWarnings = 0;
  const byRule = new Map();
  for (const file of htmlFiles) {
    const rel = path.relative(PUBLIC_DIR, file);
    const content = fs.readFileSync(file, "utf8");
    const report = await validator.validateString(content, rel);
    for (const result of report.results) {
      for (const msg of result.messages) {
        if (msg.severity === 2) totalErrors++;
        else totalWarnings++;
        const key = `${msg.severity === 2 ? "ERR" : "WARN"}:${msg.ruleId}`;
        const entry = byRule.get(key) || { count: 0, samples: [] };
        entry.count++;
        if (entry.samples.length < 3) {
          entry.samples.push(`${rel}:${msg.line}:${msg.column} ${msg.message}`);
        }
        byRule.set(key, entry);
      }
    }
  }
  for (const [rule, info] of [...byRule.entries()].sort((a, b) => b[1].count - a[1].count)) {
    console.log(`  [${rule}] x${info.count} (e.g. ${info.samples[0]})`);
  }
  console.log(`  Summary: ${totalErrors} error(s), ${totalWarnings} warning(s)`);
  return { totalErrors, totalWarnings };
}

async function runAxeAndBrowserChecks(baseUrl, routes) {
  console.log(`\n==> 2/3 Playwright + axe-core WCAG AA checks (light & dark, desktop & mobile)...`);
  const browser = await chromium.launch({ headless: true });
  const failures = [];
  try {
    for (const colorScheme of ["light", "dark"]) {
      const context = await browser.newContext({
        colorScheme,
        viewport: { width: 1280, height: 800 },
      });
      const page = await context.newPage();

      for (const route of routes) {
        const localFailures = [];
        const consoleErrors = [];
        const pageErrors = [];
        const onConsole = (msg) => {
          if (msg.type() === "error") consoleErrors.push(msg.text());
        };
        const onPageErr = (err) => pageErrors.push(err.message);
        const onResponse = (resp) => {
          if (resp.url().startsWith(baseUrl) && resp.status() >= 400) {
            localFailures.push(`${resp.status()} ${resp.url()}`);
          }
        };
        page.on("console", onConsole);
        page.on("pageerror", onPageErr);
        page.on("response", onResponse);

        await page.goto(baseUrl + route, { waitUntil: "networkidle" });
        // Step-scroll through the page and let visible lazy-loaded local images finish decoding
        await page.evaluate(async () => {
          const step = Math.max(window.innerHeight, 600);
          for (let y = 0; y <= document.body.scrollHeight; y += step) {
            window.scrollTo(0, y);
            await new Promise((r) => setTimeout(r, 80));
          }
          await new Promise((r) => setTimeout(r, 200));
          window.scrollTo(0, 0);
        });
        await page.waitForLoadState("networkidle");

        const rawAxe = await new AxeBuilder({ page })
          .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
          .analyze();
        // Exclude third-party cross-origin iframe internals (n.target.length > 1), while keeping frame-title on our own <iframe>
        const axeViolations = rawAxe.violations
          .map((v) => ({
            ...v,
            nodes: v.nodes.filter((n) => n.target.length === 1 && !Array.isArray(n.target[0])),
          }))
          .filter((v) => v.nodes.length > 0);

        const domMetrics = await page.evaluate((origin) => {
          const imgs = Array.from(document.querySelectorAll("img"));
          const brokenImgs = imgs
            .filter((img) => {
              const src = img.currentSrc || img.src || "";
              const isLocal = src.startsWith(origin) || src.startsWith("/");
              const isVisible = typeof img.checkVisibility === "function" ? img.checkVisibility() : img.offsetParent !== null;
              return isLocal && isVisible && (!img.complete || img.naturalWidth === 0);
            })
            .map((img) => img.currentSrc || img.src);
          const overflow = document.documentElement.scrollWidth > window.innerWidth;
          return { brokenImgs, overflow };
        }, baseUrl);

        // Filter out third-party YouTube/embed permissions-policy noise
        const ownConsoleErrors = consoleErrors.filter((t) => !t.includes("picture-in-picture"));

        page.off("console", onConsole);
        page.off("pageerror", onPageErr);
        page.off("response", onResponse);

        if (axeViolations.length || localFailures.length || ownConsoleErrors.length || pageErrors.length || domMetrics.brokenImgs.length || domMetrics.overflow) {
          failures.push({
            route,
            colorScheme,
            violations: axeViolations,
            localFailures,
            consoleErrors: ownConsoleErrors,
            pageErrors,
            brokenImgs: domMetrics.brokenImgs,
            overflow: domMetrics.overflow,
          });
        }
      }

      // Interactive gallery lightbox + mobile overflow check (once per colorScheme)
      await page.setViewportSize({ width: 375, height: 812 });
      await page.goto(baseUrl + "/2013/06/the-silverstone-sg05-for-a-steambox-and-htpc/", { waitUntil: "networkidle" });
      const mobileOverflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
      await page.click(".gallery a[href^='#lb-']");
      await page.waitForTimeout(150);
      const lightboxVisible = await page.locator(".lightbox:target").isVisible();
      const lbAxe = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
        .analyze();
      if (mobileOverflow || !lightboxVisible || lbAxe.violations.length) {
        failures.push({
          route: "lightbox+mobile(375px)",
          colorScheme,
          violations: lbAxe.violations,
          mobileOverflow,
          lightboxVisible,
        });
      }

      await context.close();
    }
  } finally {
    await browser.close();
  }

  if (failures.length === 0) {
    console.log(`  PASS: 0 axe WCAG 2.2 AA violations, 0 broken images, 0 console/404 errors across ${routes.length} routes (light & dark).`);
  } else {
    for (const f of failures) {
      console.log(`  FAIL [${f.colorScheme}] ${f.route}:`);
      for (const v of f.violations || []) {
        const nodes = v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ");
        console.log(`    - axe(${v.impact}) ${v.id}: ${v.help} -> ${nodes}`);
      }
      if (f.localFailures?.length) console.log(`    - HTTP failures: ${f.localFailures.join(", ")}`);
      if (f.consoleErrors?.length) console.log(`    - console errors: ${f.consoleErrors.join(", ")}`);
      if (f.pageErrors?.length) console.log(`    - page errors: ${f.pageErrors.join(", ")}`);
      if (f.brokenImgs?.length) console.log(`    - broken images: ${f.brokenImgs.join(", ")}`);
      if (f.overflow) console.log(`    - horizontal overflow at 1280px`);
      if (f.mobileOverflow) console.log(`    - horizontal overflow at 375px`);
      if (f.lightboxVisible === false) console.log(`    - lightbox did not open on click`);
    }
  }
  return failures;
}

async function runLighthouse(baseUrl, routes) {
  console.log(`\n==> 3/3 Lighthouse audit (Performance, Accessibility, Best Practices, SEO)...`);
  const chromePath = chromium.executablePath();
  // Launch headless Chromium with remote debugging for Lighthouse
  const browser = await chromium.launch({
    headless: true,
    executablePath: chromePath,
    args: ["--remote-debugging-port=9222", "--no-sandbox"],
  });
  const summaries = [];
  try {
    for (const route of routes) {
      const result = await lighthouse(baseUrl + route, {
        port: 9222,
        output: "json",
        logLevel: "error",
        onlyCategories: ["performance", "accessibility", "best-practices", "seo"],
        // Disable simulated throttling only? Keep default mobile Lighthouse emulation just like web.dev!
      });
      const cats = result.lhr.categories;
      const scores = {
        route,
        perf: Math.round((cats.performance.score || 0) * 100),
        a11y: Math.round((cats.accessibility.score || 0) * 100),
        bp: Math.round((cats["best-practices"].score || 0) * 100),
        seo: Math.round((cats.seo.score || 0) * 100),
      };
      const nonPassing = Object.values(result.lhr.audits)
        .filter((a) => a.score !== null && a.score < 1 && a.scoreDisplayMode !== "informative" && a.scoreDisplayMode !== "notApplicable")
        .map((a) => `${a.id} (${Math.round(a.score * 100)}): ${a.title}`);
      summaries.push({ ...scores, nonPassing });
      console.log(`  ${route.padEnd(55)} Perf=${scores.perf} A11y=${scores.a11y} BP=${scores.bp} SEO=${scores.seo}`);
      for (const item of nonPassing) {
        console.log(`    * ${item}`);
      }
    }
  } finally {
    await browser.close();
  }
  return summaries;
}

async function main() {
  if (!fs.existsSync(PUBLIC_DIR)) {
    console.error(`Build directory not found: ${PUBLIC_DIR}`);
    process.exit(2);
  }
  const htmlFiles = collectHtmlFiles(PUBLIC_DIR);
  const routes = [
    "/",
    "/categories/technology/",
    "/2025/12/favourite-songs-of-2025/",
    "/2016/11/a-new-tiebreaker-for-footy-tipping/",
    "/2013/06/the-silverstone-sg05-for-a-steambox-and-htpc/",
    "/2013/03/force-rgb-mode-in-mac-os-x-to-fix-the-picture-quality-of-an-external-monitor/",
    "/2009/10/converting-wtv-to-mpg-in-windows-7/",
    "/404.html",
  ];

  const htmlRes = await runHtmlValidate(htmlFiles);
  const { server, baseUrl } = await startStaticServer(PUBLIC_DIR);
  try {
    const axeFailures = await runAxeAndBrowserChecks(baseUrl, routes);
    const lhSummaries = await runLighthouse(baseUrl, [
      "/",
      "/2025/12/favourite-songs-of-2025/",
      "/2013/06/the-silverstone-sg05-for-a-steambox-and-htpc/",
      "/2013/03/force-rgb-mode-in-mac-os-x-to-fix-the-picture-quality-of-an-external-monitor/",
    ]);
    const hasLhFailure = lhSummaries.some((s) => s.a11y < 100 || s.bp < 100);
    if (htmlRes.totalErrors > 0 || axeFailures.length > 0 || hasLhFailure) {
      process.exitCode = 1;
    }
  } finally {
    server.close();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
