const path = require("path");
const { test, expect } = require("../fixtures");

const {
  advanceUntilFinish,
  assertExpectedTimelinePathActive,
  clickNextAndWait,
  completeInitialGateway,
  startResponseSubmitTracker,
  waitForNextEnabled,
  waitForResponseSubmitIncrement,
  withExperiment
} = require("../psynetHarness");

const PROMPT_TIMEOUT_MS = 90000;
const STEP_TIMEOUT_MS = 120000;

async function expectPromptContains(page, text, timeout = PROMPT_TIMEOUT_MS) {
  await expect(page.locator("#prompt-text")).toContainText(text, { timeout });
}

async function expectMainBodyContains(page, text, timeout = PROMPT_TIMEOUT_MS) {
  await expect(page.locator("#main-body")).toContainText(text, { timeout });
}

async function expectNoHorizontalOverflow(page) {
  await expect
    .poll(() =>
      page.evaluate(
        () =>
          document.documentElement.scrollWidth <=
          document.documentElement.clientWidth,
      ),
    )
    .toBe(true);
}

async function answerSingleRating(page, value) {
  const question = page.locator(".sd-question").first();
  await expect(question).toBeVisible({ timeout: PROMPT_TIMEOUT_MS });

  const ratingItems = question.locator(".sd-rating__item");
  if ((await ratingItems.count()) > 0) {
    const item = ratingItems.nth(value - 1);
    await expect(item).toBeVisible({ timeout: PROMPT_TIMEOUT_MS });
    await item.click();
    return;
  }

  const select = question.locator("select").first();
  if ((await select.count()) > 0) {
    await select.selectOption(String(value));
    return;
  }

  const dropdown = question.locator(".sd-dropdown, input[role='combobox']").first();
  if ((await dropdown.count()) > 0) {
    await dropdown.click();
    const option = page.locator(
      `.sv-popup:visible .sd-item__control-label:has-text("${value}"), ` +
        `.sv-popup:visible .sd-list__item:has-text("${value}"), ` +
        `.sv-popup:visible [role="option"]:has-text("${value}")`,
    ).first();
    await expect(option).toBeVisible({ timeout: PROMPT_TIMEOUT_MS });
    await option.click();
    return;
  }

  throw new Error("Could not find a supported single-rating input.");
}

async function answerMultiRating(page, answers) {
  const questions = page.locator(".sd-question");
  await expect(questions).toHaveCount(2, { timeout: PROMPT_TIMEOUT_MS });
  for (const [index, value] of answers.entries()) {
    const question = questions.nth(index);
    const ratingItems = question.locator(".sd-rating__item");
    if ((await ratingItems.count()) > 0) {
      await ratingItems.nth(value - 1).click();
      continue;
    }

    const select = question.locator("select").first();
    if ((await select.count()) > 0) {
      await select.selectOption(String(value));
      continue;
    }

    const dropdown = question.locator(".sd-dropdown, input[role='combobox']").first();
    if ((await dropdown.count()) > 0) {
      await dropdown.click();
      const option = page.locator(
        `.sv-popup:visible .sd-item__control-label:has-text("${value}"), ` +
          `.sv-popup:visible .sd-list__item:has-text("${value}"), ` +
          `.sv-popup:visible [role="option"]:has-text("${value}")`,
      ).first();
      await expect(option).toBeVisible({ timeout: PROMPT_TIMEOUT_MS });
      await option.click();
      continue;
    }

    throw new Error(`Could not find a supported rating input for question ${index}.`);
  }
}

async function nudgeSlider(page, selector) {
  const slider = page.locator(selector);
  await expect(slider).toBeVisible({ timeout: PROMPT_TIMEOUT_MS });
  const changeResult = await slider.evaluate((element) => {
    const before = Number(element.value);
    const min = Number(element.min);
    const max = Number(element.max);
    const candidates = [min, max].filter(
      (candidate) => Number.isFinite(candidate) && candidate !== before
    );

    for (const candidate of candidates) {
      element.value = String(candidate);
      element.dispatchEvent(new Event("input", { bubbles: true }));
      element.dispatchEvent(new Event("change", { bubbles: true }));
      const after = Number(element.value);
      if (after !== before) {
        return { before, after };
      }
    }

    return null;
  });

  if (!changeResult) {
    throw new Error(`Could not change slider value for ${selector}.`);
  }
}

// Holds the next submission so the clicked button's spinner can be checked,
// then rejects it: the button must keep its box and come back usable.
async function expectRejectedSubmissionRestores(page, button) {
  let releaseResponse;
  const responseGate = new Promise((resolve) => {
    releaseResponse = resolve;
  });
  await page.route(
    "**/response",
    async (route) => {
      await responseGate;
      await route.fulfill({
        json: { submission: "rejected", message: "Held for the spinner check." }
      });
    },
    { times: 1 }
  );
  await expect(button).toBeEnabled({ timeout: STEP_TIMEOUT_MS });
  // The next page may have been rendered in advance, which would be swapped
  // in at once instead of waiting for the held submission.
  await page.evaluate(() => {
    psynet.upcomingPages = [];
  });
  const boxBefore = await button.boundingBox();
  const spinner = button.locator(".psynet-button-spinner");
  try {
    await button.click();
    await expect(spinner).toBeVisible({ timeout: STEP_TIMEOUT_MS });
    await expect(button).toHaveCSS("color", "rgba(0, 0, 0, 0)");
    await expect(button).toHaveAttribute("aria-busy", "true");
    expect(await button.boundingBox()).toEqual(boxBefore);
  } finally {
    releaseResponse();
  }
  await expect(page.locator("#alert-message")).toContainText(
    "Held for the spinner check.",
    { timeout: STEP_TIMEOUT_MS }
  );
  await page.locator("#alert-button").click();
  await expect(spinner).toHaveCount(0);
  await expect(button).toBeEnabled();
  await expect(button).not.toHaveClass(/psynet-button-pending/);
  await expect(button).not.toHaveAttribute("aria-busy");
}

test("modular_page feature demo", { tag: "@both" }, async ({ page, context }) => {
  const absDir = path.resolve("demos/features/modular_page");
  await withExperiment(page, context, absDir, async (experimentPage) => {
    const submitTracker = startResponseSubmitTracker(experimentPage);
    try {
      await completeInitialGateway(experimentPage);
      await assertExpectedTimelinePathActive(experimentPage, 20000);

      await expectMainBodyContains(
        experimentPage,
        "simple text page",
        PROMPT_TIMEOUT_MS
      );
      await expectRejectedSubmissionRestores(
        experimentPage,
        experimentPage.locator("#next-button")
      );
      await clickNextAndWait(experimentPage, STEP_TIMEOUT_MS);

      await expectMainBodyContains(
        experimentPage,
        "simple formatting",
        PROMPT_TIMEOUT_MS
      );
      await clickNextAndWait(experimentPage, STEP_TIMEOUT_MS);

      await expectPromptContains(
        experimentPage,
        "RatingControl",
        PROMPT_TIMEOUT_MS
      );
      await experimentPage.setViewportSize({ width: 375, height: 780 });
      await expectNoHorizontalOverflow(experimentPage);
      await answerSingleRating(experimentPage, 3);
      await clickNextAndWait(experimentPage, STEP_TIMEOUT_MS);

      await expectMainBodyContains(experimentPage, "Page type", PROMPT_TIMEOUT_MS);
      await clickNextAndWait(experimentPage, STEP_TIMEOUT_MS);

      await expectPromptContains(
        experimentPage,
        "MultiRatingControl",
        PROMPT_TIMEOUT_MS
      );
      await expectNoHorizontalOverflow(experimentPage);
      await answerMultiRating(experimentPage, [4, 5]);
      await experimentPage.setViewportSize({ width: 1280, height: 720 });
      await clickNextAndWait(experimentPage, STEP_TIMEOUT_MS);

      await expectMainBodyContains(experimentPage, "Metadata", PROMPT_TIMEOUT_MS);
      await clickNextAndWait(experimentPage, STEP_TIMEOUT_MS);

      await expectPromptContains(
        experimentPage,
        "audio prompt combined with a push button control",
        PROMPT_TIMEOUT_MS
      );
      await expect(experimentPage.locator(".push-button").first()).toBeVisible({
        timeout: PROMPT_TIMEOUT_MS
      });
      const pushButton = experimentPage.locator(".push-button").first();
      await expectRejectedSubmissionRestores(experimentPage, pushButton);
      await pushButton.click();
      await expectMainBodyContains(experimentPage, "Page type", STEP_TIMEOUT_MS);

      await clickNextAndWait(experimentPage, STEP_TIMEOUT_MS);

      await expectPromptContains(
        experimentPage,
        "timed push button control",
        PROMPT_TIMEOUT_MS
      );
      await experimentPage.locator(".push-button").nth(1).click();
      await clickNextAndWait(experimentPage, STEP_TIMEOUT_MS);

      await expectMainBodyContains(experimentPage, "Answer", PROMPT_TIMEOUT_MS);
      await clickNextAndWait(experimentPage, STEP_TIMEOUT_MS);

      await expectPromptContains(
        experimentPage,
        "frame slider",
        PROMPT_TIMEOUT_MS
      );
      const frameVideo = experimentPage.locator("#slider-video");
      await expect(frameVideo).toBeVisible({ timeout: STEP_TIMEOUT_MS });
      await experimentPage.locator("#slider").fill("0.75");
      // currentTime can change before the browser finishes decoding the frame.
      await expect
        .poll(
          () =>
            frameVideo.evaluate((video) => ({
              error: video.error?.code ?? null,
              hasFrame: !video.seeking && video.readyState >= video.HAVE_CURRENT_DATA,
              position: Math.round((video.currentTime / video.duration) * 100)
            })),
          { timeout: STEP_TIMEOUT_MS }
        )
        .toEqual({ error: null, hasFrame: true, position: 75 });
      await clickNextAndWait(experimentPage, STEP_TIMEOUT_MS);

      await expectMainBodyContains(experimentPage, "Metadata", PROMPT_TIMEOUT_MS);
      await clickNextAndWait(experimentPage, STEP_TIMEOUT_MS);

      await expectPromptContains(
        experimentPage,
        "video slider page",
        PROMPT_TIMEOUT_MS
      );
      await expect(experimentPage.locator("#sliderpage_slider")).toBeEnabled({
        timeout: STEP_TIMEOUT_MS
      });
      await nudgeSlider(experimentPage, "#sliderpage_slider");
      await waitForNextEnabled(experimentPage, STEP_TIMEOUT_MS);
      await clickNextAndWait(experimentPage, STEP_TIMEOUT_MS);

      await expectMainBodyContains(experimentPage, "Answer", PROMPT_TIMEOUT_MS);
      await clickNextAndWait(experimentPage, STEP_TIMEOUT_MS);

      await expectPromptContains(experimentPage, "adds 'Hello'", PROMPT_TIMEOUT_MS);
      await clickNextAndWait(experimentPage, STEP_TIMEOUT_MS);

      await expectPromptContains(
        experimentPage,
        "custom control interface",
        PROMPT_TIMEOUT_MS
      );
      const customText = "P4 override survives page N and stops at page N+1.";
      await experimentPage.locator("#text-input").fill(customText);
      const overrideSubmitBaseline = submitTracker.getCount();
      await clickNextAndWait(experimentPage, STEP_TIMEOUT_MS);
      await waitForResponseSubmitIncrement(
        submitTracker,
        overrideSubmitBaseline,
        1,
        STEP_TIMEOUT_MS
      );

      await expectMainBodyContains(experimentPage, "Page type", PROMPT_TIMEOUT_MS);
      await expectMainBodyContains(experimentPage, customText, PROMPT_TIMEOUT_MS);
      await expectMainBodyContains(
        experimentPage,
        "aquamarine",
        PROMPT_TIMEOUT_MS
      );
      await expect
        .poll(
          () =>
            experimentPage.evaluate(() =>
              window.psynet?.stageResponse === null
                ? "null"
                : typeof window.psynet?.stageResponse
            ),
          { timeout: 10000 }
        )
        .toMatch(/^(null|undefined)$/);

      await clickNextAndWait(experimentPage, STEP_TIMEOUT_MS);
      await advanceUntilFinish(experimentPage, { timeoutMs: STEP_TIMEOUT_MS });
    } finally {
      submitTracker.stop();
    }
  });
});
