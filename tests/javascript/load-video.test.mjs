import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { it } from "node:test";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const SOURCE = fs.readFileSync(
  path.join(ROOT, "psynet/resources/scripts/psynet.js"),
  "utf8"
);
const CREATE_VIDEO = SOURCE.match(
  /createMediaFromBuffer\.video = async function[\s\S]*?\n    \};/
)[0];

function makeVideoLoader(player, isCurrentLoadGeneration = () => true) {
  const createMediaFromBuffer = {};
  const createdBlobs = [];
  const psynet = {
    log: { debug() {}, warn() {} },
    media: {
      data: { video: { "slider-video": {} } },
      downloadProgress: { set() {} },
      isCurrentLoadGeneration,
      registerObjectUrl: (url) => url,
    },
  };
  const FakeURL = {
    createObjectURL(blob) {
      createdBlobs.push(blob);
      return "blob:test-video";
    },
  };
  new Function(
    "createMediaFromBuffer",
    "psynet",
    "document",
    "URL",
    "HTMLMediaElement",
    CREATE_VIDEO
  )(
    createMediaFromBuffer,
    psynet,
    { getElementById: () => player },
    FakeURL,
    { HAVE_CURRENT_DATA: 2 }
  );
  return { loadVideo: createMediaFromBuffer.video, psynet, createdBlobs };
}

function makeFakePlayer(onLoad) {
  const listeners = new Map();
  let src = "";
  return {
    preload: "",
    readyState: 0,
    error: null,
    loads: 0,
    classList: { remove() {} },
    get src() {
      return src;
    },
    // Like a real media element, setting src starts a load.
    set src(value) {
      src = value;
      this.load();
    },
    addEventListener(type, fn) {
      listeners.set(type, fn);
    },
    removeEventListener(type, fn) {
      if (listeners.get(type) === fn) listeners.delete(type);
    },
    emit(type) {
      listeners.get(type)?.();
    },
    load() {
      this.loads += 1;
      onLoad(this, listeners);
    },
  };
}

it("preserves Blob MIME type and resolves on loadeddata without waiting for canplaythrough", async () => {
  let listenersBeforeLoad = [];
  const player = makeFakePlayer((el, listeners) => {
    listenersBeforeLoad = [...listeners.keys()];
    queueMicrotask(() => {
      el.readyState = 2;
      el.emit("loadeddata");
    });
  });
  const { loadVideo, psynet, createdBlobs } = makeVideoLoader(player);
  const blob = new Blob([new Uint8Array([1, 2, 3])], { type: "video/mp4" });

  const ok = await loadVideo(blob, {
    stimulusId: "slider-video",
    mediaType: "video",
    fileId: "slider-video",
    loadGeneration: 1,
  });

  assert.equal(ok, true);
  assert.equal(player.preload, "auto");
  assert.equal(createdBlobs[0], blob);
  assert.equal(createdBlobs[0].type, "video/mp4");
  assert.ok(listenersBeforeLoad.includes("loadeddata"));
  assert.ok(listenersBeforeLoad.includes("canplaythrough"));
  assert.equal(player.loads, 1);
  assert.equal(psynet.media.data.video["slider-video"].loaded, true);
});

it("retries a failed load once, then rejects instead of hanging", async () => {
  const player = makeFakePlayer((el) => {
    queueMicrotask(() => {
      el.error = { code: 3, message: "MEDIA_ERR_DECODE" };
      el.emit("error");
    });
  });
  const { loadVideo } = makeVideoLoader(player);

  await assert.rejects(
    loadVideo(new Uint8Array([1, 2, 3]).buffer, {
      stimulusId: "slider-video",
      mediaType: "video",
      fileId: "slider-video",
      loadGeneration: 1,
    }),
    /Failed to load video 'slider-video' \(MediaError 3: MEDIA_ERR_DECODE\)\./
  );
  assert.equal(player.loads, 2);
});

it("loads a video whose first load attempt fails", async () => {
  const player = makeFakePlayer((el) => {
    queueMicrotask(() => {
      if (el.loads === 1) {
        el.error = { code: 2, message: "" };
        el.emit("error");
      } else {
        el.error = null;
        el.readyState = 2;
        el.emit("loadeddata");
      }
    });
  });
  const { loadVideo } = makeVideoLoader(player);

  const ok = await loadVideo(new Uint8Array([1, 2, 3]).buffer, {
    stimulusId: "slider-video",
    mediaType: "video",
    fileId: "slider-video",
    loadGeneration: 1,
  });

  assert.equal(ok, true);
  assert.equal(player.loads, 2);
});

it("ignores errors from a load the participant has already left", async () => {
  let current = true;
  const player = makeFakePlayer((el) => {
    queueMicrotask(() => {
      current = false;
      el.emit("error");
    });
  });
  const { loadVideo } = makeVideoLoader(player, () => current);

  const ok = await loadVideo(new Uint8Array([1, 2, 3]).buffer, {
    stimulusId: "slider-video",
    mediaType: "video",
    fileId: "slider-video",
    loadGeneration: 1,
  });

  assert.equal(ok, false);
});

it("cleans up listeners when video is already ready after setting src", async () => {
  let remainingListeners;
  const player = makeFakePlayer((el, listeners) => {
    el.readyState = 2;
    remainingListeners = listeners;
  });
  const { loadVideo } = makeVideoLoader(player);

  const ok = await loadVideo(new Uint8Array([1, 2, 3]).buffer, {
    stimulusId: "slider-video",
    mediaType: "video",
    fileId: "slider-video",
    loadGeneration: 1,
  });

  assert.equal(ok, true);
  assert.equal(remainingListeners.size, 0);
});
