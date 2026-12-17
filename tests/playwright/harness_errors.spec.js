const { test, expect } = require("./fixtures");
const { isDestroyedExecutionContext, waitForNextEnabled } = require("./psynetHarness");

test("Next becomes available when the sound prompt closes before the click", { tag: "@both" }, async ({ page }) => {
  test.setTimeout(30000);
  await page.setContent(`
    <button id="resume-button">Turn on sound</button>
    <button id="next-button" disabled>Next</button>
  `);
  // Close the prompt during the click's actionability checks, after isVisible().
  await page.addLocatorHandler(page.locator("#resume-button"), async () => {
    await page.evaluate(() => {
      document.querySelector("#resume-button").hidden = true;
      document.querySelector("#next-button").disabled = false;
    });
  });
  await waitForNextEnabled(page, 15000);
  await expect(page.locator("#next-button")).toBeEnabled();
});

test("destroyed execution context matches Playwright navigation errors", { tag: "@both" }, () => {
  // Legacy hold resume reloads mid-wait. Playwright may say the context was
  // destroyed, or it may fail toHaveCount with Received: undefined.
  expect(
    isDestroyedExecutionContext(
      new Error("Execution context was destroyed, most likely because of a navigation")
    )
  ).toBe(true);
  expect(
    isDestroyedExecutionContext(
      new Error(
        "expect(locator('#psynet-timeline-hold-indicator')).toHaveCount(0) failed\nReceived: undefined"
      )
    )
  ).toBe(true);
  expect(
    isDestroyedExecutionContext(new Error("page.evaluate: Target closed"))
  ).toBe(true);
  expect(
    isDestroyedExecutionContext(
      new Error("expect(locator('#psynet-timeline-hold-indicator')).toHaveCount(0)\nReceived: 1")
    )
  ).toBe(false);
});
