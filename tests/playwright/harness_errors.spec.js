const { execFileSync, spawn } = require("node:child_process");
const { once } = require("node:events");
const path = require("node:path");
const { test, expect } = require("./fixtures");
const {
  completeInitialGateway,
  isDestroyedExecutionContext,
  isPortInUse,
  silenceTimelineHoldSafetyPollState,
  stopProcess,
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

test("silenceTimelineHoldSafetyPollState returns a wake token for a silenced hold", { tag: "@both" }, async ({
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

// In CI, a reparented zombie may remain visible in ps until PID 1 reaps it.
function isProcessRunning(pid) {
  try {
    const stat = execFileSync("ps", ["-o", "stat=", "-p", String(pid)], {
      encoding: "utf8",
      timeout: 3000
    }).trim();
    return stat.length > 0 && !stat.startsWith("Z");
  } catch (error) {
    if (error.status === 1 && !error.stdout.trim() && !error.stderr.trim()) {
      return false;
    }
    throw error;
  }
}

for (const [description, detached, parentExit] of [
  ["a detached grandchild when the parent ignores SIGINT", true, "never"],
  ["a detached grandchild when the parent exits on SIGINT", true, "sigint"],
  ["a grandchild in the parent group when the parent has already exited", false, "before-stop"]
]) {
  test(`stopProcess frees the port of ${description}`, { tag: "@both" }, async () => {
    test.setTimeout(30000);
    const grandchildScript = `
      const server = require("node:net").createServer();
      server.listen(0, "127.0.0.1", () => process.send(server.address().port));
    `;
    const parentScript = `
      const { spawn } = require("node:child_process");
      const [grandchildScript, detached, parentExit] = process.argv.slice(1);
      process.on("SIGINT", () => {
        if (parentExit === "sigint") process.exit(0);
      });
      process.once("message", () => process.exit(0));
      const child = spawn(process.execPath, ["-e", grandchildScript], {
        detached: detached === "true",
        stdio: ["ignore", "ignore", "inherit", "ipc"]
      });
      process.send({ pid: child.pid });
      child.once("message", (port) => process.send({ port }));
    `;
    const proc = spawn(
      process.execPath,
      ["-e", parentScript, grandchildScript, String(detached), parentExit],
      { detached: true, stdio: ["ignore", "ignore", "inherit", "ipc"] }
    );

    let grandchildPid;
    try {
      const port = await new Promise((resolve, reject) => {
        const timer = setTimeout(
          () => reject(new Error("Timed out waiting for grandchild to listen")),
          10000
        );
        proc.on("message", (message) => {
          if (message.pid) grandchildPid = message.pid;
          if (message.port) {
            clearTimeout(timer);
            resolve(message.port);
          }
        });
        proc.once("error", (error) => {
          clearTimeout(timer);
          reject(error);
        });
        proc.once("exit", (code, signal) => {
          clearTimeout(timer);
          reject(new Error(`Parent exited early: ${signal || code}`));
        });
      });
      if (parentExit === "before-stop") {
        const exited = once(proc, "exit");
        proc.send("exit");
        await exited;
      }
      expect(await isPortInUse(port)).toBe(true);

      // Check forced cleanup, reparented detached children, and the original
      // launcher-group fallback when there was no live parent to snapshot.
      const graceMs = parentExit === "sigint" ? 10000 : 300;
      await stopProcess(proc, { graceMs, port, portWaitMs: 1500 });
      if (parentExit === "never") {
        expect(proc.signalCode).toBe("SIGKILL");
      } else {
        expect(proc.exitCode).toBe(0);
      }
      expect(await isPortInUse(port)).toBe(false);
      await expect.poll(() => isProcessRunning(grandchildPid)).toBe(false);
      grandchildPid = undefined;
    } finally {
      const remaining = [
        detached ? -grandchildPid : grandchildPid,
        proc.exitCode === null && proc.signalCode === null ? -proc.pid : undefined
      ];
      for (const target of remaining) {
        if (!target) continue;
        try {
          process.kill(target, "SIGKILL");
        } catch (error) {
          if (error.code !== "ESRCH" && error.code !== "EPERM") throw error;
        }
      }
    }
  });
}
