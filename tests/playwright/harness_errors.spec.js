const { execFileSync, spawn } = require("node:child_process");
const path = require("node:path");
const { test, expect } = require("./fixtures");
const {
  completeInitialGateway,
  isDestroyedExecutionContext,
  isPortInUse,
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

test("stopProcess terminates detached grandchildren that outlive SIGINT", { tag: "@both" }, async () => {
  test.setTimeout(30000);
  const grandchildScript = `
    const net = require("node:net");
    process.on("SIGINT", () => {});
    const server = net.createServer();
    server.listen(0, "127.0.0.1", () => {
      process.stdout.write(JSON.stringify({ pid: process.pid, port: server.address().port }) + "\\n");
    });
  `;
  const parentScript = `
    const { spawn } = require("node:child_process");
    process.on("SIGINT", () => {});
    const child = spawn(process.execPath, ["-e", process.argv[1]], {
      detached: true,
      stdio: ["ignore", "pipe", "ignore"]
    });
    child.stdout.on("data", (chunk) => process.stdout.write(chunk));
    setInterval(() => {}, 1000);
  `;
  const proc = spawn(process.execPath, ["-e", parentScript, grandchildScript], {
    detached: true,
    stdio: ["ignore", "pipe", "ignore"]
  });

  let grandchildPid = null;
  try {
    const info = await new Promise((resolve, reject) => {
      let buffer = "";
      const timer = setTimeout(
        () => reject(new Error("Timed out waiting for detached grandchild to listen")),
        10000
      );
      proc.stdout.on("data", (chunk) => {
        buffer += chunk.toString();
        const newline = buffer.indexOf("\n");
        if (newline >= 0) {
          clearTimeout(timer);
          resolve(JSON.parse(buffer.slice(0, newline)));
        }
      });
      proc.once("exit", (code) => {
        clearTimeout(timer);
        reject(new Error(`Parent exited early with code ${code}`));
      });
    });
    grandchildPid = info.pid;
    expect(await isPortInUse(info.port)).toBe(true);

    await stopProcess(proc, { graceMs: 300, port: info.port, portWaitMs: 3000 });

    expect(await isPortInUse(info.port)).toBe(false);
    // In CI containers PID 1 is bash, which does not reap reparented zombies
    // until npx exits; treat both missing (ESRCH) and zombie (Z) as dead.
    const isProcessRunning = (pid) => {
      try {
        process.kill(pid, 0);
      } catch (error) {
        return error.code !== "ESRCH";
      }
      try {
        const stat = execFileSync("ps", ["-o", "stat=", "-p", String(pid)], {
          encoding: "utf8",
          timeout: 3000
        }).trim();
        return stat.length > 0 && !stat.startsWith("Z");
      } catch {
        return false;
      }
    };
    expect(isProcessRunning(grandchildPid)).toBe(false);
  } finally {
    if (grandchildPid) {
      try {
        process.kill(-grandchildPid, "SIGKILL");
      } catch {
        // Already stopped.
      }
    }
    try {
      process.kill(-proc.pid, "SIGKILL");
    } catch {
      // Already stopped.
    }
  }
});
