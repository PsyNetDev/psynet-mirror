const path = require("path");
const { test, expect } = require("./fixtures");

const {
  assertNoBackendError,
  beginExperiment,
  completeInitialGateway,
  startExperiment,
  startResponseSubmitTracker,
  stopExperiment,
  withFreshParticipantIds
} = require("./psynetHarness");

const STEP_TIMEOUT_MS = 120000;

function deferred() {
  let resolve;
  const promise = new Promise((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function withinStep(promise, what) {
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(
      () => reject(new Error(`Timed out after ${STEP_TIMEOUT_MS} ms waiting for ${what}.`)),
      STEP_TIMEOUT_MS
    );
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

async function delayChatSocketOpen(context) {
  // The chat client replaces a socket still connecting after 2 s, so every
  // socket opened during a phase waits for that phase's release.
  const phase = () => ({ created: deferred(), opened: deferred(), release: deferred() });
  const initial = phase();
  const reconnect = phase();
  let currentPhase = initial;
  let joinedSocket;

  await context.routeWebSocket(
    (url) => url.pathname === "/experiment-socket",
    async (socket) => {
      const socketPhase = currentPhase;
      socketPhase.created.resolve();
      await socketPhase.release.promise;
      const server = socket.connectToServer();
      socket.onMessage((message) => {
        if (String(message).includes('"type":"join_room"')) {
          joinedSocket = socket;
          socketPhase.opened.resolve();
        }
        server.send(message);
      });
    }
  );

  const handle = ({ created, opened, release }) => ({
    created: () => withinStep(created.promise, "the chat socket to be created"),
    opened: () => withinStep(opened.promise, "the chat socket to join the room"),
    release: release.resolve
  });
  return {
    initial: handle(initial),
    reconnect: handle(reconnect),
    disconnect: () => {
      currentPhase = reconnect;
      void joinedSocket.close({
        code: 1012,
        reason: "Exercise chat reconnect"
      });
    },
    releaseAll: () => {
      initial.release.resolve();
      reconnect.release.resolve();
    }
  };
}

test("default barriers hold the current page until websocket release", { tag: "@inplace-only" }, async ({
  browser
}) => {
  const experiment = startExperiment(
    path.resolve("demos/experiments/rock_paper_scissors")
  );
  const firstContext = await browser.newContext();
  const secondContext = await browser.newContext();
  const delayedChatSocket = await delayChatSocketOpen(firstContext);
  let firstParticipant;
  let secondParticipant;

  try {
    const recruitmentUrl = await experiment.urlPromise;
    firstParticipant = await beginExperiment(
      await firstContext.newPage(),
      firstContext,
      withFreshParticipantIds(recruitmentUrl, "barrier_hold_first")
    );
    secondParticipant = await beginExperiment(
      await secondContext.newPage(),
      secondContext,
      withFreshParticipantIds(recruitmentUrl, "barrier_hold_second")
    );

    // Both participants enter together, so this spec does not cover a
    // last-arriver first paint. See stacked_group_holds.spec.js.
    await Promise.all([
      completeInitialGateway(firstParticipant),
      completeInitialGateway(secondParticipant)
    ]);
    await Promise.all([
      expect(firstParticipant.locator("#main-body")).toContainText(
        "Choose your action",
        { timeout: STEP_TIMEOUT_MS }
      ),
      expect(secondParticipant.locator("#main-body")).toContainText(
        "Choose your action",
        { timeout: STEP_TIMEOUT_MS }
      )
    ]);
    await secondParticipant.waitForFunction(
      () => Boolean(window.psynet?.arrivalUpdates?.connection?.isOpen?.()),
      { timeout: STEP_TIMEOUT_MS }
    );

    const pageErrors = [];
    firstParticipant.on("pageerror", (error) => pageErrors.push(error.message));
    secondParticipant.on("pageerror", (error) => pageErrors.push(error.message));
    const firstResponses = startResponseSubmitTracker(firstParticipant);
    await firstParticipant.getByRole("button", { name: "rock" }).click();
    await expect(
      firstParticipant.locator("#psynet-timeline-hold-indicator")
    ).toBeVisible({ timeout: STEP_TIMEOUT_MS });
    await expect(
      firstParticipant.locator(".psynet-timeline-hold-title")
    ).toHaveText("Waiting for your partner");
    await expect(
      firstParticipant.locator(".psynet-timeline-hold-progress")
    ).toHaveCount(0);
    // The partner is still on choose_action, whose GroupPrompt shows a live
    // tick instead of an arrival notice. Grouped pages must subscribe to
    // arrival_updates even when sync_group_links was not already loaded.
    await expect(
      secondParticipant.locator(".psynet-group-member--answered")
    ).toHaveCount(1, { timeout: STEP_TIMEOUT_MS });
    await expect(secondParticipant.locator("#psynet-arrival-notice")).toHaveCount(0);
    await expect(secondParticipant.locator("#main-body")).toContainText(
      "Choose your action"
    );
    await expect(firstParticipant.locator("#main-body")).toContainText(
      "Choose your action"
    );
    if (process.env.ARTIFACT_DIR) {
      await firstParticipant.screenshot({
        path: `${process.env.ARTIFACT_DIR}/rps_hold_progress.png`,
        fullPage: true
      });
      await secondParticipant.screenshot({
        path: `${process.env.ARTIFACT_DIR}/rps_partner_tick.png`,
        fullPage: true
      });
    }
    await expect(firstParticipant.locator("body")).toHaveClass(/timeline-held/);

    // The initial WebSocket connection reconciles once. Afterwards a short
    // wait should not produce the old twice-per-second response polling.
    await firstParticipant.waitForTimeout(1000);
    const settledResponseCount = firstResponses.getCount();
    // The minimum safety-poll interval is 2000 ms, so this bounded window can
    // contain at most one fallback check regardless of jitter.
    await firstParticipant.waitForTimeout(1500);
    expect(firstResponses.getCount()).toBeLessThanOrEqual(
      settledResponseCount + 1
    );

    await secondParticipant.getByRole("button", { name: "paper" }).click();
    await Promise.all([
      expect(firstParticipant.locator("#main-body")).toContainText(
        "Round results",
        { timeout: STEP_TIMEOUT_MS }
      ),
      expect(secondParticipant.locator("#main-body")).toContainText(
        "Round results",
        { timeout: STEP_TIMEOUT_MS }
      )
    ]);
    await expect(firstParticipant.locator("#main-body")).toContainText(
      "You lost."
    );
    await expect(secondParticipant.locator("#main-body")).toContainText(
      "You won!"
    );
    await expect(
      firstParticipant.locator("#psynet-timeline-hold-indicator")
    ).toHaveCount(0);

    // The first participant's chat transport is still CONNECTING here. Hold
    // channels are not routed, so both participants must already have reached
    // the round results before the chat transport is released.
    await delayedChatSocket.initial.created();
    const chatMessage = "Barrier hold chatroom regression";
    const chatInput = firstParticipant.locator("#chatroom-chat-input");
    const sendButton = firstParticipant.locator("#chatroom-send-btn");
    await chatInput.fill(chatMessage);
    await expect(sendButton).toBeDisabled();

    // Exercise the close-after-enable race directly. A rejected send must
    // restore the disabled state and retain the participant's draft.
    await sendButton.evaluate((button) => {
      button.disabled = false;
      button.click();
    });
    await expect(sendButton).toBeDisabled();
    await expect(chatInput).toHaveValue(chatMessage);

    delayedChatSocket.initial.release();
    await delayedChatSocket.initial.opened();
    // Send stays disabled until the first history snapshot has been applied.
    await expect(sendButton).toBeEnabled({ timeout: STEP_TIMEOUT_MS });
    await Promise.all([
      expect(
        firstParticipant.locator("#chatroom-participants li")
      ).toHaveCount(2, { timeout: STEP_TIMEOUT_MS }),
      expect(
        secondParticipant.locator("#chatroom-participants li")
      ).toHaveCount(2, { timeout: STEP_TIMEOUT_MS }),
      expect(
        secondParticipant.locator("#chatroom-send-btn")
      ).toBeEnabled({ timeout: STEP_TIMEOUT_MS })
    ]);
    // Each list names its own participant by pseudonym, and never by ID.
    await expect(
      firstParticipant.locator("#chatroom-participants")
    ).toContainText(/\w+ \w+ \(you\)/);
    await expect(
      firstParticipant.locator("#chatroom-participants")
    ).not.toContainText("Participant ");
    // The icon's emoji and the name, as the partner's feed labels this sender.
    const firstSenderLabel = (
      await firstParticipant
        .locator("#chatroom-participants li")
        .filter({ hasText: "(you)" })
        .textContent()
    ).replace(" (you)", "");
    await sendButton.click();
    await Promise.all([
      expect(firstParticipant.locator("#chatroom-messages")).toContainText(
        `${firstSenderLabel} (you): ${chatMessage}`,
        { timeout: STEP_TIMEOUT_MS }
      ),
      expect(secondParticipant.locator("#chatroom-messages")).toContainText(
        `${firstSenderLabel}: ${chatMessage}`,
        { timeout: STEP_TIMEOUT_MS }
      )
    ]);
    await expect(
      secondParticipant.locator("#chatroom-messages")
    ).not.toContainText("Participant ");

    delayedChatSocket.disconnect();
    await delayedChatSocket.reconnect.created();
    await expect(sendButton).toBeDisabled();

    const reconnectMessage = "Chat still works after reconnect";
    await chatInput.fill(reconnectMessage);
    delayedChatSocket.reconnect.release();
    await delayedChatSocket.reconnect.opened();
    await expect(sendButton).toBeEnabled();
    await sendButton.click();
    await Promise.all([
      expect(firstParticipant.locator("#chatroom-messages")).toContainText(
        reconnectMessage,
        { timeout: STEP_TIMEOUT_MS }
      ),
      expect(secondParticipant.locator("#chatroom-messages")).toContainText(
        reconnectMessage,
        { timeout: STEP_TIMEOUT_MS }
      )
    ]);

    firstResponses.stop();
    await assertNoBackendError(firstParticipant);
    await assertNoBackendError(secondParticipant);
    expect(pageErrors).toEqual([]);
  } finally {
    delayedChatSocket.releaseAll();
    await firstContext.close();
    await secondContext.close();
    await stopExperiment(experiment.proc);
  }
});

test("a partner still choosing sees a two-line arrival notice", { tag: "@inplace-only" }, async ({
  browser
}) => {
  // Its choice page has no GroupPrompt, so the partner gets the progress-bar
  // notice when the first player reaches the barrier after it.
  const experiment = startExperiment(
    path.resolve("tests/playwright/experiments/stacked_group_holds"),
    { env: { PSYNET_STACKED_GROUP_SIZE: "2" } }
  );
  const firstContext = await browser.newContext();
  const secondContext = await browser.newContext();

  try {
    const recruitmentUrl = await experiment.urlPromise;
    const firstParticipant = await beginExperiment(
      await firstContext.newPage(),
      firstContext,
      withFreshParticipantIds(recruitmentUrl, "arrival_notice_first")
    );
    const secondParticipant = await beginExperiment(
      await secondContext.newPage(),
      secondContext,
      withFreshParticipantIds(recruitmentUrl, "arrival_notice_second")
    );
    await Promise.all([
      completeInitialGateway(firstParticipant),
      completeInitialGateway(secondParticipant)
    ]);
    await Promise.all(
      [firstParticipant, secondParticipant].map((page) =>
        expect(page.locator("#main-body")).toContainText("Choose your action", {
          timeout: STEP_TIMEOUT_MS
        })
      )
    );
    await secondParticipant.waitForFunction(
      () => Boolean(window.psynet?.arrivalUpdates?.connection?.isOpen?.()),
      { timeout: STEP_TIMEOUT_MS }
    );

    await firstParticipant.getByRole("button", { name: "go" }).click();
    // Grouped pages must subscribe to arrival_updates even when
    // sync_group_links was not already loaded.
    const arrivalNotice = secondParticipant.locator("#psynet-arrival-notice");
    await expect(arrivalNotice).toHaveText("Your partner is ready.", {
      timeout: STEP_TIMEOUT_MS
    });
    await expect(arrivalNotice).toHaveAttribute("title", "Your partner is ready.");
    await expect(arrivalNotice).toBeVisible();
    await expect(
      secondParticipant.locator("#timeline-header #psynet-arrival-notice")
    ).toHaveCount(1);
    await secondParticipant.setViewportSize({ width: 375, height: 667 });
    if (process.env.ARTIFACT_DIR) {
      await secondParticipant.screenshot({
        path: `${process.env.ARTIFACT_DIR}/arrival_notice_phone_default.png`,
      });
    }
    const longNoticeText =
      "Your partner is ready to continue. Please wait a little longer while we get everything ready for the next trial. Thank you for your patience.";
    await secondParticipant.evaluate((message) => {
      window.psynet.showArrivalNotice(message);
    }, longNoticeText);
    const longNotice = await arrivalNotice.evaluate((el) => ({
      height: el.getBoundingClientRect().height,
      overflowed: el.scrollHeight > el.clientHeight,
    }));
    // Two lines at most, then an ellipsis. 48 px fits two lines of the
    // narrow-screen notice (under 720 px), not of the desktop one.
    expect(longNotice.height).toBeLessThan(48);
    expect(longNotice.overflowed).toBeTruthy();
    await expect(arrivalNotice).toHaveAttribute("title", longNoticeText);
    if (process.env.ARTIFACT_DIR) {
      await secondParticipant.screenshot({
        path: `${process.env.ARTIFACT_DIR}/arrival_notice_phone.png`,
      });
    }
    await assertNoBackendError(firstParticipant);
    await assertNoBackendError(secondParticipant);
  } finally {
    await firstContext.close();
    await secondContext.close();
    await stopExperiment(experiment.proc);
  }
});
