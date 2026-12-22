const path = require("node:path");
const { test, expect } = require("./fixtures");
const {
  completeInitialGateway,
  isDestroyedExecutionContext,
  silenceTimelineHoldSafetyPollState,
  waitForNextEnabled,
  withExperiment
} = require("./psynetHarness");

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

test("experiment cleanup detaches a page that blocks navigation", { tag: "@both" }, async ({
  page,
  context
}) => {
  const dir = path.resolve("demos/features/back_button");
  const participant = await withExperiment(page, context, dir, async (tab) => {
    await completeInitialGateway(tab);
    // The browser only prompts on beforeunload after user interaction.
    await tab.locator("#main-body").getByText("Welcome!").click();
    await tab.evaluate(() => {
      window.addEventListener("beforeunload", (event) => {
        event.preventDefault();
        event.returnValue = true;
      });
    });
    // Cancel the cleanup navigation. Firefox may leave goto pending until its timeout.
    tab.once("dialog", (dialog) => dialog.dismiss());
    return tab;
  });

  expect(
    participant.isClosed() || participant.url() === "about:blank",
    "The participant page is still on the experiment after cleanup"
  ).toBe(true);
});

test("silenceTimelineHoldSafetyPollState reads wake_token atomically with silencing", { tag: "@both" }, async ({
  page
}) => {
  test.setTimeout(30000);
  await page.setContent(`<div id="psynet-timeline-hold-indicator"></div>`);
  expect(await silenceTimelineHoldSafetyPollState(page)).toEqual({
    state: "waiting",
    wakeToken: null
  });

  await page.evaluate(() => {
    window.psynet = {
      timelineHold: {
        safetyTimer: setTimeout(() => {}, 60000),
        hold: { wake_token: "tok-123", safety_poll_ms: 2000 }
      },
      scheduleTimelineHoldCheck() {}
    };
  });
  expect(await silenceTimelineHoldSafetyPollState(page)).toEqual({
    state: "silenced",
    wakeToken: "tok-123"
  });
  const timerState = await page.evaluate(() => ({
    safetyTimer: window.psynet.timelineHold.safetyTimer,
    safetyPollMs: window.psynet.timelineHold.hold.safety_poll_ms
  }));
  expect(timerState).toEqual({ safetyTimer: null, safetyPollMs: 60000 });

  await page.evaluate(() => {
    window.psynet.timelineHold = null;
    document.getElementById("psynet-timeline-hold-indicator").remove();
  });
  expect(await silenceTimelineHoldSafetyPollState(page)).toEqual({
    state: "cleared",
    wakeToken: null
  });
});
