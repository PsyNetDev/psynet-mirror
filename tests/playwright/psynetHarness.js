const { execFileSync, spawn } = require("child_process");
const fs = require("fs");
const net = require("net");
const path = require("path");
const readline = require("readline");
const { errors, expect } = require("@playwright/test");

const URL_IN_TEXT_RE = /https?:\/\/[^\s"'<>]+/g;

const PSYNET_ERROR_SELECTORS = ["#error-text"];
let latestBackendLogPath = null;
// Servers started by startExperiment and not yet stopped. A test that times
// out never reaches its own stopExperiment, so a fixture stops these.
const runningExperiments = new Set();
const stopPromises = new WeakMap();
const DEBUG_PORT = Number(
  process.env.PSYNET_DEBUG_PORT || process.env.base_port || 5000
);

function parseBoolEnv(name, defaultValue = false) {
  if (process.env[name] === undefined) {
    return defaultValue;
  }
  const value = String(process.env[name]).trim().toLowerCase();
  return value === "1" || value === "true" || value === "yes";
}

function normalizeLogUrl(urlLike) {
  if (!urlLike) {
    return null;
  }
  // Strip trailing punctuation frequently attached in log lines.
  return urlLike.replace(/[),.;]+$/, "");
}

function extractRecruitmentUrlFromLine(line) {
  if (!line) {
    return null;
  }
  const urls = line.match(URL_IN_TEXT_RE) || [];
  for (const rawUrl of urls) {
    const candidate = normalizeLogUrl(rawUrl);
    try {
      const parsed = new URL(candidate);
      if (!/^https?:$/.test(parsed.protocol)) {
        continue;
      }
      if (!["localhost", "127.0.0.1"].includes(parsed.hostname)) {
        continue;
      }
      if (parsed.pathname !== "/ad") {
        continue;
      }
      // The console shows a single link that creates a participant on each
      // visit; later recruitments and --legacy debug log one link per participant.
      const requiredParams = parsed.searchParams.has("generate_tokens")
        ? ["recruiter"]
        : ["recruiter", "assignmentId", "hitId", "workerId"];
      if (!requiredParams.every((param) => parsed.searchParams.has(param))) {
        continue;
      }
      return parsed.toString();
    } catch (error) {
      // Ignore malformed tokens from log output.
    }
  }
  return null;
}

function getPsynetDebugArgs(options = {}) {
  const args = ["debug", "local", "--no-browsers"];

  // Gunicorn, as a deployed experiment uses, for a spec whose game ticks: the
  // default development server can deliver its views late, in bursts. Also a
  // compatibility switch for local troubleshooting.
  if (options.legacy || parseBoolEnv("PSYNET_USE_LEGACY_DEBUG")) {
    args.push("--legacy");
  }

  // Optional extra flags for local debugging; split on whitespace.
  const extraFlags = String(process.env.PSYNET_DEBUG_EXTRA_FLAGS || "")
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  args.push(...extraFlags);

  return args;
}

function isPortInUse(port) {
  return new Promise((resolve) => {
    const socket = new net.Socket();
    socket.setTimeout(400);
    socket.once("connect", () => {
      socket.destroy();
      resolve(true);
    });
    const onUnavailable = () => resolve(false);
    socket.once("error", onUnavailable);
    socket.once("timeout", onUnavailable);
    socket.connect(port, "127.0.0.1");
  });
}

async function waitForPortToBeFree(port, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (!(await isPortInUse(port))) {
      return true;
    }
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  return !(await isPortInUse(port));
}

function signalProcess(target, signal) {
  try {
    process.kill(target, signal);
  } catch (error) {
    // macOS can report EPERM for a group containing only zombies.
    if (error.code !== "ESRCH" && error.code !== "EPERM") {
      throw error;
    }
  }
}

function readProcessTable() {
  let output;
  try {
    output = execFileSync("ps", ["-eo", "pid=,ppid=,pgid=,lstart="], {
      encoding: "utf8",
      timeout: 3000
    });
  } catch (error) {
    console.warn("Could not read the process table for Playwright server teardown:", error);
    return null;
  }

  const processes = new Map();
  for (const line of output.split(/\r?\n/)) {
    const [pidText, ppidText, pgidText, ...started] = line.trim().split(/\s+/);
    const [pid, ppid, pgid] = [pidText, ppidText, pgidText].map(Number);
    if (
      Number.isInteger(pid) &&
      Number.isInteger(ppid) &&
      Number.isInteger(pgid) &&
      started.length
    ) {
      processes.set(pid, { pid, ppid, pgid, started: started.join(" ") });
    }
  }
  return processes;
}

function rememberProcessTree(rootPid, processes, targets) {
  const root = processes?.get(rootPid);
  // The debug server is spawned as a process-group leader. Do not follow a
  // reused root PID into another process tree.
  if (
    !root ||
    root.pgid !== rootPid ||
    (targets.has(rootPid) && targets.get(rootPid) !== root.started)
  ) {
    return;
  }

  const childrenByPpid = new Map();
  for (const entry of processes.values()) {
    if (!childrenByPpid.has(entry.ppid)) {
      childrenByPpid.set(entry.ppid, []);
    }
    childrenByPpid.get(entry.ppid).push(entry);
  }

  const pending = [root];
  const visited = new Set();
  while (pending.length) {
    const { pid, started } = pending.pop();
    if (visited.has(pid)) {
      continue;
    }
    visited.add(pid);
    targets.set(pid, started);
    pending.push(...(childrenByPpid.get(pid) || []));
  }
}

function killRememberedProcesses(rootPgid, processes, targets) {
  const selfPgid = processes.get(process.pid)?.pgid;
  const groups = new Set();
  for (const [pid, started] of targets) {
    const entry = processes.get(pid);
    // A group is eligible only while it has a member observed in our tree
    // whose start time still matches. Never trust a stale numeric PID/PGID.
    if (entry?.started !== started || entry.pgid === rootPgid || pid <= 1 || pid === process.pid) {
      continue;
    }
    if (selfPgid !== undefined && entry.pgid > 1 && entry.pgid !== selfPgid) {
      groups.add(entry.pgid);
    } else {
      signalProcess(pid, "SIGKILL");
    }
  }
  for (const pgid of groups) {
    signalProcess(-pgid, "SIGKILL");
  }
}

function isParticipantPageUrl(url) {
  if (!url) {
    return false;
  }
  return /http:\/\/(?:localhost|127\.0\.0\.1):\d+\/(ad|consent|start|timeline|questionnaire|recruiter-exit)\b/.test(
    url
  );
}

async function closeAuxiliaryPages(context, keepPage) {
  for (const existingPage of context.pages()) {
    if (existingPage === keepPage || existingPage.isClosed()) {
      continue;
    }
    if (!isParticipantPageUrl(existingPage.url())) {
      await existingPage.close().catch(() => {});
    }
  }
}

async function resolveParticipantPage(context, fallbackPage, timeoutMs = 30000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const pages = context.pages();
    for (const candidate of pages) {
      if (!candidate.isClosed() && isParticipantPageUrl(candidate.url())) {
        return candidate;
      }
    }
    if (!fallbackPage.isClosed() && isParticipantPageUrl(fallbackPage.url())) {
      return fallbackPage;
    }
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  return fallbackPage;
}

function resolvePsynetCommand() {
  if (process.env.PSYNET_CMD) {
    return process.env.PSYNET_CMD;
  }
  const venvPsynet = path.join(process.cwd(), ".venv", "bin", "psynet");
  if (fs.existsSync(venvPsynet)) {
    return venvPsynet;
  }
  return "psynet";
}

function resolvePsynetLaunch(options = {}) {
  const debugArgs = getPsynetDebugArgs(options);
  const psynetCmd = resolvePsynetCommand();

  // In some environments, psynet debug local is only reliable when launched through uv.
  if (parseBoolEnv("PSYNET_USE_UV_RUN")) {
    const uvRunTarget = process.env.PSYNET_UV_RUN_TARGET || psynetCmd;
    return {
      cmd: "uv",
      args: ["run", uvRunTarget, ...debugArgs]
    };
  }

  return {
    cmd: psynetCmd,
    args: debugArgs
  };
}

// ---- Backend process lifecycle ---------------------------------------------
function startExperiment(experimentDir, options = {}) {
  const launch = resolvePsynetLaunch(options);
  if (!launch || !launch.cmd) {
    throw new Error("Unable to resolve psynet command.");
  }
  const logsDir = path.join(process.cwd(), "test-results", "psynet-backend-logs");
  fs.mkdirSync(logsDir, { recursive: true });
  const experimentName = path.basename(experimentDir);
  const logPath = path.join(logsDir, `${experimentName}-${Date.now()}.log`);
  const logStream = fs.createWriteStream(logPath, { flags: "a" });
  latestBackendLogPath = logPath;

  const proc = spawn(launch.cmd, launch.args, {
    detached: true,
    cwd: experimentDir,
    env: {
      ...process.env,
      KEEP_OLD_CHROME_WINDOWS_IN_DEBUG_MODE: "1",
      BROWSER: "false",
      SKIP_PYTHON_VERSION_CHECK: "1",
      ...(options.env || {})
    },
    stdio: ["ignore", "pipe", "pipe"]
  });
  runningExperiments.add(proc);

  const outputLines = [];
  let resolveUrl;
  let rejectUrl;
  const urlPromise = new Promise((resolve, reject) => {
    resolveUrl = resolve;
    rejectUrl = reject;
  });

  const handleLine = (line) => {
    outputLines.push(line);
    logStream.write(`${line}\n`);

    if (
      line.includes("Address already in use") ||
      /Port \d+ is already in use/.test(line) ||
      line.includes("Another local PsyNet server")
    ) {
      rejectUrl(
        new Error(
          `Startup failed because port ${DEBUG_PORT} is already in use.\n` +
            `Recent output:\n${outputLines.slice(-50).join("\n")}\n` +
            `Backend log: ${logPath}`
        )
      );
    }
    if (outputLines.length > 200) {
      outputLines.shift();
    }
    const recruitmentUrl = extractRecruitmentUrlFromLine(line);
    if (recruitmentUrl) {
      resolveUrl(recruitmentUrl);
    }
  };

  const rlOut = readline.createInterface({ input: proc.stdout });
  rlOut.on("line", handleLine);

  const rlErr = readline.createInterface({ input: proc.stderr });
  rlErr.on("line", handleLine);

  const timeoutMs = Number(process.env.PSYNET_RECRUITMENT_TIMEOUT_MS || 120000);
  const timeoutHandle = setTimeout(() => {
    const tail = outputLines.slice(-50).join("\n");
    rejectUrl(
      new Error(
        `Timed out waiting for recruitment URL after ${timeoutMs}ms.\n` +
          `Command: ${launch.cmd} ${launch.args.join(" ")}\n` +
          `Recent output:\n${tail}\n` +
          `Backend log: ${logPath}`
      )
    );
  }, timeoutMs);

  const clearStartupTimeout = () => clearTimeout(timeoutHandle);
  urlPromise.then(clearStartupTimeout, clearStartupTimeout);

  proc.on("exit", (code) => {
    logStream.end();
    if (code !== 0) {
      const tail = outputLines.slice(-50).join("\n");
      rejectUrl(
        new Error(
          `psynet debug local exited with code ${code}.\n` +
            `Command: ${launch.cmd} ${launch.args.join(" ")}\n` +
            `Recent output:\n${tail}\n` +
            `Backend log: ${logPath}`
        )
      );
    }
  });

  return {
    proc,
    urlPromise
  };
}

/**
 * Stop a server that startExperiment started. Calls that overlap, such as
 * a timed-out test's own cleanup and the leftover-server fixture, share one stop.
 */
function stopExperiment(proc) {
  if (!proc) {
    return Promise.resolve();
  }
  if (!stopPromises.has(proc)) {
    stopPromises.set(
      proc,
      stopProcess(proc).finally(() => runningExperiments.delete(proc))
    );
  }
  return stopPromises.get(proc);
}

async function stopProcess(proc, options = {}) {
  if (!proc.pid) {
    return;
  }
  const {
    graceMs = 15000,
    killWaitMs = 3000,
    port = DEBUG_PORT,
    portWaitMs = 10000
  } = options;
  const hasExited = () => proc.exitCode !== null || proc.signalCode !== null;
  const waitForExit = (timeoutMs) =>
    new Promise((resolve) => {
      if (hasExited()) {
        resolve(true);
        return;
      }
      let finished = false;
      const done = (didExit) => {
        if (finished) {
          return;
        }
        finished = true;
        resolve(didExit);
      };
      const timer = setTimeout(() => {
        proc.off("exit", onExit);
        done(false);
      }, timeoutMs);
      const onExit = () => {
        clearTimeout(timer);
        done(true);
      };
      proc.once("exit", onExit);
    });

  const targets = new Map();
  const forceKill = () => {
    const processes = readProcessTable();
    if (!hasExited()) {
      rememberProcessTree(proc.pid, processes, targets);
    }
    // Keep cleaning up the launcher's own group even after its leader exits.
    // If a leader is visible, skip it when the PID no longer identifies ours.
    const root = processes?.get(proc.pid);
    if (!root || targets.get(proc.pid) === root.started) {
      signalProcess(-proc.pid, "SIGKILL");
    }
    if (processes) {
      killRememberedProcesses(proc.pid, processes, targets);
    }
  };

  if (!hasExited()) {
    // Remember detached honcho groups before SIGINT can reparent them.
    rememberProcessTree(proc.pid, readProcessTable(), targets);
    signalProcess(-proc.pid, "SIGINT");
    if (!(await waitForExit(graceMs))) {
      forceKill();
      await waitForExit(killWaitMs);
    }
  }

  // Detached child processes can outlive the parent; ensure the port is actually free.
  if (!(await waitForPortToBeFree(port, portWaitMs))) {
    forceKill();
    const freed = await waitForPortToBeFree(port, portWaitMs);
    if (!freed) {
      console.warn(
        `Port ${port} is still in use after stopping PID ${proc.pid}.`
      );
    }
  }
}

/** Stop every server that startExperiment started and nothing has stopped yet. */
async function stopRunningExperiments() {
  for (const proc of [...runningExperiments]) {
    try {
      await stopExperiment(proc);
    } catch (error) {
      console.warn(`Could not stop the leftover server (PID ${proc.pid}):`, error);
    }
  }
}

// ---- Browser page selection / backend error detection ----------------------
async function beginExperiment(page, context, url) {
  const isPostAdParticipantPageUrl = (candidateUrl) =>
    /http:\/\/(?:localhost|127\.0\.0\.1):\d+\/(consent|start|timeline|questionnaire|recruiter-exit)\b/.test(
      candidateUrl || ""
    );

  const waitForPostAdParticipantPage = async (timeoutMs = 20000) => {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      for (const candidate of context.pages()) {
        if (candidate.isClosed()) {
          continue;
        }
        if (isPostAdParticipantPageUrl(candidate.url())) {
          return candidate;
        }
      }
      await page.waitForTimeout(100);
    }
    return null;
  };

  await page.goto(url);
  await page.waitForSelector("#begin-button, button.btn-primary", { timeout: 30000 });
  await page.click("#begin-button, button.btn-primary");

  let targetPage = await waitForPostAdParticipantPage(20000);
  if (!targetPage) {
    targetPage = page;
  }
  targetPage = await resolveParticipantPage(context, targetPage);
  await targetPage.waitForLoadState("domcontentloaded");
  await closeAuxiliaryPages(context, targetPage);
  return targetPage;
}

async function getPossibleBackendError(page) {
  if (!page || page.isClosed()) {
    return null;
  }

  const details = await page
    .evaluate((selectors) => {
      const hasErrorTemplate = selectors.every(
        (selector) => document.querySelector(selector) !== null
      );
      const title = (document?.title || "").trim();
      const headerText = (document.querySelector("#header")?.textContent || "").trim();
      const errorText = (document.querySelector("#error-text")?.textContent || "").trim();
      const detailText = (
        document.querySelector("#automatic-early-exit-ready")?.textContent || ""
      ).trim();

      return {
        hasErrorTemplate,
        title,
        headerText,
        errorText,
        detailText
      };
    }, PSYNET_ERROR_SELECTORS)
    .catch(() => null);

  if (!details || !details.hasErrorTemplate) {
    return null;
  }

  return {
    title: details.title,
    headerText: details.headerText,
    errorText: details.errorText,
    detailText: details.detailText
  };
}

async function assertNoBackendError(page) {
  const error = await getPossibleBackendError(page);
  if (!error) {
    return;
  }

  throw new Error(
    `PsyNet backend error page detected.\n` +
      `URL: ${page.url()}\n` +
      `Title: ${error.title || "<none>"}\n` +
      `Header: ${error.headerText || "<none>"}\n` +
      `Error text: ${error.errorText || "<none>"}\n` +
      `Details: ${error.detailText || "<none>"}\n` +
      `Backend log: ${latestBackendLogPath || "<unknown>"}`
  );
}

// Checks that the page fits its layout, and saves a screenshot of it as
// <name>.png in ARTIFACT_DIR, if set.
async function checkLayoutAndScreenshot(page, name) {
  expect(await page.evaluate(() => window.psynetLayout.check()), name).toEqual([]);
  if (process.env.ARTIFACT_DIR) {
    await page.screenshot({ path: `${process.env.ARTIFACT_DIR}/${name}.png`, fullPage: true });
  }
}

async function getPageUuid(page) {
  try {
    return await page.evaluate(() => window.pageUuid);
  } catch (e) {
    return null;
  }
}

// ---- Timeline interaction helpers ------------------------------------------
async function waitForPageChange(page, oldUuid, timeoutMs) {
  if (!oldUuid) {
    await page.waitForTimeout(500);
    return;
  }
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    await assertNoBackendError(page);
    const changed = await page
      .evaluate((uuid) => window.pageUuid && window.pageUuid !== uuid, oldUuid)
      .catch(() => false);
    if (changed) {
      return;
    }
    await page.waitForTimeout(200);
  }
  throw new Error(`Timed out waiting for page change after ${timeoutMs}ms.`);
}

async function waitForTimelinePageReady(page, timeoutMs = 30000) {
  await expect
    .poll(
      async () => {
        await assertNoBackendError(page);
        return page
          .evaluate(() => ({
            readyFlag: !!window.psynet?.pageReady,
            readyMarker:
              document.getElementById("main-body")?.getAttribute("data-page-ready") ||
              null
          }))
          .catch(() => ({ readyFlag: false, readyMarker: null }));
      },
      { timeout: timeoutMs }
    )
    .toEqual({
      readyFlag: true,
      readyMarker: "true"
    });
}

async function assertInplaceTimelinePathActive(page, timeoutMs = 10000) {
  await waitForTimelinePageReady(page, Math.max(timeoutMs, 5000));
  await expect
    .poll(
      async () => {
        await assertNoBackendError(page);
        return page
          .evaluate(() => ({
            flag:
              window.psynetTemplateData?.flags?.inplaceTimelineTransitions ?? null,
            directFragmentTransport:
              typeof window.psynet?.loadNextTimelinePageFromResponse === "function"
          }))
          .catch(() => ({ flag: null, directFragmentTransport: false }));
      },
      { timeout: timeoutMs }
    )
    .toEqual({
      flag: true,
      directFragmentTransport: true
    });
}

async function assertLegacyTimelinePathActive(page, timeoutMs = 10000) {
  await waitForTimelinePageReady(page, Math.max(timeoutMs, 5000));
  await expect
    .poll(
      async () => {
        await assertNoBackendError(page);
        return page
          .evaluate(() => ({
            flag:
              window.psynetTemplateData?.flags?.inplaceTimelineTransitions ?? null
          }))
          .catch(() => ({ flag: null }));
      },
      { timeout: timeoutMs }
    )
    .toEqual({
      flag: false
    });
}

function isInplaceTimelineModeEnabled() {
  return parseBoolEnv("inplace_timeline_transitions", true);
}

async function assertExpectedTimelinePathActive(page, timeoutMs = 10000) {
  if (isInplaceTimelineModeEnabled()) {
    await assertInplaceTimelinePathActive(page, timeoutMs);
    return;
  }
  await assertLegacyTimelinePathActive(page, timeoutMs);
}

async function kickoffTrial(page) {
  await waitForTimelinePageReady(page, 30000);
  if ((await page.locator("#audio-prompt-play").count()) > 0) {
    if (await page.locator("#audio-prompt-play").isEnabled()) {
      await page.click("#audio-prompt-play", { force: true }).catch(() => {});
    }
  }
  if ((await page.locator("#btn-record-record").count()) > 0) {
    if (await page.locator("#btn-record-record").isEnabled()) {
      await page.click("#btn-record-record", { force: true }).catch(() => {});
    }
  }
  if ((await page.locator("#buttonStart").count()) > 0) {
    if (await page.locator("#buttonStart").isEnabled()) {
      await page.click("#buttonStart", { force: true }).catch(() => {});
    }
  }
}

async function clickNext(page, timeoutMs) {
  const oldUuid = await getPageUuid(page);
  await page.click("#next-button");
  await waitForPageChange(page, oldUuid, timeoutMs);
  await waitForAnswersSent(page, timeoutMs);
}

// A page rendered in advance appears before the answer to the previous page
// reaches the server, which sends it in the background.
async function waitForAnswersSent(page, timeoutMs) {
  await page.waitForFunction(() => !window.psynet?.answers?.queue?.length, null, {
    timeout: timeoutMs
  });
}

async function clickNextAndWait(page, timeoutMs = 60000) {
  await waitForNextEnabled(page, timeoutMs);
  await clickNext(page, timeoutMs);
}

async function waitForNextEnabled(page, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    await assertNoBackendError(page);
    // Audio can resume on its own between isVisible() and click(). Recheck
    // the page instead of waiting for a dismissed prompt to reappear.
    const soundButton = page.locator("#resume-button");
    if (await soundButton.isVisible().catch(() => false)) {
      const remaining = deadline - Date.now();
      if (remaining <= 0) break;
      try {
        await soundButton.click({ timeout: Math.min(1000, remaining) });
      } catch (error) {
        if (!(error instanceof errors.TimeoutError)) throw error;
      }
      continue;
    }
    const isEnabled = await page
      .evaluate(() => {
        const btn = document.getElementById("next-button");
        return !!btn && !btn.hasAttribute("disabled");
      })
      .catch(() => false);
    if (isEnabled) {
      return;
    }
    await page.waitForTimeout(200);
  }
  const debugInfo = await getNextButtonDebugInfo(page);
  throw new Error(
    `Timed out waiting for next button to be enabled after ${timeoutMs}ms.\n` +
      `Debug context: ${JSON.stringify(debugInfo, null, 2)}`
  );
}

async function waitForAudioRecordingReady(page, timeoutMs = 45000) {
  await expect
    .poll(
      async () => {
        const [blobInfo, playEnabled, nextEnabled] = await Promise.all([
          page
            .evaluate(() => {
              const blob = psynet?.response?.staged?.blobs?.audioRecording || null;
              return {
                exists: !!blob,
                size: blob && typeof blob.size === "number" ? blob.size : 0
              };
            })
            .catch(() => ({ exists: false, size: 0 })),
          page
            .locator("#btn-record-play-recording")
            .isEnabled()
            .catch(() => false),
          page.locator("#next-button").isEnabled().catch(() => false)
        ]);
        return (blobInfo.exists && blobInfo.size > 0) || playEnabled || nextEnabled;
      },
      { timeout: timeoutMs }
    )
    .toBe(true);
}

// Call at a known first screen-recording page, before waiting for trial startup.
async function acceptAnswerScreenPermission(page) {
  const dialog = page.locator("#answer-recording-permission");
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", {name:"Share screen", exact:true}).click();
  await expect(dialog).toHaveCount(0);
}

async function waitForVideoRecordingReady(
  page,
  { timeoutMs = 45000, requireScreen = false } = {}
) {
  await expect
    .poll(
      async () => {
        const [blobInfo, playEnabled, nextEnabled] = await Promise.all([
          page
            .evaluate(() => {
              const camera = psynet?.response?.staged?.blobs?.cameraRecording || null;
              const screen = psynet?.response?.staged?.blobs?.screenRecording || null;
              return {
                cameraExists: !!camera,
                cameraSize:
                  camera && typeof camera.size === "number" ? camera.size : 0,
                screenExists: !!screen,
                screenSize:
                  screen && typeof screen.size === "number" ? screen.size : 0
              };
            })
            .catch(() => ({
              cameraExists: false,
              cameraSize: 0,
              screenExists: false,
              screenSize: 0
            })),
          page
            .locator("#btn-record-play-recording")
            .isEnabled()
            .catch(() => false),
          page.locator("#next-button").isEnabled().catch(() => false)
        ]);
        const cameraReady = blobInfo.cameraExists && blobInfo.cameraSize > 0;
        const screenReady = blobInfo.screenExists && blobInfo.screenSize > 0;
        return (
          (cameraReady && (!requireScreen || screenReady)) ||
          playEnabled ||
          nextEnabled
        );
      },
      { timeout: timeoutMs }
    )
    .toBe(true);
}

async function getNextButtonDebugInfo(page) {
  const url = page.url();
  const pageInfo = await page
    .evaluate(() => {
      const button = document.getElementById("next-button");
      const slider = document.getElementById("sliderpage_slider");
      const promptText = (document.getElementById("prompt-text")?.textContent || "")
        .replace(/\s+/g, " ")
        .trim();
      const mainBodyPreview = (document.getElementById("main-body")?.textContent || "")
        .replace(/\s+/g, " ")
        .trim()
        .slice(0, 250);
      const trialEvents = (psynet?.trial?.eventLog || []).slice(-20).map((event) => ({
        eventType: event.eventType,
        localTime: new Date(event.localTime).toISOString(),
        info: event.info ?? null
      }));

      return {
        promptText,
        mainBodyPreview,
        trialState: psynet?.trial?.state ?? null,
        trialInProgress: !!psynet?.trial?.inProgress,
        nextButton: button
          ? {
              text: (button.textContent || "").trim(),
              disabled: button.hasAttribute("disabled"),
              className: button.className
            }
          : null,
        slider: slider
          ? {
              value: slider.value,
              rawValue: slider.getAttribute("raw-value"),
              outputValue: slider.getAttribute("output-value"),
              disabled: slider.hasAttribute("disabled")
            }
          : null,
        activeSounds: (psynet?.media?.sounds || []).map((sound) => sound.stimulusId),
        trialEvents
      };
    })
    .catch((error) => ({ evaluateError: error.message }));
  return { url, ...pageInfo };
}

async function getPromptText(page) {
  const prompt = page.locator("#prompt-text");
  if ((await prompt.count()) === 0) {
    return "";
  }
  return (await prompt.first().innerText()).trim();
}

async function advanceOneStep(page, options = {}) {
  const timeoutMs = options.timeoutMs ?? 60000;

  const nextButton = page.locator("#next-button");
  if ((await nextButton.count()) === 0) {
    return false;
  }

  if (!(await nextButton.isEnabled())) {
    await kickoffTrial(page);
    await waitForNextEnabled(page, Math.min(timeoutMs, 15000)).catch(() => {});
  }

  if (!(await nextButton.isEnabled())) {
    return false;
  }

  await clickNext(page, timeoutMs);
  return true;
}

async function advanceUntilPromptContains(page, text, options = {}) {
  const maxSteps = options.maxSteps ?? 20;
  const stallLimit = options.stallLimit ?? 6;
  const timeoutMs = options.timeoutMs ?? 60000;
  let stalledAttempts = 0;

  for (let step = 0; step < maxSteps; step += 1) {
    const promptText = await getPromptText(page);
    if (promptText.includes(text)) {
      return;
    }

    const progressed = await advanceOneStep(page, { timeoutMs });
    if (progressed) {
      stalledAttempts = 0;
      continue;
    }

    stalledAttempts += 1;
    if (stalledAttempts >= stallLimit) {
      throw new Error(
        `Could not progress to prompt containing "${text}". Current prompt: "${promptText}".`
      );
    }
    await page.waitForTimeout(1000);
  }

  throw new Error(`Did not reach prompt containing "${text}" within ${maxSteps} steps.`);
}

async function waitForPromptContains(page, text, timeout = 90000) {
  await expect
    .poll(
      () =>
        page
          .evaluate((expectedText) => {
            const promptText = document.getElementById("prompt-text")?.innerText || "";
            const mainBodyText = document.getElementById("main-body")?.innerText || "";
            return (
              promptText.includes(expectedText) || mainBodyText.includes(expectedText)
            );
          }, text)
          .catch(() => false),
      { timeout }
    )
    .toBe(true);
}

async function waitForMainBodyContains(page, text, timeout = 90000) {
  await expect
    .poll(
      () =>
        page
          .evaluate((expectedText) => {
            const mainBodyText = document.getElementById("main-body")?.innerText || "";
            return mainBodyText.includes(expectedText);
          }, text)
          .catch(() => false),
      { timeout }
    )
    .toBe(true);
}

async function withExperiment(page, context, experimentDir, runTest) {
  const reuseRecruitmentUrl = process.env.PSYNET_RECRUITMENT_URL || null;
  const usingExistingBackend = !!reuseRecruitmentUrl;
  const experimentHandle = usingExistingBackend
    ? { proc: null, urlPromise: Promise.resolve(reuseRecruitmentUrl) }
    : startExperiment(experimentDir);
  const { proc, urlPromise } = experimentHandle;

  let experimentPage = null;
  try {
    const url = await urlPromise;
    const runUrl = usingExistingBackend ? withFreshParticipantIds(url) : url;
    experimentPage = await beginExperiment(page, context, runUrl);
    return await runTest(experimentPage);
  } finally {
    try {
      if (experimentPage && !experimentPage.isClosed()) {
        // A canceled navigation can hang in Firefox or leave the participant
        // page open. Close it without running beforeunload before server shutdown.
        await experimentPage.goto("about:blank", { timeout: 5000 }).catch(() => {});
        if (!experimentPage.isClosed() && experimentPage.url() !== "about:blank") {
          await experimentPage.close();
        }
      }
    } finally {
      await stopExperiment(proc);
    }
  }
}

function startResponseSubmitTracker(page) {
  let count = 0;
  const onResponse = (response) => {
    const request = response.request();
    if (
      request.method() === "POST" &&
      response.ok() &&
      response.url().includes("/response")
    ) {
      count += 1;
    }
  };
  page.on("response", onResponse);
  return {
    getCount: () => count,
    stop: () => page.off("response", onResponse)
  };
}

async function waitForResponseSubmitIncrement(
  tracker,
  baselineCount,
  increment = 1,
  timeout = 120000
) {
  await expect
    .poll(() => tracker.getCount(), { timeout })
    .toBeGreaterThanOrEqual(baselineCount + increment);
}

async function waitForPageLoaded(page, timeoutMs = 120000) {
  await page.waitForFunction(() => window.psynet?.pageLoaded === true, {
    timeout: timeoutMs
  });
}

async function completeInitialGateway(page, timeout = 120000) {
  await expect(page.locator("body")).toContainText(
    "To proceed, click the button below.",
    { timeout }
  );
  const gatewayButton = page.locator("#consent");
  await expect(gatewayButton).toBeVisible({ timeout });
  await expect(gatewayButton).toBeEnabled({ timeout });
  const consentClickedAtMs = Date.now();
  await gatewayButton.click();
  return { consentClickedAtMs };
}

function isTimelineDocumentResponse(response) {
  let url;
  try {
    url = new URL(response.url());
  } catch {
    return false;
  }
  if (response.request().method() !== "GET" || url.pathname !== "/timeline") {
    return false;
  }
  // JSON fragments use mode=. Last-arrival skip can 302 GET /timeline when
  // page_uuid advances during read-only render; first-paint must wait for the
  // following HTML document, not the empty redirect body.
  if (url.searchParams.has("mode")) {
    return false;
  }
  return response.status() === 200 || response.status() === 503;
}

function parseTrackedParticipantRequest(urlLike, method) {
  let url;
  try {
    url = new URL(urlLike);
  } catch {
    return null;
  }
  const path = url.pathname;
  if (method === "POST" && path === "/participant") {
    return { kind: "create_participant", method, path };
  }
  if (method === "POST" && path === "/load-participant") {
    return { kind: "load_participant", method, path };
  }
  if (method === "GET" && path === "/start") {
    return { kind: "start_page", method, path };
  }
  if (method === "GET" && path === "/timeline") {
    return {
      kind: url.searchParams.has("mode") ? "timeline_json" : "timeline_document",
      method,
      path
    };
  }
  if (method === "POST" && path === "/response") {
    return { kind: "response", method, path };
  }
  return null;
}

function requestDurationMs(request, fallbackMs) {
  const timing = request.timing();
  if (timing && timing.responseEnd >= 0) {
    return timing.responseEnd;
  }
  return fallbackMs;
}

function parseServerTiming(header) {
  const metrics = {};
  if (!header) {
    return metrics;
  }
  for (const part of String(header).split(",")) {
    const pieces = part.trim().split(";");
    const name = pieces[0];
    if (!name) {
      continue;
    }
    const dur = pieces.find((piece) => piece.trim().startsWith("dur="));
    if (dur) {
      const value = Number(dur.trim().slice(4));
      if (Number.isFinite(value)) {
        metrics[name] = value;
      }
    }
  }
  return metrics;
}

function wakeTokenFromResponseBody(body) {
  if (!body || body[0] !== "{") {
    return null;
  }
  try {
    const payload = JSON.parse(body);
    return payload?.page?.attributes?.timeline_hold?.wake_token || null;
  } catch {
    return null;
  }
}

function startParticipantRequestTracker(page) {
  const records = [];
  const pending = [];
  const startedAt = new WeakMap();
  const onRequest = (request) => {
    if (parseTrackedParticipantRequest(request.url(), request.method())) {
      startedAt.set(request, Date.now());
    }
  };
  const onResponse = (response) => {
    const request = response.request();
    const parsed = parseTrackedParticipantRequest(response.url(), request.method());
    if (!parsed) {
      return;
    }
    const task = (async () => {
      await response.finished().catch(() => {});
      const wallMs = Date.now() - (startedAt.get(request) || Date.now());
      const extras = {
        serverTiming: parseServerTiming(response.headers()["server-timing"]),
      };
      extras.serverTimingMs = extras.serverTiming.app ?? null;
      if (parsed.kind === "response") {
        const posted = request.postData() || "";
        extras.holdResume =
          posted.includes('"timeline_hold_resume": true') ||
          posted.includes('"timeline_hold_resume":true');
        extras.responseWakeToken = wakeTokenFromResponseBody(
          await response.text().catch(() => "")
        );
      }
      records.push({
        ...parsed,
        ...extras,
        status: response.status(),
        durationMs: requestDurationMs(request, wallMs),
        busy: response.status() === 503,
        startedAtMs: startedAt.get(request) || Date.now(),
        finishedAtMs: Date.now()
      });
    })();
    pending.push(task);
  };
  page.on("request", onRequest);
  page.on("response", onResponse);
  return {
    records,
    async flush() {
      await Promise.all(pending);
    },
    stop() {
      page.off("request", onRequest);
      page.off("response", onResponse);
    }
  };
}

function summarizeParticipantRequests(records) {
  if (!records.length) {
    return "no tracked requests";
  }
  return records
    .map((record) => {
      const duration = record.durationMs == null ? "?" : `${Math.round(record.durationMs)}ms`;
      const extra =
        record.kind === "response" && record.holdResume != null
          ? ` holdResume=${record.holdResume}${formatServerTimingExtra(record)}`
          : formatServerTimingExtra(record);
      return `${record.method} ${record.path} ${record.status} ${duration}${
        record.busy ? " busy" : ""
      }${extra}`;
    })
    .join("; ");
}

function formatServerTimingExtra(record) {
  const detail = serverQueueDetail(record);
  return detail ? ` ${detail}` : "";
}

function requestHandlerMs(record) {
  if (record?.serverTimingMs != null) {
    return record.serverTimingMs;
  }
  return record?.durationMs ?? 0;
}

function serverQueueDetail(record) {
  const serverMs = record?.serverTimingMs;
  if (serverMs == null) {
    return "";
  }
  const timing = record.serverTiming || {};
  const queueMs =
    record.durationMs != null ? Math.max(0, record.durationMs - serverMs) : null;
  const parts = [`server=${Math.round(serverMs)}ms`];
  for (const name of ["lock", "page", "process", "barriers", "render"]) {
    if (timing[name] != null) {
      parts.push(`${name}=${Math.round(timing[name])}`);
    }
  }
  if (queueMs != null) {
    parts.push(`queue~${Math.round(queueMs)}`);
  }
  return parts.join(" ");
}

function requestTimingDetail(record, fallbackMs) {
  if (record == null && fallbackMs == null) {
    return "missing";
  }
  const wallMs = record?.durationMs ?? fallbackMs;
  const wallLabel = wallMs == null ? "missing" : `${Math.round(wallMs)}ms`;
  const extra = serverQueueDetail(record);
  return extra ? `${wallLabel} ${extra}` : wallLabel;
}

function unexpectedBlockingRequests(records, maxDurationMs) {
  // Busy 503s are judged by the same hang cap as other requests. That
  // hold-resume uses NOWAIT is pinned by
  // test_process_response_ready_hold_resume_locks_with_nowait.
  return records.filter((record) => requestHandlerMs(record) >= maxDurationMs);
}

async function enterTimelineAfterGateway(page, timeout = 120000) {
  const tracker = startParticipantRequestTracker(page);
  // Ignore 302s from last-arrival skip; paint comes from the 200 HTML body.
  const timelineResponsePromise = page.waitForResponse(isTimelineDocumentResponse, {
    timeout
  });
  let startSeenAt = null;
  page
    .locator("#starting-experiment")
    .waitFor({ state: "visible", timeout })
    .then(() => {
      startSeenAt = Date.now();
    })
    .catch(() => {});
  const { consentClickedAtMs } = await completeInitialGateway(page, timeout);
  const timelineResponse = await timelineResponsePromise;
  await timelineResponse.finished().catch(() => {});
  const timelineAtMs = Date.now();
  const html = await timelineResponse.text().catch(() => "");
  await tracker.flush();
  return {
    html,
    tracker,
    paint: html.includes("psynet-template-data")
      ? readTimelinePageFromHtml(html)
      : {
          type: null,
          showsHold: false,
          silentHold: false
        },
    timeline: {
      status: timelineResponse.status(),
      durationMs: requestDurationMs(
        timelineResponse.request(),
        timelineAtMs - consentClickedAtMs
      ),
      busy: timelineResponse.status() === 503,
      busyPage: html.includes("temporarily busy")
    },
    start: {
      sawStartPage: startSeenAt !== null,
      dwellMs: startSeenAt !== null ? timelineAtMs - startSeenAt : 0,
      consentToTimelineMs: timelineAtMs - consentClickedAtMs,
      consentClickedAtMs,
      timelineAtMs
    }
  };
}

async function captureFirstTimelineAfterGateway(page, timeout = 120000) {
  const entry = await enterTimelineAfterGateway(page, timeout);
  entry.tracker.stop();
  return entry.html;
}

function timelineHoldReleaseProbeScript() {
  // Listeners belong on every document. Wrapping resumeTimelineHold happens
  // later, after window.psynet exists, via wrapTimelineHoldResumeProbe.
  const storedNumber = (key) => {
    try {
      const raw = sessionStorage.getItem(key);
      const value = raw == null ? null : Number(raw);
      return Number.isFinite(value) ? value : null;
    } catch (error) {
      return null;
    }
  };
  const storedText = (key) => {
    try {
      return sessionStorage.getItem(key);
    } catch (error) {
      return null;
    }
  };
  const probe = window.__psynetHoldReleaseProbe || {
    wakeReceivedAtMs: storedNumber("__psynetHoldWakeReceivedAtMs"),
    holdEndedAtMs: storedNumber("__psynetHoldEndedAtMs"),
    previousHoldEndedAtMs: storedNumber("__psynetPrevHoldEndedAtMs"),
    wakeReason: storedText("__psynetHoldWakeReason"),
    resumeReasons: [],
    nextPageHoldResumes: [],
    wrappedResume: false,
    wrappedNextPage: false
  };
  window.__psynetHoldReleaseProbe = probe;

  const persistClock = (key, value) => {
    try {
      if (value == null) {
        sessionStorage.removeItem(key);
      } else {
        sessionStorage.setItem(key, String(value));
      }
    } catch (error) {
      // Private mode can block sessionStorage; the in-memory probe still works.
    }
  };

  if (!window.__psynetHoldReleaseProbeListeners) {
    window.__psynetHoldReleaseProbeListeners = true;
    window.addEventListener("timelineHoldWakeReceived", (event) => {
      if (probe.wakeReceivedAtMs == null) {
        probe.wakeReceivedAtMs = Date.now();
        probe.wakeReason = event.detail?.reason || null;
        persistClock("__psynetHoldWakeReceivedAtMs", probe.wakeReceivedAtMs);
        persistClock("__psynetHoldWakeReason", probe.wakeReason);
        if (typeof window.__psynetRecordHoldResume === "function") {
          window.__psynetRecordHoldResume({
            kind: "wake",
            reason: event.detail?.reason || null
          });
        }
      }
    });
    window.addEventListener("timelineHoldEnded", () => {
      if (probe.holdEndedAtMs == null) {
        probe.holdEndedAtMs = Date.now();
        persistClock("__psynetHoldEndedAtMs", probe.holdEndedAtMs);
        if (typeof window.__psynetRecordHoldResume === "function") {
          window.__psynetRecordHoldResume({ kind: "holdEnded" });
        }
      }
    });
    window.addEventListener("timelineHoldStarted", () => {
      const current = window.__psynetHoldReleaseProbe;
      if (!current) {
        return;
      }
      // Keep the previous hold's end clock. A later hold, or a legacy reload
      // that starts a hold controller, must not erase the resume we already saw.
      current.previousHoldEndedAtMs = current.holdEndedAtMs;
      persistClock("__psynetPrevHoldEndedAtMs", current.holdEndedAtMs);
      current.wakeReceivedAtMs = null;
      current.holdEndedAtMs = null;
      current.wakeReason = null;
      persistClock("__psynetHoldWakeReceivedAtMs", null);
      persistClock("__psynetHoldEndedAtMs", null);
      persistClock("__psynetHoldWakeReason", null);
    });
  }

  const wrapNamed = (object, name, record) => {
    const current = object[name];
    if (typeof current !== "function") {
      return false;
    }
    if (current.__psynetProbeWrapped) {
      return true;
    }
    const wrapped = async function () {
      record(arguments);
      return current.apply(this, arguments);
    };
    wrapped.__psynetProbeWrapped = true;
    object[name] = wrapped;
    return true;
  };

  window.__psynetHoldReleaseProbeInstallWrap = () => {
    const object = window.psynet;
    if (!object) {
      return false;
    }
    probe.wrappedResume = wrapNamed(object, "resumeTimelineHold", (args) => {
      probe.resumeReasons.push({ reason: args[0], atMs: Date.now() });
      if (typeof window.__psynetRecordHoldResume === "function") {
        window.__psynetRecordHoldResume({ reason: args[0] });
      }
    });
    probe.wrappedNextPage = wrapNamed(object, "nextPage", (args) => {
      const options = args[4] || {};
      if (options.timelineHoldResume) {
        probe.nextPageHoldResumes.push({ atMs: Date.now() });
      }
    });
    probe.wrappedApproved = wrapNamed(object, "handleApprovedResponse", (args) => {
      const response = args[0] || {};
      const details = {
        kind: "approved",
        hasFragment: Boolean(response.timeline_fragment),
        hasHold: Boolean(response.page && response.page.attributes && response.page.attributes.timeline_hold),
        pageType: (response.page && response.page.attributes && response.page.attributes.type) || null,
        requiresReload: object.requiresFullPageReloadTransition
          ? object.requiresFullPageReloadTransition(response)
          : null,
        inplace:
          window.psynetTemplateData && window.psynetTemplateData.flags
            ? window.psynetTemplateData.flags.inplaceTimelineTransitions
            : null
      };
      probe.approvedResponses = probe.approvedResponses || [];
      probe.approvedResponses.push(details);
      if (typeof window.__psynetRecordHoldResume === "function") {
        window.__psynetRecordHoldResume(details);
      }
    });
    probe.wrappedRejected = wrapNamed(object, "handleRejectedResponse", (args) => {
      const response = args[0] || {};
      const details = {
        kind: "rejected",
        message: response.message || null
      };
      if (typeof window.__psynetRecordHoldResume === "function") {
        window.__psynetRecordHoldResume(details);
      }
    });
    probe.wrappedReload = wrapNamed(object, "loadNextTimelinePageWithReload", () => {
      if (typeof window.__psynetRecordHoldResume === "function") {
        window.__psynetRecordHoldResume({ kind: "reload" });
      }
    });
    return Boolean(probe.wrappedResume);
  };

  // Wrap as soon as window.psynet exists. Concurrent late waiters can resume
  // before Playwright's page.evaluate runs, and those resumes must still land
  // in resumeLog.
  const pollWrap = () => {
    if (window.__psynetHoldReleaseProbeInstallWrap()) {
      return;
    }
    const delay =
      document.getElementById("psynet-template-data") || window.psynet ? 0 : 50;
    setTimeout(pollWrap, delay);
  };
  pollWrap();
}

async function installTimelineHoldReleaseProbeOnContext(context) {
  // Install before navigation so a later full-page resume cannot drop the probe.
  await context.addInitScript(timelineHoldReleaseProbeScript);
}

function isDestroyedExecutionContext(error) {
  const message = String(error && error.message ? error.message : error);
  // Legacy hold resume reloads the document. Playwright sometimes reports
  // that as "Execution context was destroyed", and sometimes as a locator
  // assertion whose received count is undefined instead of 0 or 1.
  return (
    message.includes("Execution context was destroyed") ||
    /because of a navigation/i.test(message) ||
    /Target (closed|page, context or browser has been closed)/i.test(message) ||
    (/Received:\s*undefined/i.test(message) &&
      /locator\(|toHaveCount|toContainText|toHaveClass|waitForFunction/i.test(
        message
      ))
  );
}

async function evaluateOnLivePage(page, pageFunction, timeout = 10000) {
  const deadline = Date.now() + timeout;
  let lastError;
  while (Date.now() < deadline) {
    try {
      return await page.evaluate(pageFunction);
    } catch (error) {
      lastError = error;
      if (!isDestroyedExecutionContext(error)) {
        throw error;
      }
      await page.waitForLoadState("domcontentloaded").catch(() => {});
      const remaining = Math.max(250, deadline - Date.now());
      // Legacy hold resume can land on the HTML busy page first. Wait for
      // psynet.js before retrying so the next evaluate is not a ReferenceError.
      await page
        .waitForFunction(() => window.psynet, { timeout: remaining })
        .catch(() => {});
    }
  }
  throw lastError;
}

async function installTimelineHoldReleaseProbe(page) {
  // Record the first hold-wake and hold-ended browser events. These are
  // hold-controller signals, not a live eventLog poll.
  await evaluateOnLivePage(page, timelineHoldReleaseProbeScript);
}

function startTimelineHoldSocketTracker(page) {
  const frames = [];
  const onWebSocket = (ws) => {
    ws.on("framereceived", (event) => {
      const payload = String(event.payload || "");
      if (
        payload.includes("timeline_hold_wake") ||
        payload.includes("wake_token")
      ) {
        frames.push(payload);
      }
    });
  };
  page.on("websocket", onWebSocket);
  return {
    frames,
    stop() {
      page.off("websocket", onWebSocket);
    }
  };
}

async function readTimelineHoldReleaseProbe(page) {
  // Legacy hold resumes reload the document. Retry on the live page instead
  // of treating a destroyed context as missing clocks.
  return evaluateOnLivePage(page, () => window.__psynetHoldReleaseProbe || null)
    .then(
      (probe) =>
        probe || {
          wakeReceivedAtMs: null,
          holdEndedAtMs: null,
          previousHoldEndedAtMs: null,
          wakeReason: null,
          resumeReasons: [],
          nextPageHoldResumes: [],
          wrappedResume: false
        }
    )
    .catch(() => ({
      wakeReceivedAtMs: null,
      holdEndedAtMs: null,
      previousHoldEndedAtMs: null,
      wakeReason: null,
      resumeReasons: [],
      nextPageHoldResumes: [],
      wrappedResume: false
    }));
}

async function wrapTimelineHoldResumeProbe(page) {
  // Legacy hold resume reloads the document. Retry after that navigation
  // instead of treating a destroyed execution context as a test failure.
  return evaluateOnLivePage(page, () => {
    if (typeof window.__psynetHoldReleaseProbeInstallWrap === "function") {
      return window.__psynetHoldReleaseProbeInstallWrap();
    }
    return false;
  });
}

async function silenceTimelineHoldSafetyPollState(page) {
  return evaluateOnLivePage(page, () => {
    const controller = window.psynet && window.psynet.timelineHold;
    if (controller) {
      clearTimeout(controller.safetyTimer);
      controller.safetyTimer = null;
      if (controller.hold) {
        controller.hold.safety_poll_ms = 60000;
      }
      // Keep deferred wake retries. A later beginTimelineHold would otherwise
      // schedule a fresh 2s poll while a concurrent last arriver is still in
      // serialized POST /participant (often >2s).
      psynet.scheduleTimelineHoldCheck = function (target) {
        if (target && target.resumeRequested) {
          target.resumeRequested = false;
          setTimeout(() => psynet.resumeTimelineHold("queued hold wake"), 0);
        }
      };
      return {
        state: "silenced",
        wakeToken: controller.hold?.wake_token || null
      };
    }
    if (!document.getElementById("psynet-timeline-hold-indicator")) {
      return { state: "cleared", wakeToken: null };
    }
    return { state: "waiting", wakeToken: null };
  });
}

async function silenceTimelineHoldSafetyPoll(page) {
  const result = await silenceTimelineHoldSafetyPollState(page);
  return result.state === "silenced";
}

function resumeReasonsSince(probe, startedAtMs) {
  return (probe.resumeReasons || []).filter(
    (entry) => entry.atMs >= startedAtMs
  );
}

function holdEndedAtMsFromProbe(probe, resumeLog = []) {
  if (probe?.holdEndedAtMs != null) {
    return probe.holdEndedAtMs;
  }
  if (probe?.previousHoldEndedAtMs != null) {
    return probe.previousHoldEndedAtMs;
  }
  const loggedEnd = [...resumeLog]
    .reverse()
    .find((entry) => entry.kind === "holdEnded");
  return loggedEnd?.atMs ?? null;
}

async function waitForHeldParticipantToResume(
  page,
  { prompt, timeout = 120000, resumeLog = [] } = {}
) {
  // Legacy hold resume reloads this document. Locator assertions can fail with
  // Received: undefined; treat that as navigation and retry after load.
  if (!prompt) {
    throw new Error("waitForHeldParticipantToResume requires a prompt.");
  }
  const deadline = Date.now() + timeout;
  let lastError;
  while (Date.now() < deadline) {
    const remaining = Math.max(250, deadline - Date.now());
    try {
      await expect(page.locator("#main-body")).toContainText(prompt, {
        timeout: remaining
      });
      await expect(page.locator("#psynet-timeline-hold-indicator")).toHaveCount(
        0,
        { timeout: remaining }
      );
      await expect(page.locator("body")).not.toHaveClass(/timeline-held/, {
        timeout: remaining
      });
      const probe = await readTimelineHoldReleaseProbe(page);
      const endedAtMs = holdEndedAtMsFromProbe(probe, resumeLog);
      if (endedAtMs == null) {
        lastError = new Error(
          "waitForHeldParticipantToResume missing holdEndedAtMs; the probe did not see timelineHoldEnded."
        );
        await page.waitForTimeout(50);
        continue;
      }
      return { resumedAtMs: endedAtMs };
    } catch (error) {
      lastError = error;
      if (!isDestroyedExecutionContext(error)) {
        throw error;
      }
      await page.waitForLoadState("domcontentloaded").catch(() => {});
    }
  }
  throw lastError;
}

function readTimelinePageFromHtml(html) {
  const match = html.match(
    /<script id="psynet-template-data" type="application\/json">\s*([\s\S]*?)\s*<\/script>/
  );
  if (!match) {
    throw new Error("Timeline HTML is missing #psynet-template-data.");
  }
  const payload = JSON.parse(match[1]);
  const hold = payload?.page?.attributes?.timeline_hold;
  return {
    type: payload?.page?.attributes?.type ?? null,
    showsHold: html.includes('id="psynet-timeline-hold-indicator"'),
    wakeToken: hold?.wake_token ?? null,
    silentHold: Boolean(hold?.silent)
  };
}

async function clickConsentButton(page, timeout = 120000) {
  const consentButton = page.locator("#consent");
  await expect(consentButton).toBeVisible({ timeout });
  await expect(consentButton).toBeEnabled({ timeout });
  await waitForPageLoaded(page, timeout);
  // PsyNet enables the button before the page is ready, and answers a click
  // before then with a "Please wait" alert.
  await waitForTimelinePageReady(page, timeout);
  await consentButton.click();
}

async function captureTrialEventBaseline(page) {
  return page
    .evaluate(() => (psynet?.trial?.eventLog || []).length)
    .catch(() => 0);
}

async function waitForTrialEvents(
  page,
  eventTypes,
  { timeoutMs = 30000, baselineIndex = 0 } = {}
) {
  await expect
    .poll(
      async () => {
        const seenEventTypes = await page
          .evaluate((baseline) =>
            (() => {
              const eventLog = psynet?.trial?.eventLog || [];
              const startIndex = eventLog.length >= baseline ? baseline : 0;
              return eventLog.slice(startIndex).map((event) => event.eventType);
            })(),
            baselineIndex
          )
          .catch(() => []);
        return eventTypes.every((eventType) => seenEventTypes.includes(eventType));
      },
      { timeout: timeoutMs }
    )
    .toBe(true);
}

// Starts a participant in each browser context and takes them all past the
// initial gateway and the experiment's first page at the same time, as
// participants who are grouped on arrival need. ``label`` goes into each
// participant's ids. Returns the participants' pages, in the contexts' order.
async function startParticipantsTogether(contexts, recruitmentUrl, label) {
  const participants = [];
  for (const [index, context] of contexts.entries()) {
    participants.push(
      await beginExperiment(
        await context.newPage(),
        context,
        withFreshParticipantIds(recruitmentUrl, `${label}_${index}`)
      )
    );
  }
  await Promise.all(
    participants.map(async (participant) => {
      await completeInitialGateway(participant);
      await clickNextAndWait(participant);
    })
  );
  return participants;
}

function withFreshParticipantIds(rawUrl, label = null) {
  const url = new URL(rawUrl);
  const randomSuffix = Math.random().toString(36).slice(2, 10);
  const suffix = label ? `${label}_${randomSuffix}` : randomSuffix;
  if (url.searchParams.has("assignmentId")) {
    url.searchParams.set("assignmentId", `a_${suffix}`);
  }
  if (url.searchParams.has("hitId")) {
    url.searchParams.set("hitId", `h_${suffix}`);
  }
  if (url.searchParams.has("workerId")) {
    url.searchParams.set("workerId", `w_${suffix}`);
  }
  return url.toString();
}

async function clickFinish(page, timeoutMs) {
  await page.click("#Finish");
  await page.waitForFunction(
    () => window.location.href.includes("recruiter-exit"),
    { timeout: timeoutMs }
  ).catch(() => {});
}

async function advanceUntilFinish(page, options = {}) {
  const maxSteps = options.maxSteps ?? 120;
  const timeoutMs = options.timeoutMs ?? 90000;

  for (let i = 0; i < maxSteps; i += 1) {
    const finish = page.locator("#Finish");
    if ((await finish.count()) > 0 && (await finish.isVisible())) {
      await clickFinish(page, timeoutMs);
      return;
    }

    const nextButton = page.locator("#next-button");
    if ((await nextButton.count()) > 0) {
      if (await nextButton.isEnabled()) {
        await clickNext(page, timeoutMs);
        continue;
      }
      const oldUuid = await getPageUuid(page);
      await kickoffTrial(page);
      await page.waitForTimeout(1000);
      if (await nextButton.isEnabled()) {
        await clickNext(page, timeoutMs);
        continue;
      }

      // Some pages (e.g., recording/upload pages) need real-time processing before
      // the next button becomes available. Wait for natural readiness.
      await waitForNextEnabled(page, Math.min(timeoutMs, 30000)).catch(() => {});
      if (await nextButton.isEnabled()) {
        await clickNext(page, timeoutMs);
        continue;
      }

      const changed = await page
        .evaluate((uuid) => !!window.pageUuid && window.pageUuid !== uuid, oldUuid)
        .catch(() => false);
      if (changed) {
        continue;
      }

      await assertNoBackendError(page);
      await page.waitForTimeout(500);
      continue;
    }

    const oldUuid = await getPageUuid(page);
    await kickoffTrial(page);
    await waitForPageChange(page, oldUuid, Math.min(timeoutMs, 30000)).catch(
      () => {}
    );
    const changed = await page
      .evaluate((uuid) => !!window.pageUuid && window.pageUuid !== uuid, oldUuid)
      .catch(() => false);
    if (changed) {
      continue;
    }
    await assertNoBackendError(page);
    await page.waitForTimeout(500);
  }

  throw new Error("Experiment did not finish within expected steps.");
}

/**
 * Note the recording badge's text whenever it appears, on this page and later
 * ones. A short recording's badge can be gone before a slow test looks for it.
 */
async function watchRecordingBadge(page) {
  const watch = () => new MutationObserver(() => {
    const badge = document.getElementById("background-recording-status");
    if (badge) window.recordingBadgeSeen = badge.textContent;
  }).observe(document, {childList:true, subtree:true});
  await page.addInitScript(watch);
  await page.evaluate(watch);
}

async function expectRecordingBadgeSeen(page) {
  await expect.poll(
    () => page.evaluate(() => window.recordingBadgeSeen), {timeout:45000}
  ).toBe("Recording");
}

async function prepareRecordingFixture(page, {screen = false} = {}) {
  await watchRecordingBadge(page);
  await completeInitialGateway(page);
  await expect(page.locator("#main-body")).toContainText("Record a short clip.");
  if (screen) await acceptAnswerScreenPermission(page);
  const badge = page.locator("#background-recording-status");
  // Playwright's WebKit on Linux can't record.
  if (await page.evaluate(() => "MediaRecorder" in window)) {
    await expectRecordingBadgeSeen(page);
  }
  await waitForVideoRecordingReady(page, {timeoutMs:45000, requireScreen:screen});
  await waitForNextEnabled(page, 30000);
  await expect(badge).toHaveCount(0);
}

async function submitRecordingFixture(page, options) {
  await prepareRecordingFixture(page, options);
  const acceptance = page.waitForResponse(response =>
    new URL(response.url()).pathname === "/response" &&
    response.request().method() === "POST", {timeout:20000}
  );
  await page.locator("#next-button").click();
  const response = await acceptance;
  const accepted = await response.json();
  expect(accepted.submission).toBe("approved");
  expect(response.request().postData()).not.toContain('name="cameraRecording"');
  await expect(page.locator("#main-body")).toContainText("Independent page reached.");
  return {accepted, response};
}

/**
 * Decode a captured Blob stored in window[name] and check that it plays.
 * A nonempty Blob or a valid header does not show that a truncated recording
 * is usable, so recordings cut short are checked this way.
 */
async function expectBlobPlays(page, name) {
  await page.evaluate(name => {
    const video = document.createElement("video");
    video.id = name;
    video.muted = true;
    video.src = URL.createObjectURL(window[name]);
    document.body.append(video);
  }, name);
  const video = page.locator(`video#${name}`);
  await expect.poll(() => video.evaluate(element => element.readyState >= 2 && element.videoWidth > 0)).toBe(true);
  await video.evaluate(element => element.play());
  await expect.poll(() => video.evaluate(element => element.currentTime)).toBeGreaterThan(0);
}

module.exports = {
  expectBlobPlays,
  watchRecordingBadge,
  expectRecordingBadgeSeen,
  prepareRecordingFixture,
  submitRecordingFixture,
  advanceUntilFinish,
  advanceUntilPromptContains,
  assertNoBackendError,
  beginExperiment,
  checkLayoutAndScreenshot,
  captureFirstTimelineAfterGateway,
  enterTimelineAfterGateway,
  installTimelineHoldReleaseProbe,
  installTimelineHoldReleaseProbeOnContext,
  startTimelineHoldSocketTracker,
  readTimelineHoldReleaseProbe,
  waitForHeldParticipantToResume,
  silenceTimelineHoldSafetyPoll,
  silenceTimelineHoldSafetyPollState,
  wrapTimelineHoldResumeProbe,
  evaluateOnLivePage,
  isDestroyedExecutionContext,
  resumeReasonsSince,
  clickConsentButton,
  clickFinish,
  clickNextAndWait,
  completeInitialGateway,
  captureTrialEventBaseline,
  assertExpectedTimelinePathActive,
  assertInplaceTimelinePathActive,
  assertLegacyTimelinePathActive,
  getPageUuid,
  isInplaceTimelineModeEnabled,
  startExperiment,
  startParticipantsTogether,
  startResponseSubmitTracker,
  stopExperiment,
  stopProcess,
  stopRunningExperiments,
  isPortInUse,
  waitForResponseSubmitIncrement,
  waitForMainBodyContains,
  waitForPromptContains,
  waitForTrialEvents,
  waitForAudioRecordingReady,
  waitForVideoRecordingReady,
  acceptAnswerScreenPermission,
  waitForTimelinePageReady,
  readTimelinePageFromHtml,
  startParticipantRequestTracker,
  summarizeParticipantRequests,
  requestHandlerMs,
  requestTimingDetail,
  unexpectedBlockingRequests,
  withExperiment,
  withFreshParticipantIds,
  waitForNextEnabled,
  waitForPageChange
};
