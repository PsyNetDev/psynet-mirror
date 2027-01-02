const path = require("path");
const { test, expect } = require("./fixtures");

const {
  assertExpectedTimelinePathActive,
  clickNextAndWait,
  completeInitialGateway,
  waitForAnswersSent,
  waitForTimelinePageReady,
  withExperiment
} = require("./psynetHarness");

const TIMEOUT_MS = 60000;

const scrollPosition = (page) => page.evaluate(() => Math.round(window.scrollY));

async function waitForTitle(page, title) {
  await expect(page.locator("#title")).toHaveText(title, { timeout: TIMEOUT_MS });
  await waitForTimelinePageReady(page, TIMEOUT_MS);
}

const SCROLLED = 500;

// Read at once: a smooth scroll would still be at the start, and could carry on
// after the page changes.
async function scrollDown(page) {
  const position = await page.evaluate((top) => {
    window.scrollTo(0, top);
    return Math.round(window.scrollY);
  }, SCROLLED);
  expect(position).toBe(SCROLLED);
}

// Playwright's click() scrolls the button into view first, and a page's height
// can still settle after it is ready, so press buttons from mid-page instead.
async function press(page, selector) {
  const button = page.locator(selector);
  await expect(button).toBeEnabled({ timeout: TIMEOUT_MS });
  await button.evaluate((element) => element.click());
}

test("new pages open at the top and other updates don't scroll", { tag: "@both" }, async ({
  page,
  context
}) => {
  const experimentDir = path.resolve("tests/playwright/experiments/scroll_position");

  await withExperiment(page, context, experimentDir, async (experimentPage) => {
    await completeInitialGateway(experimentPage);
    await waitForTitle(experimentPage, "First page");
    await assertExpectedTimelinePathActive(experimentPage);
    // Otherwise every new page is a reload, which opens at the top.
    const inPlace = await experimentPage.evaluate(
      () => window.psynetTemplateData.flags.inplaceTimelineTransitions
    );

    await test.step("a new page opens at the top, even after following an anchor", async () => {
      await experimentPage.locator("#jump").click();
      await expect.poll(() => scrollPosition(experimentPage)).toBeGreaterThan(300);
      await clickNextAndWait(experimentPage, TIMEOUT_MS);
      await waitForTitle(experimentPage, "Second page");
      expect(await scrollPosition(experimentPage)).toBe(0);
    });

    await test.step("a wait leaves the page where it is, and the next page opens at the top", async () => {
      await scrollDown(experimentPage);
      await press(experimentPage, "#next-button");
      const held = await experimentPage.waitForFunction(
        () =>
          document.body.classList.contains("timeline-held") && {
            title: document.getElementById("title").textContent,
            position: Math.round(window.scrollY)
          },
        null,
        { timeout: TIMEOUT_MS }
      );
      expect(await held.jsonValue()).toEqual({ title: "Second page", position: SCROLLED });
      await waitForTitle(experimentPage, "Page after the wait");
      expect(await scrollPosition(experimentPage)).toBe(0);
    });

    await test.step("a rejected answer leaves the page where it is", async () => {
      await scrollDown(experimentPage);
      await clickNextAndWait(experimentPage, TIMEOUT_MS);
      await waitForTitle(experimentPage, "Choice page");
      await experimentPage.locator("#wrong").check();
      await scrollDown(experimentPage);
      await press(experimentPage, "#next-button");
      await expect(experimentPage.locator("#alert-message")).toHaveText(
        "Please choose the other option.",
        { timeout: TIMEOUT_MS }
      );
      await experimentPage.locator("#alert-button").click();
      expect(await scrollPosition(experimentPage)).toBe(SCROLLED);
    });

    await test.step("a page can still scroll itself as it opens", async () => {
      await experimentPage.locator("#right").check();
      await clickNextAndWait(experimentPage, TIMEOUT_MS);
      await waitForTitle(experimentPage, "Page that scrolls itself");
      await expect(experimentPage.locator("#target")).toBeInViewport();
      await expect(experimentPage.locator("#title")).not.toBeInViewport();
    });

    await test.step("a page that shows the next trial itself stays where it is", async () => {
      await clickNextAndWait(experimentPage, TIMEOUT_MS);
      await waitForTitle(experimentPage, "Trial one");
      expect(await scrollPosition(experimentPage)).toBe(0);
      await scrollDown(experimentPage);
      await press(experimentPage, "#answer");
      await waitForTitle(experimentPage, "Trial two");
      // The trial is shown before the server's reply updates the rest of the page.
      await waitForAnswersSent(experimentPage, TIMEOUT_MS);
      if (inPlace) {
        expect(await scrollPosition(experimentPage)).toBe(SCROLLED);
      }
    });

    await test.step("the page after the trials opens at the top", async () => {
      await press(experimentPage, "#answer");
      await waitForTitle(experimentPage, "Page before the waiting pages");
      expect(await scrollPosition(experimentPage)).toBe(0);
    });

    await test.step("a waiting page opens at the top, and the next one stays where it is", async () => {
      await scrollDown(experimentPage);
      await press(experimentPage, "#next-button");
      await waitForTitle(experimentPage, "Waiting page");
      expect(await scrollPosition(experimentPage)).toBe(0);
      await scrollDown(experimentPage);
      await waitForTitle(experimentPage, "Next waiting page");
      if (inPlace) {
        expect(await scrollPosition(experimentPage)).toBe(SCROLLED);
      }
      await waitForTitle(experimentPage, "Last page");
      expect(await scrollPosition(experimentPage)).toBe(0);
    });
  });
});
