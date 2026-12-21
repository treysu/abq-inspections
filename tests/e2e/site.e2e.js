// Headless browser checks of the built site (dist/).
// Usage: node tests/e2e/site.e2e.js [distDir] [screenshotDir]
// Needs the playwright npm package: either resolvable as "playwright", or
// point PLAYWRIGHT_MODULE at an existing install, e.g.
//   PLAYWRIGHT_MODULE=C:/workspace/dev/active/meal-planner/node_modules/playwright
const path = require("path");
const fs = require("fs");
const http = require("http");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const dist = path.resolve(process.argv[2] || "dist");
const out = path.resolve(process.argv[3] || "build/e2e-shots");
fs.mkdirSync(out, { recursive: true });
const latest = JSON.parse(fs.readFileSync(path.join(dist, "data", "latest.json"), "utf8"));
const TOTAL = latest.num_establishments_total;
// The default period is the last 180 days before the newest report's end.
const index = JSON.parse(fs.readFileSync(path.join(dist, "data", "index.json"), "utf8"));
const refMs = Date.parse(latest.week_end + "T00:00:00Z");
const inPeriod = (h) => Math.round((refMs - Date.parse(h.date + "T00:00:00Z")) / 86400000) <= 180;
const RECENT = index.places.filter((p) => p.history.some(inPeriod)).length;
const RECENT_MAPPED = index.places.filter((p) => p.lat != null && p.history.some(inPeriod)).length;
const SEV = { approved: 0, conditional: 1, unsatisfactory: 2, closure: 3 };

const TYPES = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json",
  ".svg": "image/svg+xml", ".png": "image/png", ".pdf": "application/pdf", ".xml": "application/atom+xml", ".csv": "text/csv" };
const server = http.createServer((req, res) => {
  let p = decodeURIComponent(req.url.split("?")[0].split("#")[0]);
  if (p.endsWith("/")) p += "index.html";
  const f = path.join(dist, p);
  if (!f.startsWith(dist) || !fs.existsSync(f) || fs.statSync(f).isDirectory()) { res.writeHead(404); res.end("nf"); return; }
  res.writeHead(200, { "Content-Type": TYPES[path.extname(f)] || "application/octet-stream" });
  fs.createReadStream(f).pipe(res);
});

const results = [];
function check(name, ok, detail) { results.push({ name, ok: !!ok, detail }); console.log((ok ? "PASS " : "FAIL ") + name + (detail ? "  — " + detail : "")); }

(async () => {
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const base = `http://127.0.0.1:${server.address().port}/`;
  const browser = await chromium.launch();
  try {
    // ---------------- Desktop ----------------
    const ctx = await browser.newContext({ viewport: { width: 1366, height: 860 }, geolocation: { latitude: 35.0844, longitude: -106.6504 }, permissions: ["geolocation"] });
    const page = await ctx.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
    page.on("console", (m) => { if (m.type() === "error") errors.push("console: " + m.text()); });
    const failedReqs = [];
    page.on("requestfailed", (r) => { if (!/ERR_ABORTED/.test(r.failure().errorText)) failedReqs.push(r.url() + " " + r.failure().errorText); });
    page.on("response", (r) => { if (r.status() >= 400) failedReqs.push(r.status() + " " + r.url()); });

    await page.goto(base);
    await page.waitForSelector(".result-item", { timeout: 15000 });
    const count = await page.textContent("#count");
    check("default period is the last 6 months", count.startsWith(`Showing ${RECENT} restaurants inspected in the last 6 months`) && RECENT < TOTAL, count);
    check("first page of list is limited", (await page.$$(".result-item")).length === Math.min(150, RECENT));
    check("summary card filled", /Latest report/.test(await page.textContent("#summary")));
    check("closures list starts collapsed", await page.isHidden("#alerts") && (await page.getAttribute("#alerts-toggle", "aria-expanded")) === "false");
    await page.click("#alerts-toggle");
    check("closures toggle opens the list", await page.isVisible("#alerts .alert-item") && (await page.getAttribute("#alerts-toggle", "aria-expanded")) === "true");
    await page.click("#alerts-toggle");
    check("toolbar fits on one row (desktop)", await page.evaluate(() => {
      const a = document.getElementById("days").getBoundingClientRect(), b = document.getElementById("near-btn").getBoundingClientRect();
      return Math.abs(a.top - b.top) < 4;
    }));
    check("badges carry a shape icon", (await page.$$(".result-item .badge svg.shape-icon")).length > 0);
    await page.waitForTimeout(800);
    // Markers are canvas circle markers: one per mapped restaurant, no clustering.
    const dots = () => page.evaluate(() => {
      const out = [];
      abqMap.eachLayer((l) => { if (l.options && l.options.result && l.getLatLng) out.push(l.getLatLng().lat.toFixed(6) + "," + l.getLatLng().lng.toFixed(6)); });
      return out.sort();
    });
    const mapped = latest.num_establishments_published;
    let d0 = await dots();
    check("one dot per mapped restaurant in the period", d0.length === RECENT_MAPPED, `${d0.length} dots, ${RECENT_MAPPED} mapped in period`);
    check("no clustering library loaded", await page.evaluate(() => typeof L.markerClusterGroup === "undefined"));

    // Stability: zooming and panning never moves, merges or drops a dot.
    await page.evaluate(() => { abqMap.setZoom(15, { animate: false }); abqMap.panBy([300, 200], { animate: false }); });
    await page.waitForTimeout(300);
    let d1 = await dots();
    await page.mouse.move(900, 400); await page.mouse.down();
    for (let i = 1; i <= 6; i++) await page.mouse.move(900 - i * 50, 400 + i * 30);
    await page.mouse.up();
    await page.mouse.wheel(0, 240); await page.waitForTimeout(800);
    let d2 = await dots();
    check("dots keep fixed coordinates through zoom/pan/drag", JSON.stringify(d0) === JSON.stringify(d1) && JSON.stringify(d1) === JSON.stringify(d2));
    await page.evaluate(() => { abqMap.setZoom(11, { animate: false }); });
    await page.waitForTimeout(200);
    check("ring legend hidden at overview zoom", await page.isHidden(".legend-note"));
    await page.evaluate(() => { abqMap.setView([35.083, -106.63], 13, { animate: false }); });
    await page.waitForTimeout(200);
    check("ring legend shown when zoomed in", await page.isVisible(".legend-note"));
    const ringed = await page.evaluate(() => { let n = 0; abqMap.eachLayer((l) => { if (l.options && l.options.ring) n++; }); return n; });
    const expectRinged = index.places.filter((p) => p.lat != null && p.history.some(inPeriod) && p.history.some((h, i) =>
      i > 0 && inPeriod(h) && h.date !== p.latest_date && SEV[h.result] >= 2 && SEV[h.result] > SEV[p.latest_result])).length;
    check("rings mark an earlier failed/closed result", ringed === expectRinged && ringed > 0, `${ringed} ringed, expected ${expectRinged}`);
    await page.evaluate(() => { abqMap.setZoom(11, { animate: false }); });
    await page.screenshot({ path: path.join(out, "1-desktop-home.png") });

    // Period: all time shows everything, and the hash records it
    await page.selectOption("#days", "all");
    await page.waitForFunction(() => /d=all/.test(location.hash));
    check("all time shows every restaurant", (await page.textContent("#count")).startsWith(`Showing ${TOTAL} restaurants`) && (await dots()).length === mapped, await page.textContent("#count"));
    await page.selectOption("#days", "180");
    await page.waitForFunction(() => !/d=/.test(location.hash));
    await page.click('[data-action="all-time"]');
    check("'include older' link switches to all time", (await page.inputValue("#days")) === "all");
    await page.selectOption("#days", "180");

    // Search
    await page.fill("#q", "pizza");
    await page.waitForFunction(() => /q=pizza/.test(location.hash));
    const names = await page.$$eval(".ri-name", (els) => els.map((e) => e.textContent));
    const addrs = await page.$$eval(".result-item", (els) => els.map((e) => e.textContent.toLowerCase()));
    check("search filters list", names.length > 0 && addrs.every((t) => t.includes("pizza")), names.length + " results");
    await page.screenshot({ path: path.join(out, "2-search.png") });

    // Open a detail
    await page.click(".result-item");
    await page.waitForSelector(".timeline .insp");
    check("detail opens with timeline", await page.isVisible("#detail-view"));
    check("hash has place", /place=/.test(await page.evaluate(() => location.hash)));
    check("title updated", /· ABQ Restaurant Inspections/.test(await page.title()));
    const pdfHref = await page.getAttribute(".source-link", "href");
    const pdfResp = await page.request.get(base + pdfHref.split("#")[0]);
    check("source PDF link resolves", pdfResp.status() === 200, pdfHref);
    check("selected marker highlighted", (await page.evaluate(() => { let n = 0; abqMap.eachLayer((l) => { if (l.options && l.options.fill === false && l.options.interactive === false && l.getRadius) n++; }); return n; })) === 1);
    await page.screenshot({ path: path.join(out, "3-detail.png") });

    // Back button -> list, search preserved
    await page.click('[data-action="back"]');
    await page.waitForSelector("#list-view:not([hidden])");
    check("back returns to list, keeps search", (await page.inputValue("#q")) === "pizza" && !/place=/.test(await page.evaluate(() => location.hash)));

    // Browser back/forward
    await page.click(".result-item");
    await page.waitForSelector(".timeline .insp");
    await page.goBack();
    await page.waitForSelector("#list-view:not([hidden])");
    check("browser back closes detail", await page.isHidden("#detail-view"));
    await page.goForward();
    await page.waitForSelector("#detail-view:not([hidden])");
    check("browser forward reopens detail", true);
    await page.keyboard.press("Escape");
    check("Escape closes detail", await page.isHidden("#detail-view"));

    // Recent bad -> filter
    await page.fill("#q", "");
    await page.waitForFunction(() => !/q=/.test(location.hash));
    await page.click("#alerts-toggle");
    await page.click('[data-action="show-recent-bad"]');
    const h = await page.evaluate(() => decodeURIComponent(location.hash));
    check("'See all' applies closure/unsat 30d filter", /r=unsatisfactory,closure/.test(h) && /d=30/.test(h), h);
    check("filter badge shows 1", (await page.textContent("#filters-badge")).trim() === "1");
    check("period select follows the filter", (await page.inputValue("#days")) === "30");
    const badges = await page.$$eval(".result-item .badge", (els) => els.map((e) => e.className));
    check("severity sort puts worst first", badges.length > 0 && /closure|unsatisfactory/.test(badges[0]), badges[0]);
    await page.click("#filters-btn");
    await page.screenshot({ path: path.join(out, "4-filters.png") });
    await page.click("#reset");
    check("reset clears filters", (await page.textContent("#count")).startsWith(`Showing ${RECENT} `) && (await page.evaluate(() => location.hash)) === "");

    // Category filter
    const opts = await page.$$eval("#category option", (o) => o.map((x) => x.value));
    await page.selectOption("#category", opts[1]);
    await page.waitForTimeout(200);
    const cat = await page.inputValue("#category") + " [" + opts.length + " opts, hash " + (await page.evaluate(() => location.hash)) + "]";
    check("category filter narrows list", !(await page.textContent("#count")).startsWith(`Showing ${RECENT} `), cat + ": " + (await page.textContent("#count")));
    await page.click("#reset");

    // Near me
    await page.click("#near-btn");
    await page.waitForSelector(".result-item .dist");
    check("near me sorts by distance", (await page.inputValue("#sort")) === "near", await page.textContent(".result-item .dist"));
    await page.screenshot({ path: path.join(out, "5-near.png") });

    // Deep link
    const someId = await page.evaluate(() => fetch("data/index.json").then((r) => r.json()).then((d) => d.places.find((p) => p.latest_result === "closure").id));
    const p2 = await ctx.newPage();
    p2.on("pageerror", (e) => errors.push("p2 pageerror: " + e.message));
    await p2.goto(base + "#place=" + someId + "&r=closure");
    await p2.waitForSelector(".timeline .insp");
    check("deep link opens detail", true, someId);
    await p2.click('[data-action="back"]');
    await p2.waitForSelector("#list-view:not([hidden])");
    check("deep link filter applied", !(await p2.isChecked('input[name="result"][value="approved"]')) && /Showing/.test(await p2.textContent("#count")), await p2.textContent("#count"));
    await p2.goto(base + "#place=does-not-exist");
    await p2.waitForSelector(".result-item");
    check("unknown place id falls back to list", await p2.isHidden("#detail-view"));

    // Theme toggle: system (light here) -> light -> dark -> system
    const theme = () => page.evaluate(() => document.documentElement.getAttribute("data-theme"));
    const pref = () => page.getAttribute(".theme-toggle", "data-pref");
    check("theme starts as system/light", (await pref()) === "system" && (await theme()) === "light");
    await page.click(".theme-toggle");
    check("toggle -> light", (await pref()) === "light" && (await theme()) === "light");
    await page.click(".theme-toggle");
    check("toggle -> dark", (await pref()) === "dark" && (await theme()) === "dark");
    const tileFilter = await page.evaluate(() => getComputedStyle(document.querySelector(".leaflet-tile-pane")).filter);
    check("dark theme darkens map tiles", /invert/.test(tileFilter), tileFilter);
    await page.reload();
    await page.waitForSelector(".result-item");
    check("theme choice persists across reload", (await theme()) === "dark");
    await page.screenshot({ path: path.join(out, "5b-dark-toggle.png") });

    // About page
    await page.goto(base + "about.html");
    check("theme choice carries to About page", (await theme()) === "dark");
    await page.click(".theme-toggle");
    check("toggle -> back to system", (await pref()) === "system" && (await theme()) === "light");
    await page.waitForSelector("#reports table");
    const rows = await page.$$("#reports tbody tr");
    check("about page lists reports", rows.length === latest.reports.length, rows.length + " rows");
    await page.screenshot({ path: path.join(out, "6-about.png"), fullPage: true });

    for (const f of ["feed.xml", "downloads/inspections.csv", "downloads/violations.csv", "downloads/inspections.sqlite", "og-image.png", "favicon.svg", "robots.txt", "404.html"]) {
      const r = await page.request.get(base + f);
      check("serves " + f, r.status() === 200);
    }
    check("no JS errors (desktop)", errors.length === 0, errors.join(" | "));
    check("no failed requests", failedReqs.length === 0, failedReqs.slice(0, 5).join(" | "));

    // ---------------- Mobile + dark ----------------
    const m = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, colorScheme: "dark" });
    const mp = await m.newPage();
    const merr = [];
    mp.on("pageerror", (e) => merr.push(e.message));
    await mp.goto(base);
    await mp.waitForSelector(".result-item");
    check("mobile: list visible, map hidden", await mp.isVisible("#results") && (await mp.evaluate(() => getComputedStyle(document.getElementById("map")).visibility)) === "hidden");
    await mp.evaluate(() => { const p = document.getElementById("panel"); p.scrollTop = p.scrollHeight; });
    check("mobile: unofficial notice visible", await mp.isVisible(".panel-foot"));
    check("mobile: system dark theme applied", (await mp.evaluate(() => document.documentElement.getAttribute("data-theme"))) === "dark");
    check("toolbar fits on one row (mobile)", await mp.evaluate(() => {
      const a = document.getElementById("days").getBoundingClientRect(), b = document.getElementById("near-btn").getBoundingClientRect();
      return Math.abs(a.top - b.top) < 4 && b.right <= window.innerWidth;
    }));
    check("mobile: theme toggle fits in top bar", await mp.evaluate(() => {
      const r = document.querySelector(".theme-toggle").getBoundingClientRect();
      return r.right <= window.innerWidth && r.width > 0;
    }));
    await mp.screenshot({ path: path.join(out, "7-mobile-list-dark.png") });
    await mp.click('.mobile-switch [data-view="map"]');
    await mp.waitForTimeout(700);
    check("mobile: map view", await mp.isVisible("#map") && await mp.isHidden("#panel"));
    const mz = await mp.evaluate(() => abqMap.getZoom());
    check("mobile: map fits the city when first shown", mz >= 11, "zoom " + mz);
    await mp.screenshot({ path: path.join(out, "8-mobile-map-dark.png") });
    // Tap a marker (uncluster first by zooming in on one)
    await mp.click('.mobile-switch [data-view="list"]');
    await mp.click('.result-item:not(:has-text("not on map"))');
    await mp.waitForSelector(".timeline .insp");
    await mp.screenshot({ path: path.join(out, "9-mobile-detail-dark.png") });
    await mp.click('[data-action="show-on-map"]');
    await mp.waitForTimeout(900);
    check("mobile: show on map switches view + highlights", await mp.isVisible("#map") && (await mp.evaluate(() => { let n = 0; abqMap.eachLayer((l) => { if (l.options && l.options.fill === false && l.options.interactive === false && l.getRadius) n++; }); return n; })) === 1);
    await mp.screenshot({ path: path.join(out, "10-mobile-show-on-map.png") });
    check("no JS errors (mobile)", merr.length === 0, merr.join(" | "));
  } finally {
    await browser.close();
    server.close();
  }
  const failed = results.filter((r) => !r.ok);
  console.log(`\n${results.length - failed.length}/${results.length} passed`);
  process.exit(failed.length ? 1 : 0);
})().catch((e) => { console.error(e); server.close(); process.exit(2); });
