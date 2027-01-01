const path = require("path");
const { test, expect } = require("./fixtures");
const { expectBlobPlays } = require("./psynetHarness");

test("camera video survives changes in microphone requirements @both", async ({page}) => {
  await page.route("https://capture.test/", route => route.fulfill({contentType:"text/html",body:"<main>Capture</main>"}));
  await page.route("https://capture.test/recording-capture.js", route => route.fulfill({
    contentType:"text/javascript",path:path.resolve("psynet/resources/scripts/recording-capture.js"),
  }));
  await page.goto("https://capture.test/");
  const result = await page.evaluate(async () => {
    const {RecordingDevices} = await import("/recording-capture.js");
    const devices = new RecordingDevices();
    const original = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    const requests = [];
    navigator.mediaDevices.getUserMedia = constraints => {
      requests.push(constraints);
      return original(constraints);
    };
    try {
      const first = await devices.acquire("camera", {audio:true});
      const microphone = first.getAudioTracks()[0];
      const silent = await devices.acquire("camera");
      const microphoneStopped = microphone.readyState === "ended" && devices.streams.get("camera").getAudioTracks().length === 0;
      const changed = await devices.acquire("camera", {audio:{channelCount:1}});
      return {
        sameVideo: [silent, changed].every(stream => stream.getVideoTracks()[0] === first.getVideoTracks()[0]),
        silent: silent.getAudioTracks().length === 0,
        microphoneStopped,
        videoRequests: requests.filter(request => request.video).length,
        microphoneRequests: requests.filter(request => request.video === false).length,
      };
    } finally {
      navigator.mediaDevices.getUserMedia = original;
      devices.release("camera");
    }
  });
  expect(result).toEqual({sameVideo:true,silent:true,microphoneStopped:true,videoRequests:1,microphoneRequests:1});
});

test("answer capture after background capture restores the camera's settings @both", async ({page, browserName}) => {
  test.fail(browserName === "firefox", "Found with Dallinger#10095: Firefox keeps the camera's frame rate above the 15 fps background limit.");
  await page.route("https://capture.test/", route => route.fulfill({contentType:"text/html",body:"<main>Capture</main>"}));
  await page.route("https://capture.test/recording-capture.js", route => route.fulfill({
    contentType:"text/javascript",path:path.resolve("psynet/resources/scripts/recording-capture.js"),
  }));
  await page.goto("https://capture.test/");
  const result = await page.evaluate(async () => {
    const {RecordingDevices} = await import("/recording-capture.js");
    const devices = new RecordingDevices();
    try {
      const rate = stream => stream.getVideoTracks()[0].getSettings().frameRate;
      const native = rate(await devices.acquire("camera"));
      const background = rate(await devices.acquire("camera", {lowResolution:true}));
      const answer = rate(await devices.acquire("camera"));
      return {native, background, answer};
    } finally {
      devices.release("camera");
    }
  });
  expect(result.background).toBeLessThanOrEqual(15);
  expect(result.answer).toBe(result.native);
});

test("a recording whose stop is never confirmed keeps playable chunks @both @media", async ({page}) => {
  await page.route("https://capture.test/", route => route.fulfill({contentType:"text/html",body:"<main>Capture</main>"}));
  await page.route("https://capture.test/recording-capture.js", route => route.fulfill({
    contentType:"text/javascript",path:path.resolve("psynet/resources/scripts/recording-capture.js"),
  }));
  await page.goto("https://capture.test/");
  await page.evaluate(async () => {
    const {RecordingDevices, RecordingClip} = await import("/recording-capture.js");
    const devices = new RecordingDevices();
    const clip = new RecordingClip(await devices.acquire("camera"), {maxDuration:30});
    clip.startRecording();
    await new Promise(resolve => setTimeout(resolve, 2500));
    // The browser never confirms the stop, so the 3-second fallback applies.
    clip.recorder.stop = () => {};
    await clip.stopRecording();
    window.salvaged = clip.getBlob();
  });
  expect(await page.evaluate(() => salvaged.size)).toBeGreaterThan(0);
  await expectBlobPlays(page, "salvaged");
});

test("one badge shows while any recorder captures, and never afterwards @both @media", async ({page}) => {
  await page.route("https://capture.test/", route => route.fulfill({contentType:"text/html",body:'<main id="main-body">Capture</main>'}));
  await page.route("https://capture.test/recording-capture.js", route => route.fulfill({
    contentType:"text/javascript",path:path.resolve("psynet/resources/scripts/recording-capture.js"),
  }));
  await page.goto("https://capture.test/");
  const seen = await page.evaluate(async () => {
    const {RecordingDevices, RecordingClip, showRecordingStatus} = await import("/recording-capture.js");
    const stream = await new RecordingDevices().acquire("camera");
    const badge = () => [...document.querySelectorAll("#background-recording-status:has(+ #main-body)")]
      .map(element => element.textContent).join("|");
    const seen = {};
    const clip = options => new RecordingClip(stream, {labels:{recording:"Recording"}, ...options});
    const endings = {
      stopped: clip => clip.stopRecording(),
      "page left": clip => clip.reset(),
      "recorded again": async clip => {
        await clip.stopRecording();
        clip.startRecording();
        seen["second take"] = badge();
        await clip.stopRecording();
      },
      "recorder failed": clip => clip.recorder.onerror(),
      "camera lost": clip => clip.ended(),
      "too large": () => {},
      "stop unconfirmed": clip => {
        clip.recorder.onstop = clip.recorder.ondataavailable = null;
        clip.stop();
        clip.resolve();
      },
    };
    for (const [name, end] of Object.entries(endings)) {
      const one = clip(name === "too large" ? {maxBytes:1} : {});
      one.startRecording();
      const during = badge();
      await end(one);
      await one.done;
      seen[name] = [during, badge()];
    }
    const failed = new RecordingClip(null, {labels:{recording:"Recording"}});
    failed.startRecording();
    seen["never started"] = ["Recording", badge()];
    // An audio answer's recorder is separate, but shares the badge.
    const video = clip();
    const audio = {};
    video.startRecording();
    showRecordingStatus(audio, "Recording", true);
    const together = badge();
    await video.stopRecording();
    seen["one of two stopped"] = [together, badge()];
    showRecordingStatus(audio, null);
    seen["both stopped"] = ["Recording", badge()];
    return seen;
  });
  expect(seen).toEqual({
    stopped:["Recording", ""], "page left":["Recording", ""], "recorded again":["Recording", ""], "second take":"Recording",
    "recorder failed":["Recording", ""], "camera lost":["Recording", ""], "too large":["Recording", ""], "stop unconfirmed":["Recording", ""],
    "never started":["Recording", ""], "one of two stopped":["Recording", "Recording"], "both stopped":["Recording", ""],
  });
});

test("a badge that can't be drawn doesn't interrupt the recording @both @media", async ({page}) => {
  await page.route("https://capture.test/", route => route.fulfill({contentType:"text/html",body:'<main id="main-body">Capture</main>'}));
  await page.route("https://capture.test/recording-capture.js", route => route.fulfill({
    contentType:"text/javascript",path:path.resolve("psynet/resources/scripts/recording-capture.js"),
  }));
  await page.goto("https://capture.test/");
  const result = await page.evaluate(async () => {
    const {RecordingDevices, RecordingClip} = await import("/recording-capture.js");
    document.getElementById("main-body").before = () => { throw new Error("No badge"); };
    const stream = await new RecordingDevices().acquire("camera");
    const clip = new RecordingClip(stream, {labels:{recording:"Recording"}, maxDuration:1.5});
    clip.startRecording();
    await clip.done;
    return {error:clip.error, outcome:clip.outcome, recorded:clip.getBlob().size > 0};
  });
  expect(result).toEqual({error:null, outcome:"duration_limit", recorded:true});
});
