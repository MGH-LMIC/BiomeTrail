import assert from "node:assert/strict";
import { chromium } from "playwright";

const base = process.argv[2] ?? "http://127.0.0.1:18118/";
const url = new URL(base);
assert.equal(url.protocol, "http:");
assert.equal(url.hostname, "127.0.0.1");
const digest = "081a8af85f930c5a2f81e522bf11d8f6c19ea49e9f486574f31b74f250a756bc";
const browser = await chromium.launch({ chromiumSandbox: true });
const viewport = process.env.WALKTHROUGH_COMPACT ? { width: 390, height: 844 } : { width: 1440, height: 900 };
const context = await browser.newContext({ viewport });
const sharedContext = await browser.newContext({ viewport });
try {
  // All browser traffic in this check stays on the real local public service.
  const askRequests = [];
  for (const session of [context, sharedContext]) {
    await session.route("**/*", route => new URL(route.request().url()).origin === url.origin
      ? route.continue() : route.abort());
    session.on("request", request => {
      if (new URL(request.url()).pathname.includes("/api/ask")) askRequests.push(request.url());
    });
  }
  const page = await context.newPage();
  page.setDefaultTimeout(15_000);
  if (process.env.WALKTHROUGH_EXIT_CHECK) {
    const direct = new URL("#walkthrough=roseburia", base);
    await page.goto(direct.href);
    const tour = page.getByRole("region", { name: "Roseburia, butyrate, and colorectal cancer" });
    const exit = tour.getByRole("button", { name: "Return to free exploration" });
    await tour.getByRole("button", { name: "Next step" }).click();
    let resumeFocus;
    const focusGate = new Promise(resolve => { resumeFocus = resolve; });
    let inFlight;
    await page.route("**/api/graph/ego?*", route => {
      inFlight = focusGate.then(() => route.continue());
      return inFlight;
    });
    try {
      const pendingFocus = page.waitForRequest(request =>
        new URL(request.url()).pathname.endsWith("/api/graph/ego"));
      await tour.getByRole("button", { name: "Open production evidence" }).click();
      await pendingFocus;
      const spinner = page.locator(".app-header .spin");
      await spinner.waitFor();
      await exit.click();
      await tour.waitFor({ state: "hidden" });
      await page.waitForURL(url => !url.hash && !url.searchParams.has("mode"));
      assert.equal(await spinner.count(), 0, "Leaving the walkthrough should clear the pending focus spinner");
    } finally {
      resumeFocus();
      await inFlight;
      await page.unroute("**/api/graph/ego?*");
    }
    assert.deepEqual(askRequests, []);
    console.log("PASS: leaving during pending graph focus clears the loading indicator and restores the full graph URL");
  } else {
    await page.goto(base);
    const guide = page.getByRole("dialog", { name: "Welcome to BiomeTrail" });
    await guide.getByRole("button", { name: /Roseburia, butyrate, and colorectal cancer/ }).click();
    const tour = page.getByRole("region", { name: "Roseburia, butyrate, and colorectal cancer" });
    await tour.getByText("Exploratory cohort association", { exact: true }).waitFor();
    await tour.getByText(/lower relative abundance/).waitFor();
    assert.equal(new URL(page.url()).hash, "#walkthrough=roseburia");
    const exit = tour.getByRole("button", { name: "Return to free exploration" });
    const buttonBox = await exit.boundingBox();
    const tourBox = await tour.boundingBox();
    assert.ok(buttonBox && tourBox && buttonBox.y + buttonBox.height <= tourBox.y + tourBox.height,
      "Return control should be visible within the walkthrough region");
    const shareHref = await tour.getByRole("link", { name: "Shareable link" }).getAttribute("href");
    assert.ok(shareHref);

    if (process.env.WALKTHROUGH_SCREENSHOTS) {
      await page.getByRole("main").locator("canvas").waitFor();
      await page.waitForFunction(() => {
        const panel = document.querySelector('[aria-labelledby="roseburia-walkthrough"]');
        return panel && Number(getComputedStyle(panel).opacity) === 1 && panel.getBoundingClientRect().left < 2;
      });
      await page.screenshot({ path: process.env.WALKTHROUGH_SCREENSHOTS + "/step-1.png", animations: "disabled" });
    }

    const canvas = page.getByRole("main").locator("canvas");
    const focusRequests = [];
    page.on("request", request => {
      if (new URL(request.url()).pathname.endsWith("/api/graph/ego")) focusRequests.push(request.url());
    });
    async function turnStep(button, heading) {
      await canvas.waitFor();
      await page.waitForFunction(() =>
        document.querySelector('[aria-labelledby="roseburia-walkthrough"]')?.getBoundingClientRect().left === 0);
      const before = await canvas.boundingBox();
      const requestCount = focusRequests.length;
      await tour.getByRole("button", { name: button }).click();
      await tour.getByRole("heading", { name: heading }).waitFor();
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.equal(focusRequests.length, requestCount, "Changing steps should keep the current graph payload");
      assert.deepEqual(await canvas.boundingBox(), before, "Changing steps should keep the graph canvas in place");
    }

    await turnStep("Next step", "Two separate experiments");
    await turnStep("Previous step", "Exploratory cohort association");
    await turnStep("Next step", "Two separate experiments");
    await tour.getByText(/did not measure butyrate exposure or HDAC-related activity/).waitFor();
    const drawer = page.getByTestId("evidence-drawer");
    async function openSource(button, pmid, kind, quote) {
      const responsePromise = page.waitForResponse(response =>
        response.url().includes("/api/evidence?") && response.ok());
      await tour.getByRole("button", { name: button }).click();
      const response = await responsePromise;
      assert.equal(response.headers()["x-public-snapshot-sha256"], digest);
      await drawer.getByRole("link", { name: new RegExp("PubMed: " + pmid) }).waitFor();
      assert.equal(await drawer.getByRole("link", { name: /PubMed: / }).count(), 1);
      await drawer.getByText(kind, { exact: true }).waitFor();
      if (quote) assert.match(await drawer.getByTestId("verbatim-sentence").innerText(), quote);
      else assert.equal(await drawer.getByTestId("verbatim-sentence").count(), 0);
      await drawer.getByRole("button", { name: "Close evidence" }).click();
    }
    await openSource("Open production evidence", "15466518", "Permitted abstract excerpt", /ability to utilize lactate was not detected/);
    await openSource("Open macrophage evidence", "24390544", "Indexed article title", null);
    await turnStep("Next step", "Separate mouse-model result");
    await tour.getByText(/anti-PD-1/).waitFor();
    await openSource("Open TLR5 binding evidence", "37491158", "Permitted article excerpt", /TLR5/);
    await openSource("Open T-cell activation evidence", "37491158", "Permitted article excerpt", /CD8/);

    await exit.click();
    await tour.waitFor({ state: "hidden" });
    assert.equal(new URL(page.url()).hash, "");
    await page.getByRole("main").locator("canvas").waitFor();
    assert.ok(!new URL(page.url()).searchParams.has("mode"), "Return should restore the full graph");

    // A copied link can also be opened within a tab already showing the overview.
    await page.evaluate(hash => { location.hash = hash; }, new URL(shareHref, base).hash);
    await tour.getByText("Exploratory cohort association", { exact: true }).waitFor();

    await page.close();
    const shared = await sharedContext.newPage();
    shared.setDefaultTimeout(15_000);
    assert.ok((await shared.goto(new URL(shareHref, base).href))?.ok());
    const sharedTour = shared.getByRole("region", { name: "Roseburia, butyrate, and colorectal cancer" });
    await sharedTour.getByText("Exploratory cohort association", { exact: true }).waitFor();
    assert.equal(await shared.getByRole("dialog", { name: "Welcome to BiomeTrail" }).count(), 0,
      "A first-time visitor following a share link should land directly in the walkthrough");
    await sharedTour.getByRole("button", { name: "Next step" }).click();
    await shared.route("**/api/evidence?*", route =>
      route.fulfill({ status: 404, contentType: "application/json", body: '{"error":"not_found"}' }));
    await sharedTour.getByRole("button", { name: "Open production evidence" }).click();
    const unavailable = shared.getByTestId("evidence-drawer");
    await unavailable.getByText(/could not be opened in this release/).waitFor();
    await unavailable.getByRole("link", { name: "Read PMID 15466518" }).waitFor();
    assert.equal(await unavailable.getByTestId("verbatim-sentence").count(), 0);
    assert.deepEqual(askRequests, []);
    console.log("PASS: stable step navigation, 4 exact source drawers, evidence gap, free exploration, direct link and missing-evidence fallback");
  }
} finally {
  await sharedContext.close();
  await context.close();
  await browser.close();
}
