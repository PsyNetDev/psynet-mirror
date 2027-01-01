const path = require("path");
const { test, expect } = require("./fixtures");
const {
  withExperiment, completeInitialGateway, acceptAnswerScreenPermission, waitForNextEnabled,
  watchRecordingBadge, expectRecordingBadgeSeen,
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
      const [track] = constraints.video ? [] : stream.getAudioTracks();
      // Firefox doesn't pass on events sent to a track by hand, so keep what
      // the page would run if the microphone were lost.
      const listen = track?.addEventListener;
      if (track) track.addEventListener = function (type, listener, ...options) {
        if (type === "ended") window.loseMicrophone = () => {
          // Chromium ends a lost track before its stream stops being active.
          Object.defineProperty(stream, "active", {value:true});
          Object.defineProperty(track, "readyState", {value:"ended"});
          listener();
        };
        return listen.call(this, type, listener, ...options);
      };
      return stream;
    };
  });
  await withExperiment(page, context, path.resolve("tests/playwright/experiments/asynchronous_recording"), async p => {
    const badge = p.locator("#background-recording-status");
    await watchRecordingBadge(p);
    let load;
    await context.route("**/static/scripts/recording-capture.js", route => { load = () => route.continue(); }, {times:1});
    await completeInitialGateway(p);
    // Leaving a page mustn't wait while the badge's script is still loading.
    await expect.poll(() => Boolean(load)).toBe(true);
    expect(await p.evaluate(() => Promise.race([
      psynet.releaseUnusedRecordingStreams().then(() => "left"),
      new Promise(resolve => setTimeout(resolve, 1000, "waited")),
    ]))).toBe("left");
    await load();
    await acceptAnswerScreenPermission(p);
    await expectRecordingBadgeSeen(p);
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
    await p.evaluate(() => loseMicrophone());
    await expect(badge).toHaveCount(0);
  });
});
