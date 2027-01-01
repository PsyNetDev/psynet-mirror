const path = require("path");
const { test, expect } = require("./fixtures");
const {
  withExperiment, completeInitialGateway, acceptAnswerScreenPermission, waitForNextEnabled,
} = require("./psynetHarness");

test.beforeEach(() => { process.env.PSYNET_TEST_RECORDING_BADGE = "1"; });
test.afterEach(() => { delete process.env.PSYNET_TEST_RECORDING_BADGE; });

// Camera answers are covered by prepareRecordingFixture.
test("recording badge follows screen-only and audio answers @inplace-only @media", async ({page, context}) => {
  test.setTimeout(120000);
  await context.addInitScript(() => {
    // Not in the blank page that the test starts from.
    if (!window.MediaDevices) return;
    const getUserMedia = MediaDevices.prototype.getUserMedia;
    MediaDevices.prototype.getUserMedia = async function (constraints) {
      const stream = await getUserMedia.call(this, constraints);
      if (!constraints.video) window.microphone = stream;
      return stream;
    };
  });
  await withExperiment(page, context, path.resolve("tests/playwright/experiments/asynchronous_recording"), async p => {
    const badge = p.locator("#background-recording-status");
    await completeInitialGateway(p);
    await acceptAnswerScreenPermission(p);
    await expect(badge).toHaveText("Recording", {timeout:20000});
    await expect(badge).toHaveCount(0, {timeout:10000});
    await waitForNextEnabled(p, 30000);
    await p.locator("#next-button").click();

    // The audio answer could run for 30 s, so only ending it early clears the badge.
    await expect(p.locator("#main-body")).toContainText("Record your voice.", {timeout:30000});
    await expect(badge).toHaveText("Recording", {timeout:20000});
    await p.locator("#btn-record-stop").click();
    await expect(badge).toHaveCount(0);

    await p.locator("#btn-record-record").click();
    await expect(badge).toHaveText("Recording");
    await p.evaluate(() => {
      // Chromium ends a lost track before its stream stops being active.
      Object.defineProperty(microphone, "active", {value:true});
      const [track] = microphone.getAudioTracks();
      track.stop();
      track.dispatchEvent(new Event("ended"));
    });
    await expect(badge).toHaveCount(0);
  });
});
