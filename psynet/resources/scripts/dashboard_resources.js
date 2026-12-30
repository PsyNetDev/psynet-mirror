/*
 * Draws the dashboard's Resources page (templates/dashboard_resources.html).
 *
 * Each measure has its own plot, because their units differ. The plots share
 * the time axis: pointing at one shows the values of that time in all of them,
 * and dragging across one zooms all of them. The page asks for newer data once
 * a minute, which is how often the experiment records its status.
 */
(function () {
    "use strict";

    const MINUTE = 60 * 1000;
    const MARGIN = { top: 10, right: 6, bottom: 22, left: 50 };
    const HEIGHT = 150;

    const percent = (value) => `${value > 0 && value < 10 ? value.toFixed(1) : Math.round(value)}%`;
    const whole = d3.format(",");
    const duration = (seconds) => (seconds < 1 ? `${Math.round(seconds * 1000)} ms` : `${seconds.toFixed(1)} s`);
    const MEASURES = {
        cpu: { format: percent, domain: [0, 100] },
        memory: { format: percent, domain: [0, 100] },
        disk: { format: percent, domain: [0, 100], lowIsBad: true },
        participants: { format: whole, isCount: true },
        requests: { format: whole, isCount: true },
        response_time: { format: duration }
    };

    const byId = (id) => document.getElementById(id);
    const data = window.resourceData;
    const limits = window.resourceLimits;
    const plots = Array.from(document.querySelectorAll(".resource-plot"), (section) => ({
        section, name: section.dataset.measure, ...MEASURES[section.dataset.measure]
    }));
    let zoomed = null; // the times chosen by dragging, if any
    let isBehind = false; // whether there are values that the plots do not show yet

    // ---------------------------------------------------------------- Time

    function clock(time, withSeconds = false) {
        const date = new Date(time);
        const today = date.toDateString() === new Date().toDateString();
        return date.toLocaleString([], {
            ...(today ? {} : { month: "short", day: "numeric" }),
            hour: "2-digit", minute: "2-digit", hourCycle: "h23", ...(withSeconds ? { second: "2-digit" } : {})
        });
    }

    /** The times that the plots cover. */
    function shownTimes() {
        if (zoomed) return zoomed;
        const newest = data.time[data.time.length - 1];
        const minutes = Number(document.querySelector("#time-range :checked").value);
        // At least a few minutes, so that the first values do not fill the plot.
        const start = Math.max(newest - minutes * MINUTE, data.time[0]);
        return [Math.min(start, newest - 5 * MINUTE), newest];
    }

    // ------------------------------------------------------------- Drawing

    /**
     * The points of a plot. A gap in the recording or a missing value gives a
     * point without a value, which interrupts the line. If there are more
     * points than pixels, each pixel shows its most critical value.
     */
    function pointsOf(plot, indices, x) {
        const values = data[plot.name];
        const worse = plot.lowIsBad ? Math.min : Math.max;
        const points = [];
        indices.forEach((index, i) => {
            const time = data.time[index];
            const previous = data.time[indices[i - 1]];
            if (time - previous > 3 * MINUTE) points.push({ x: x(time), value: null });
            const last = points[points.length - 1];
            if (last && last.value != null && values[index] != null && x(time) - last.x < 1) {
                last.value = worse(last.value, values[index]);
            } else {
                points.push({ x: x(time), value: values[index] });
            }
        });
        return points;
    }

    function timeFormat([start, end]) {
        return d3.timeFormat(end - start > 20 * 60 * MINUTE ? "%a %H:%M" : "%H:%M");
    }

    function drawPlot(plot, times, indices) {
        const element = plot.section.querySelector("svg");
        const width = element.clientWidth;
        const x = d3.scaleTime().domain(times).range([MARGIN.left, width - MARGIN.right]);
        const y = d3.scaleLinear().range([HEIGHT - MARGIN.bottom, MARGIN.top]);
        const points = pointsOf(plot, indices, x);
        if (plot.domain) y.domain(plot.domain);
        else y.domain([0, d3.max(points, (point) => point.value) || (plot.isCount ? 4 : 0.1)]).nice(3);

        const svg = d3.select(element).attr("height", HEIGHT);
        svg.selectAll("*").remove();

        const ticks = (plot.domain ? [0, 50, 100] : y.ticks(3)).filter((tick) => !plot.isCount || Number.isInteger(tick));
        const grid = svg.append("g").attr("class", "resource-grid-lines");
        ticks.forEach((tick) => {
            const height = Math.round(y(tick)) + 0.5;
            grid.append("line").attr("x1", MARGIN.left).attr("x2", width - MARGIN.right).attr("y1", height).attr("y2", height);
            grid.append("text").attr("x", MARGIN.left - 8).attr("y", height).attr("dy", "0.32em").attr("text-anchor", "end").text(plot.format(tick));
        });
        const format = timeFormat(times);
        const timeTicks = x.ticks(Math.max(2, Math.floor(width / 90)));
        timeTicks.forEach((tick) => {
            const label = grid.append("text").attr("x", x(tick)).attr("y", HEIGHT - 4).attr("text-anchor", "middle").text(format(tick));
            const half = label.node().getComputedTextLength() / 2;
            if (x(tick) - half < MARGIN.left - 6 || x(tick) + half > width) label.remove();
        });

        const defined = (point) => point.value != null;
        const line = d3.line().defined(defined).x((point) => point.x).y((point) => y(point.value));
        const area = d3.area().defined(defined).x((point) => point.x).y0(y(y.domain()[0])).y1((point) => y(point.value));
        svg.append("path").attr("class", "resource-area").attr("d", area(points));
        svg.append("path").attr("class", "resource-line").attr("d", line(points));
        // A value between two gaps has no line.
        points.filter((point, i) => defined(point)
            && points[i - 1]?.value == null && points[i + 1]?.value == null)
            .forEach((point) => svg.append("circle").attr("class", "resource-dot").attr("cx", point.x).attr("cy", y(point.value)).attr("r", 3));

        const warning = !plot.lowIsBad && limits[plot.name]?.warning;
        if (warning) {
            svg.append("line").attr("class", "resource-limit")
                .attr("x1", MARGIN.left).attr("x2", width - MARGIN.right).attr("y1", y(warning)).attr("y2", y(warning));
        }

        plot.selection = svg.append("rect").attr("class", "resource-selection").attr("y", MARGIN.top)
            .attr("height", HEIGHT - MARGIN.top - MARGIN.bottom).attr("visibility", "hidden");
        plot.cursor = svg.append("line").attr("class", "resource-cursor").attr("y1", MARGIN.top)
            .attr("y2", HEIGHT - MARGIN.bottom).attr("visibility", "hidden");
        plot.dot = svg.append("circle").attr("class", "resource-dot").attr("r", 4).attr("visibility", "hidden");
        Object.assign(plot, { x, y });
    }

    function shownIndices([start, end]) {
        return d3.range(d3.bisectLeft(data.time, start), d3.bisectRight(data.time, end));
    }

    function draw() {
        const hasData = data.time.length > 0;
        byId("resource-monitor").hidden = !hasData;
        isBehind = false;
        showStatus();
        if (!hasData) return;
        const times = shownTimes();
        const indices = shownIndices(times);
        plots.forEach((plot) => {
            drawPlot(plot, times, indices);
            const values = indices.map((i) => data[plot.name][i]).filter((value) => value != null);
            const extreme = plot.lowIsBad ? d3.min(values) : d3.max(values);
            const warning = limits[plot.name]?.warning;
            plot.section.querySelector(".resource-note").textContent = [
                values.length ? `${plot.lowIsBad ? "Lowest" : "Highest"} ${plot.format(extreme)}` : "No values at this time",
                warning && `warns ${plot.lowIsBad ? "below" : "above"} ${plot.format(warning)}`
            ].filter(Boolean).join(" · ");
        });
        byId("time-shown").textContent = `${clock(times[0])} – ${clock(times[1])}`;
        pointAt(null);
        fillTable();
    }

    // -------------------------------------------------------------- Values

    /** Shows the values of one row in all plots, or the newest ones. */
    function pointAt(index) {
        const shown = index ?? shownIndices(shownTimes()).pop();
        plots.forEach((plot) => {
            const value = data[plot.name][shown];
            const strong = plot.section.querySelector(".resource-value strong");
            strong.textContent = value == null ? "–" : plot.format(value);
            showWarning(plot, value);
            const pointing = index != null;
            const x = plot.x(data.time[shown]);
            plot.cursor.attr("visibility", pointing ? "visible" : "hidden").attr("x1", x).attr("x2", x);
            plot.dot.attr("visibility", pointing && value != null ? "visible" : "hidden").attr("cx", x);
            if (value != null) plot.dot.attr("cy", plot.y(value));
        });
        plots.current = index;
        document.querySelector(".resource-hint").textContent = index == null
            ? "Drag across a plot to zoom in."
            : `Values at ${clock(data.time[index])}`;
    }

    function showWarning(plot, value) {
        const label = plot.section.querySelector(".resource-warning");
        const limit = limits[plot.name];
        const beyond = (bound) => value != null && (plot.lowIsBad ? value < bound : value > bound);
        const level = limit && ["danger", "warning"].find((name) => beyond(limit[name]));
        label.hidden = !level;
        plot.section.dataset.level = level || "";
        if (level) label.textContent = plot.lowIsBad ? "Almost full" : `Above ${Math.round(limit[level])}%`;
    }

    function fillTable() {
        const table = byId("resource-table");
        if (!table.open) return;
        const body = table.querySelector("tbody");
        body.replaceChildren(...shownIndices(shownTimes()).reverse().map((index) => {
            const row = document.createElement("tr");
            row.insertCell().textContent = clock(data.time[index]);
            plots.forEach((plot) => {
                const value = data[plot.name][index];
                row.insertCell().textContent = value == null ? "–" : plot.format(value);
            });
            return row;
        }));
    }

    function showStatus() {
        const status = byId("resource-status");
        const newest = data.time[data.time.length - 1];
        const late = newest != null && Date.now() - newest > 4 * MINUTE;
        status.classList.toggle("resource-late", late);
        if (newest == null) status.textContent = "The first values arrive about a minute after the launch.";
        else if (late) status.textContent = `Nothing was recorded since ${clock(newest)}. The experiment may have stopped.`;
        else status.textContent = `Recorded every minute, last at ${clock(newest, true)}.`;
    }

    // ------------------------------------------------------------- Pointer

    function stopPointing() {
        if (isBehind) draw();
        else pointAt(null);
    }

    function nearestIndex(time) {
        const indices = shownIndices(shownTimes());
        if (!indices.length) return null;
        return indices.reduce((best, i) =>
            Math.abs(data.time[i] - time) < Math.abs(data.time[best] - time) ? i : best);
    }

    plots.forEach((plot) => {
        const svg = plot.section.querySelector("svg");
        let dragStart = null;
        const pointerX = (event) => Math.min(
            svg.clientWidth - MARGIN.right,
            Math.max(MARGIN.left, event.clientX - svg.getBoundingClientRect().left)
        );
        const select = (from, to) => plots.forEach(({ selection }) => selection
            .attr("visibility", "visible").attr("x", Math.min(from, to)).attr("width", Math.abs(to - from)));

        // Focus is for the arrow keys, and dragging must not select text.
        svg.addEventListener("mousedown", (event) => event.preventDefault());
        svg.addEventListener("pointerdown", (event) => {
            if (event.button !== 0) return;
            dragStart = pointerX(event);
            svg.setPointerCapture(event.pointerId);
        });
        svg.addEventListener("pointermove", (event) => {
            const x = pointerX(event);
            pointAt(nearestIndex(+plot.x.invert(x)));
            if (dragStart != null) select(dragStart, x);
        });
        svg.addEventListener("pointerup", (event) => {
            const x = pointerX(event);
            const [from, to] = [Math.min(dragStart, x), Math.max(dragStart, x)].map((edge) => +plot.x.invert(edge));
            const dragged = dragStart != null && Math.abs(x - dragStart) > 8 && shownIndices([from, to]).length > 1;
            dragStart = null;
            if (dragged) {
                zoomed = [from, to];
                // The buttons then lead back to the newest values.
                document.querySelectorAll("#time-range input").forEach((input) => { input.checked = false; });
                draw();
            } else {
                plots.forEach(({ selection }) => selection.attr("visibility", "hidden"));
            }
        });
        const cancel = () => {
            dragStart = null;
            plots.forEach(({ selection }) => selection.attr("visibility", "hidden"));
            stopPointing();
        };
        svg.addEventListener("pointercancel", cancel);
        svg.addEventListener("pointerleave", () => { if (dragStart == null) stopPointing(); });
        svg.addEventListener("blur", stopPointing);
        svg.addEventListener("keydown", (event) => {
            const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
            if (!step) return;
            event.preventDefault();
            const indices = shownIndices(shownTimes());
            const [first, last] = [indices[0], indices[indices.length - 1]];
            pointAt(Math.min(last, Math.max(first, (plots.current ?? last + 1) + step)));
        });
    });

    byId("time-range").addEventListener("change", () => { zoomed = null; draw(); });
    byId("resource-table").addEventListener("toggle", fillTable);
    new ResizeObserver(() => { if (data.time.length) draw(); }).observe(byId("resource-monitor"));

    // ------------------------------------------------------------- Updates

    async function update() {
        const newest = data.time[data.time.length - 1] ?? 0;
        try {
            const response = await fetch(`${window.location.pathname}?since=${newest}`);
            if (!response.ok) throw new Error(response.statusText);
            const newer = await response.json();
            Object.keys(data).forEach((name) => data[name].push(...newer[name]));
            isBehind ||= newer.time.length > 0;
            // Leave the plots alone while someone is reading a value off them.
            if (isBehind && plots.current == null) draw();
        } catch (error) {
            console.warn("The dashboard could not load newer values:", error);
        }
        showStatus();
        // Not an interval: a slow answer must not be asked for twice.
        setTimeout(update, 30 * 1000);
    }

    draw();
    setTimeout(update, 30 * 1000);
})();
