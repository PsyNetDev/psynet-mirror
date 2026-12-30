// Every trial shares this page. A trial is a blank gap, a fixation cross, then
// the arrows until the participant responds or the deadline passes. The
// trial's time_taken runs from the frame that shows the arrows to the key
// press or tap, using the timestamps the browser gives both.

// Points right; the "left" class mirrors it.
const ARROW =
    '<svg viewBox="0 0 60 48" aria-hidden="true">' +
    '<path d="M4 17h28V6q0-5 4-2l21 17q3 3 0 6L36 44q-4 3-4-2V31H4q-3 0-3-3v-8q0-3 3-3z"/></svg>';

// Drawn before the trial needs them, so that showing one takes a single step.
function drawArrows(arrows) {
    return [...arrows].map((arrow) => {
        const picture = document.createElement("span");
        // The text is for screen readers.
        picture.innerHTML = `${ARROW}<span class="visually-hidden">${arrow}</span>`;
        picture.className = arrow === "←" ? "left" : "right";
        return picture;
    });
}

function drawFixation() {
    const cross = document.createElement("span");
    cross.className = "flanker-fixation";
    return cross;
}

export function activate({psynet, root}) {
    const {timings} = psynet.pageConfig.flanker;
    const stimulus = root.querySelector("#flanker-stimulus");
    const buttons = root.querySelectorAll("button[data-response]");
    const keys = {KeyF: "left", KeyJ: "right"};
    let response = null;
    let blankUntil = 0;
    let timers = [];
    let frame = null;

    function clear() {
        timers.forEach(clearTimeout);
        timers = [];
        cancelAnimationFrame(frame);
    }

    function respond(answer, at) {
        if (response === null) return;
        const handle = response;
        response = null;
        clear();
        stimulus.replaceChildren();
        blankUntil = performance.now() + timings.blank_ms;
        // Answering can call update() with the next trial straight away.
        handle.answer(answer, {at});
    }

    function keydown(event) {
        if (event.repeat || !(event.code in keys)) return;
        event.preventDefault();
        respond(keys[event.code], event.timeStamp);
    }

    function pointerdown(event) {
        // Also keeps the button from taking focus and looking selected.
        event.preventDefault();
        respond(event.currentTarget.dataset.response, event.timeStamp);
    }

    document.addEventListener("keydown", keydown);
    buttons.forEach((button) => button.addEventListener("pointerdown", pointerdown));
    return {
        update({contents, response: handle}) {
            clear();
            response = null;
            stimulus.replaceChildren();
            const arrows = drawArrows(contents.arrows);
            const blank = Math.max(0, blankUntil - performance.now());
            timers.push(setTimeout(() => {
                stimulus.replaceChildren(drawFixation());
                timers.push(setTimeout(() => {
                    // The callback runs at the start of the frame that paints
                    // the arrows, and receives that frame's time.
                    frame = requestAnimationFrame((shownAt) => {
                        stimulus.replaceChildren(...arrows);
                        response = handle;
                        handle.startClock(shownAt);
                        timers.push(setTimeout(
                            () => respond("timeout"),
                            timings.deadline_ms,
                        ));
                    });
                }, timings.fixation_ms));
            }, blank));
        },
        cleanup() {
            clear();
            document.removeEventListener("keydown", keydown);
            buttons.forEach((button) => button.removeEventListener("pointerdown", pointerdown));
        },
    };
}
