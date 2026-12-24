// Countdown for a page with a time_limit (see Page.time_limit).
//
// The server sends the seconds left when the page is drawn, so a reload
// continues the same countdown. Elements with data-psynet-seconds-left show
// it; without one, the module adds a bar with "N s left" where timeline holds
// show their status, hidden while the page is being submitted or held, while
// a barrier's release counts down (see psynet.waiting), and once it reaches
// zero. At zero the module dispatches psynet:timeLimitReached on document, so
// custom scripts can stage their state, then submits with time_limit_reached
// in its metadata. The server records the page's time_limit_answer, or with
// CURRENT_ANSWER (config.currentAnswer) the answer the page's controls hold.
// If the server's deadline is still some way off, it returns the seconds
// left and the countdown resumes. The settings arrive in
// psynet.pageState.timeLimit, not in the page's config.

export function activate({root, psynet}) {
    var config = psynet.pageState && psynet.pageState.timeLimit;
    if (!config) return undefined;
    // secondsLeft was measured when the server drew the page, before the
    // page's scripts loaded.
    var deadline = (psynet.pageReceivedAt || Date.now()) + Number(config.secondsLeft) * 1000;
    var labels = Array.from(root.querySelectorAll("[data-psynet-seconds-left]"));
    var line = null;
    var track = null;
    if (labels.length === 0) {
        line = document.createElement("div");
        line.className = "psynet-status-chip psynet-time-left psynet-time-limit";
        track = document.createElement("span");
        track.className = "psynet-time-track";
        track.setAttribute("aria-hidden", "true");
        var parts = String(config.text).split("{SECONDS}");
        var text = document.createElement("span");
        var label = document.createElement("span");
        label.setAttribute("data-psynet-seconds-left", "");
        text.append(parts[0], label, parts.slice(1).join("{SECONDS}"));
        line.append(track, text);
        (document.getElementById("timeline-hold-region") || root).append(line);
        labels = [label];
    }
    var timer = null;
    var submitted = false;
    var stopped = false;
    var retries = 0;

    function retry() {
        // A blocked or failed submission is retried a few times.
        if (stopped || retries >= 10 || !root.isConnected) return;
        retries += 1;
        submitted = false;
        timer = window.setTimeout(submit, 1000);
    }

    async function currentAnswer() {
        // The answer the page's controls would submit, without validating it.
        // As on Next, a stage handler (e.g. MonitorControl's) runs first.
        var retrieve = psynet.getRetrieveResponseHandler && psynet.getRetrieveResponseHandler();
        var stage = psynet.getStageResponseHandler && psynet.getStageResponseHandler();
        // Lets a stage handler (e.g. SurveyJS's) skip its validation for this submission only.
        psynet.timeLimitSubmitting = true;
        try {
            if (retrieve) return retrieve() || {};
            if (stage && (await stage()) === psynet.SUBMISSION_HANDLED) return null;
        } catch (error) {
            console.warn("Could not read the answer when the time limit ran out:", error);
        } finally {
            psynet.timeLimitSubmitting = false;
        }
        return (psynet.response && psynet.response.staged) || {};
    }

    // Including a JSPage's answer, which is sent in the background.
    function submitting() {
        return Boolean(psynet.pageState.submitting || (psynet.answers && psynet.answers.sending));
    }

    function submit() {
        if (submitted || stopped) return;
        if (!psynet.pageReady || submitting() || psynet.timelineHold) {
            // Another submission is under way, or the page is still loading.
            timer = window.setTimeout(submit, 500);
            return;
        }
        submitted = true;
        document.dispatchEvent(new Event("psynet:timeLimitReached"));
        var staged = (psynet.response && psynet.response.staged) || {};
        var early = null;
        var refused = false;
        function onRejection(response) {
            if (response && response.time_limit_seconds_left !== undefined) {
                early = Number(response.time_limit_seconds_left);
            } else if (response && response.message) {
                // For example a stale second tab: the participant has already
                // been told, and retrying would repeat the alert.
                refused = true;
            }
        }
        Promise.resolve(config.currentAnswer ? currentAnswer() : {})
            .then(function (answer) {
                // The page's own handler has already submitted it.
                if (answer === null) return true;
                var rawAnswer = answer.rawAnswer === undefined ? null : answer.rawAnswer;
                var metadata = Object.assign(
                    {}, staged.metadata || {}, answer.metadata || {}, {time_limit_reached: true}
                );
                var blobs = config.currentAnswer ? Object.assign({}, staged.blobs, answer.blobs) : {};
                return psynet.nextPage(rawAnswer, metadata, blobs, onRejection);
            })
            .then(function (accepted) {
                if (accepted !== false || stopped) return;
                if (refused) {
                    stopped = true;
                } else if (early !== null) {
                    deadline = Date.now() + early * 1000;
                    submitted = false;
                    tick();
                } else {
                    retry();
                }
            }, retry);
    }

    function tick() {
        var left = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
        labels.forEach(function (label) {
            // The page moves on at zero, so the label never reads "0 s".
            label.textContent = Math.max(left, 1);
        });
        if (line) {
            track.style.setProperty(
                "--psynet-time-left", Math.min(1, (deadline - Date.now()) / 1000 / config.seconds)
            );
            line.hidden = left === 0 || Boolean(
                submitting() || psynet.timelineHold || (psynet.waiting && psynet.waiting.released)
            );
        }
        if (left > 0) timer = window.setTimeout(tick, 250);
        else submit();
    }

    tick();
    return function () {
        stopped = true;
        window.clearTimeout(timer);
        if (line) line.remove();
    };
}
