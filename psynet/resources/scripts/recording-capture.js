/** Shared camera/screen ownership and bounded per-page WebM capture.
 * Streams belong to the document, while recorder instances belong to a clip.
 * Recording controls share this module so page
 * cleanup discards a clip without revoking an otherwise reusable permission.
 */
export class RecordingDevices {
  constructor() {
    this.streams = new Map();
  }

  reusable(source, audio) {
    const stream = this.streams.get(source);
    return stream && stream.getVideoTracks().some(track => track.readyState === "live") &&
      (!audio || (stream._psynetAudio === JSON.stringify(audio) &&
        (source === "screen" || stream.getAudioTracks().some(track => track.readyState === "live"))));
  }

  async acquire(source, {audio = false, lowResolution = false} = {}) {
    let stream = this.streams.get(source);
    if (!this.reusable(source, audio)) {
      const keepVideo = source === "camera" && this.reusable(source, false);
      // No awaited work before acquisition: callers can invoke this directly
      // from a permission button and retain screen capture's user activation.
      if (keepVideo) {
        const microphone = await navigator.mediaDevices.getUserMedia({video:false, audio});
        stream.getAudioTracks().forEach(track => { stream.removeTrack(track); track.stop(); });
        microphone.getAudioTracks().forEach(track => stream.addTrack(track));
      } else {
        this.release(source);
        stream = await (source === "camera"
          ? navigator.mediaDevices.getUserMedia({video:true, audio})
          : navigator.mediaDevices.getDisplayMedia({video:true, audio}));
        const {width, height, frameRate} = stream.getVideoTracks()[0]?.getSettings() ?? {};
        stream._psynetNative = {width, height, frameRate};
      }
      stream._psynetAudio = JSON.stringify(audio);
      this.streams.set(source, stream);
    }
    try {
      // Removing constraints need not undo an earlier downscale, so answer
      // capture asks for the track's original settings again.
      const constraints = lowResolution
        ? {width:{ideal:640,max:640},height:{ideal:480,max:480},frameRate:{ideal:15,max:15}}
        : stream._psynetDownscaled
          ? Object.fromEntries(Object.entries(stream._psynetNative ?? {})
            .filter(([, value]) => value).map(([key, value]) => [key, {ideal:value}]))
          : {};
      await Promise.all(stream.getVideoTracks().map(track => track.applyConstraints(constraints)));
      stream._psynetDownscaled = lowResolution;
    } catch (error) {
      console.warn("Could not apply recording resolution", source, error);
      this.release(source);
      throw error;
    }
    // Silent pages must also release the microphone, not just omit its samples.
    if (!audio) {
      stream.getAudioTracks().forEach(track => { stream.removeTrack(track); track.stop(); });
      stream._psynetAudio = JSON.stringify(false);
    }
    return audio ? stream : new MediaStream(stream.getVideoTracks());
  }

  release(source) {
    this.streams.get(source)?.getTracks().forEach(track => track.stop());
    this.streams.delete(source);
  }

  async acquireAnswer(source, audio = false, labels) {
    if (source === "camera" || this.reusable(source, audio)) {
      return this.acquire(source, {audio});
    }
    // Screen permission must be requested by a click in the owning document.
    return new Promise((resolve, reject) => {
      const dialog = document.createElement("dialog");
      dialog.id = "answer-recording-permission";
      const message = document.createElement("p");
      message.textContent = labels.answer;
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = labels.screen;
      let finished = false;
      const finish = () => {
        if (finished) return false;
        finished = true;
        dialog.close(); dialog.remove();
        return true;
      };
      button.onclick = () => {
        button.disabled = true;
        this.acquire(source, {audio}).then(stream => {
          if (!finish()) { this.release(source); return; }
          resolve(stream);
        }, error => { if (finish()) reject(error); });
      };
      dialog.addEventListener("cancel", event => {
        event.preventDefault();
        if (finish()) reject(new Error("Screen recording declined."));
      });
      dialog.append(message, button);
      if (labels.skip) {
        const skip = document.createElement("button");
        skip.type = "button";
        skip.textContent = labels.skip;
        skip.onclick = () => {
          if (finish()) reject(new Error("Screen recording declined."));
        };
        dialog.append(skip);
      }
      document.body.append(dialog);
      dialog.showModal();
    });
  }
}

const recorders = new Map();

// Show only the badge's dot while its words would run into the countdown.
function fitRecordingStatus() {
  const label = document.querySelector("#background-recording-status span");
  const countdown = document.querySelector("#timeline-countdown-region > *")?.getBoundingClientRect();
  if (!label) return;
  // Growing back takes more room, so that changing digits don't make it flicker.
  const needed = label.classList.contains("visually-hidden") ? 16 : 4;
  label.classList.remove("visually-hidden");
  const room = label.parentElement.getBoundingClientRect().left - countdown?.right;
  label.classList.toggle("visually-hidden", Boolean(countdown?.width) && room < needed);
}

// Changes size when the countdown comes, changes or goes, or its text is resized.
const countdownRegion = document.getElementById("timeline-countdown-region");
if (countdownRegion) new ResizeObserver(fitRecordingStatus).observe(countdownRegion);
window.addEventListener("resize", fitRecordingStatus);

/** Show what a recorder is doing in the page's one "Recording" badge.
 *
 * Every recorder in the document shares the badge: it says "Recording" while
 * any of them records, and goes once each has passed a null label. It never
 * throws, so a fault in the badge can't interrupt a recording.
 */
export function showRecordingStatus(recorder, label, recording = false) {
  try {
    if (label) recorders.set(recorder, {label, recording});
    else recorders.delete(recorder);
    const statuses = [...recorders.values()];
    const shown = statuses.find(status => status.recording) || statuses[0];
    let badge = document.getElementById("background-recording-status");
    if (!shown) { badge?.remove(); return; }
    if (!badge) {
      badge = document.createElement("div");
      badge.id = "background-recording-status";
      badge.className = "psynet-status-chip";
      badge.setAttribute("role", "status");
      badge.append(document.createElement("span"));
      // Beside the page's content, so it stays when the next page swaps in.
      document.getElementById("main-body")?.before(badge);
    }
    badge.classList.toggle("stopped", !shown.recording);
    if (badge.textContent !== shown.label) {
      badge.firstChild.textContent = shown.label;
      fitRecordingStatus();
    }
    badge.dataset.bytes = String([...recorders.keys()].reduce((sum, item) => sum + (item.size || 0), 0));
  } catch (error) {
    console.warn("Could not update the recording badge", error);
  }
}

export class RecordingClip {
  constructor(stream, {maxBytes = 128 * 1024 * 1024, maxDuration = null,
    lowBitrate = false, keepOnSizeLimit = false, labels = {}, onChange = () => {}} = {}) {
    this.stream = stream;
    // For the badge: `recording`, and `stopped` if it should say so afterwards.
    this.labels = labels;
    this.maxBytes = maxBytes;
    // Answer recordings are discarded at the size limit rather than submitted
    // incomplete; background clips keep what was captured.
    this.keepOnSizeLimit = keepOnSizeLimit;
    this.maxDuration = maxDuration;
    this.lowBitrate = lowBitrate;
    this.onChange = onChange;
    this.reset();
  }

  startRecording() {
    if (this.recorder?.state === "recording") return;
    this.reset();
    if (!this.stream) { this.error = "missing_recording"; return; }
    try {
      this.recorder = new MediaRecorder(this.stream, {
        mimeType:"video/webm",
        ...(this.lowBitrate ? {videoBitsPerSecond:256000,audioBitsPerSecond:32000} : {}),
      });
      this.done = new Promise(resolve => { this.resolve = resolve; });
      this.recorder.ondataavailable = event => {
        const flushed = this.flushed;
        this.flushed = null;
        // After the size limit, ignore later chunks: a gap would corrupt the file.
        if (!this.error && this.outcome !== "size_limit") {
          if (this.size + event.data.size > this.maxBytes && this.keepOnSizeLimit) {
            this.outcome = "size_limit";
            this.stop();
          } else if (this.size + event.data.size > this.maxBytes) {
            this.error = "size_limit";
            this.chunks = [];
            this.stop();
          } else { this.chunks.push(event.data); this.size += event.data.size; }
          this.changed();
        }
        flushed?.();
      };
      this.recorder.onstop = () => { this.detach(); this.resolve(); this.changed(); };
      this.recorder.onerror = () => { this.error = "capture_error"; this.chunks = []; this.stop(); };
      this.ended = () => { this.outcome = "source_ended"; this.stop(); this.changed(); };
      this.stream.getVideoTracks().forEach(track => track.addEventListener("ended", this.ended));
      this.recorder.start(1000);
      this.showStatus();
      if (this.maxDuration !== null) {
        this.timer = setTimeout(() => { this.outcome = "duration_limit"; this.stop(); this.changed(); }, this.maxDuration * 1000);
      }
    } catch (error) {
      console.warn("Could not start recording", error);
      this.error = "capture_error";
      this.detach();
      this.resolve?.();
    }
  }

  showStatus() {
    const recording = this.getState() === "recording";
    showRecordingStatus(this, recording ? this.labels.recording : this.labels.stopped, recording);
  }

  changed() {
    this.showStatus();
    this.onChange(this);
  }

  detach() {
    clearTimeout(this.timer);
    if (this.ended) this.stream?.getVideoTracks().forEach(track => track.removeEventListener("ended", this.ended));
  }

  stop() {
    clearTimeout(this.timer);
    try {
      if (this.recorder && this.recorder.state !== "inactive") {
        this.recorder.stop();
        // The browser may never confirm the stop.
        this.showStatus();
      }
    } catch (error) {
      console.warn("Could not stop recording", error);
      this.error = "capture_error";
      this.resolve?.();
    }
  }

  /** Collect everything recorded so far without stopping the recording.
   *
   * requestData() delivers the data through a later dataavailable event, so
   * wait for it (briefly) before reading the chunks.
   */
  async flush() {
    if (this.recorder?.state !== "recording") return;
    const delivered = new Promise(resolve => { this.flushed = resolve; });
    try {
      this.recorder.requestData();
    } catch (error) {
      console.warn("Could not collect recorded data", error);
      this.flushed = null;
      return;
    }
    let timer;
    try {
      await Promise.race([delivered, new Promise(resolve => { timer = setTimeout(resolve, 3000); })]);
    } finally { clearTimeout(timer); this.flushed = null; }
  }

  /** Stop and wait briefly for the final chunk.
   *
   * If the browser never confirms the stop, keep the chunks captured so far:
   * they cover the recording up to the last one-second slice. An empty result
   * is still reported as a missing recording by every caller.
   */
  async stopRecording() {
    this.stop();
    let timer;
    try {
      await Promise.race([this.done, new Promise(resolve => {
        timer = setTimeout(() => {
          console.warn("The recorder did not confirm stopping; keeping the captured chunks.");
          resolve();
        }, 3000);
      })]);
    } finally { clearTimeout(timer); }
  }

  /** Return the captured WebM, or an empty Blob when capture failed. */
  getBlob() {
    return this.error ? new Blob([]) : new Blob(this.chunks, {type:"video/webm"});
  }

  getState() { return this.recorder?.state || "inactive"; }

  reset() {
    this.stop();
    this.detach();
    if (this.recorder) {
      this.recorder.ondataavailable = null;
      this.recorder.onstop = null;
      this.recorder.onerror = null;
    }
    this.resolve?.();
    this.flushed?.();
    this.flushed = null;
    this.recorder = null;
    showRecordingStatus(this, null);
    this.chunks = [];
    this.size = 0;
    this.error = null;
    this.outcome = null;
    this.done = Promise.resolve();
  }
}
