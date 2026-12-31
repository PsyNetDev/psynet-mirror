// Graph chain dashboard page: draws one population of a graph chain trial
// maker's network at a chosen generation from the data of
// psynet/dashboard/graph_chain.py.
(function () {
    "use strict";

    const STATUS = {
        future: { label: "Not reached yet", color: "#e9ecef", text: "#495057" },
        not_started: { label: "Added, not started", color: "#ffd8a8", text: "#212529" },
        collecting: { label: "Collecting trials", color: "#0d6efd", text: "#fff" },
        processing: { label: "Processing", color: "#6f42c1", text: "#fff" },
        waiting: { label: "Waiting to grow", color: "#fd7e14", text: "#fff" },
        complete: { label: "Complete", color: "#198754", text: "#fff" },
        final: { label: "Final node (no trials)", color: "#6c757d", text: "#fff" },
        failed: { label: "Failed", color: "#dc3545", text: "#fff" },
        ended: { label: "Ended early (group closed)", color: "#343a40", text: "#fff" },
    };
    const REFRESH_MS = 5000;
    // Without a limit, one unanswered request would stop all later refreshes.
    const REFRESH_TIMEOUT_MS = 30000;
    const FINAL_TEXT = "The chains end here: the remaining vertices have final nodes, which take no trials.";

    const config = window.graphChainDashboard;
    const slider = document.getElementById("graph-chain-generation");
    const liveSwitch = document.getElementById("graph-chain-live");
    const populationSelect = document.getElementById("graph-chain-population");
    const EMPTY_POPULATION = { vertices: [], edges: [], nodes: [], planned_generations: [], max_generation: 0 };
    let payload = null;
    let populationNumber = null;
    let data = null;
    let nodeIndex = new Map();
    let failedChains = new Set();
    let generation = 0;
    let selectedVertex = null;
    let cy = null;

    function escapeHtml(value) {
        return String(value).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
    }

    function appliesAt(item, g) {
        return item.first_generation <= g && (item.last_generation === null || g <= item.last_generation);
    }

    // An edge stops being used at g, unless one of its vertices left the
    // network, which already says so.
    function edgeRemovedAt(edge, g) {
        const vertex = (id) => data.vertices.find((v) => v.id === id);
        return edge.last_generation === g - 1 && appliesAt(vertex(edge.origin), g) && appliesAt(vertex(edge.target), g);
    }

    function nodeAt(vertexId, g) {
        return nodeIndex.get(`${vertexId}:${g}`) || null;
    }

    function statusAt(vertex, g) {
        const node = nodeAt(vertex.id, g);
        if (node) return node.status;
        return failedChains.has(vertex.id) ? "failed" : "future";
    }

    function latestActiveGeneration() {
        const active = data.nodes.filter((n) => ["collecting", "processing", "waiting", "not_started"].includes(n.status));
        if (active.length === 0) {
            return data.max_generation;
        }
        return Math.max(...active.map((n) => n.generation));
    }

    function progress(node) {
        if (!node || node.target_n_trials === null || node.status === "final") {
            return "";
        }
        const pending = node.n_pending_trials ? ` +${node.n_pending_trials}` : "";
        return `${node.n_completed_trials}/${node.target_n_trials}${pending}`;
    }

    function populationName(population) {
        const group = population.sync_group_id === null ? "" : ` (group ${population.sync_group_id})`;
        const label = population.label ? `: ${population.label}` : "";
        return `Population ${population.number}${label}${group}`;
    }

    function renderPopulationSelect() {
        const populations = payload.populations;
        populationSelect.closest("div").hidden = populations.length < 2;
        const options = populationSelect.options;
        if (options.length !== populations.length || populations.some((p, i) =>
            options[i].value !== String(p.number) || options[i].textContent !== populationName(p))) {
            populationSelect.replaceChildren(...populations.map((p) => new Option(populationName(p), p.number)));
        }
        populationSelect.value = populationNumber;
    }

    function setData(newPayload) {
        payload = newPayload;
        const populations = payload.populations;
        if (!populations.some((p) => p.number === populationNumber)) {
            populationNumber = populations.length ? populations[0].number : null;
        }
        renderPopulationSelect();
        const population = populations.find((p) => p.number === populationNumber) || EMPTY_POPULATION;
        // A vertex and its edges can arrive in separate reads during growth.
        // Cytoscape rejects the whole update if an endpoint is missing.
        const vertexIds = new Set(population.vertices.map((v) => v.id));
        data = {
            ...population,
            edges: population.edges.filter((e) => vertexIds.has(e.origin) && vertexIds.has(e.target)),
            plans_generations: payload.plans_generations,
            waits_for_previous_generation: payload.waits_for_previous_generation,
            n_generations: payload.n_generations,
            counts_groups: payload.counts_groups,
        };
        nodeIndex = new Map(data.nodes.map((n) => [`${n.vertex_id}:${n.generation}`, n]));
        failedChains = new Set(data.nodes.filter((n) => n.network_failed).map((n) => n.vertex_id));
        slider.max = data.max_generation;
        if (liveSwitch.checked) {
            generation = latestActiveGeneration();
        }
        generation = Math.min(generation, data.max_generation);
        slider.value = generation;
        syncElements();
        render();
    }

    function edgeId(edge) {
        return `e${edge.origin}-${edge.target}-${edge.first_generation}`;
    }

    let manualViewport = false;

    function syncElements() {
        // Positions are computed over every vertex and edge of every
        // generation, so moving through generations doesn't move vertices.
        const edgeIds = new Set(data.edges.map(edgeId));
        cy.edges().filter((edge) => !edgeIds.has(edge.id())).remove();
        const missing = [];
        data.vertices.forEach((vertex) => {
            if (cy.getElementById(`v${vertex.id}`).empty()) {
                missing.push({
                    group: "nodes",
                    data: {
                        id: `v${vertex.id}`,
                        vertex: vertex.id,
                        label: "",
                        color: STATUS.future.color,
                        textColor: STATUS.future.text,
                    },
                });
            }
        });
        data.edges.forEach((edge) => {
            if (cy.getElementById(edgeId(edge)).empty()) {
                missing.push({
                    group: "edges",
                    data: { id: edgeId(edge), source: `v${edge.origin}`, target: `v${edge.target}` },
                });
            }
        });
        if (missing.length > 0) {
            const firstLayout = cy.elements().empty();
            cy.add(missing);
            if (firstLayout) {
                manualViewport = false;
                bestRandomLayout();
            } else {
                // Keep the whole network visible until the user pans or zooms.
                cy.layout({ ...LAYOUT, animate: false, randomize: false, fit: !manualViewport }).run();
            }
        }
    }

    const LAYOUT = {
        name: "cose",
        fit: true,
        padding: 30,
        numIter: 2500,
        idealEdgeLength: () => 110,
        nodeRepulsion: () => 20000,
        nodeOverlap: 40,
    };
    const LAYOUT_ATTEMPTS = 8;

    function bestRandomLayout() {
        // The force-directed layout starts from random positions, so keep the
        // attempt with the fewest edge crossings.
        let best = null;
        if (cy.nodes().length > 100) {
            cy.layout({ ...LAYOUT, animate: false, randomize: true }).run();
            cy.fit(undefined, LAYOUT.padding);
            return;
        }
        for (let attempt = 0; attempt < LAYOUT_ATTEMPTS; attempt++) {
            cy.layout({ ...LAYOUT, animate: false, randomize: true }).run();
            const n = countCrossings();
            if (best === null || n < best.crossings) {
                best = { crossings: n, positions: Object.fromEntries(cy.nodes().map((v) => [v.id(), { ...v.position() }])) };
            }
            if (n === 0) {
                break;
            }
        }
        cy.nodes().positions((v) => best.positions[v.id()]);
        cy.fit(undefined, LAYOUT.padding);
    }

    function countCrossings() {
        const segments = new Map();
        cy.edges().forEach((edge) => {
            const [a, b] = [edge.source().id(), edge.target().id()].sort();
            segments.set(`${a}|${b}`, [a, b, edge.source().position(), edge.target().position()]);
        });
        const list = [...segments.values()];
        const side = (p, q, r) => Math.sign((q.x - p.x) * (r.y - p.y) - (q.y - p.y) * (r.x - p.x));
        let n = 0;
        for (let i = 0; i < list.length; i++) {
            for (let j = i + 1; j < list.length; j++) {
                const [a1, b1, p1, q1] = list[i];
                const [a2, b2, p2, q2] = list[j];
                if (a1 === a2 || a1 === b2 || b1 === a2 || b1 === b2) {
                    continue;
                }
                if (side(p1, q1, p2) !== side(p1, q1, q2) && side(p2, q2, p1) !== side(p2, q2, q1)) {
                    n++;
                }
            }
        }
        return n;
    }

    function render() {
        const g = generation;
        document.getElementById("graph-chain-generation-label").textContent = `${g} of ${data.max_generation}`;
        renderChange(g);

        cy.batch(() => {
            data.vertices.forEach((vertex) => {
                const element = cy.getElementById(`v${vertex.id}`);
                const node = nodeAt(vertex.id, g);
                const status = STATUS[statusAt(vertex, g)];
                element.data({
                    label: [vertex.id, progress(node)].filter((part) => part !== "").join("\n"),
                    color: status.color,
                    textColor: status.text,
                });
                element.toggleClass("absent", !appliesAt(vertex, g));
                element.toggleClass("added", g > 0 && vertex.first_generation === g);
                element.toggleClass("removed", vertex.last_generation === g);
                element.toggleClass("chosen", vertex.id === selectedVertex);
            });
            const shown = new Map();
            data.edges.forEach((edge) => {
                const element = cy.getElementById(edgeId(edge));
                const removed = edgeRemovedAt(edge, g);
                const added = g > 0 && edge.first_generation === g;
                const visible = appliesAt(edge, g) || removed;
                element.toggleClass("inactive", !visible);
                element.toggleClass("added", added);
                element.toggleClass("removed", removed);
                element.removeClass("both merged");
                if (visible) {
                    shown.set(`${edge.origin}:${edge.target}`, { edge, element, state: `${added}-${removed}` });
                }
            });
            // Draw a pair of opposite edges in the same state as one line
            // with an arrow at each end.
            shown.forEach((edge) => {
                const { origin, target } = edge.edge;
                const reverse = shown.get(`${target}:${origin}`);
                if (origin < target && reverse && reverse.state === edge.state) {
                    edge.element.addClass("both");
                    reverse.element.addClass("merged");
                }
            });
        });
        renderDetails();
        renderTable();
    }

    function renderChange(g) {
        const element = document.getElementById("graph-chain-change");
        if (populationNumber === null) {
            element.textContent = "No networks have been created yet.";
            return;
        }
        if (g === 0) {
            element.textContent = "The initial network.";
            return;
        }
        // Describe what the canvas highlights at this generation.
        const vertexIds = (list) => list.map((v) => v.id);
        const vertices = (ids) => `${ids.length === 1 ? "vertex" : "vertices"} ${ids.join(", ")}`;
        const edges = (list) => list.map((e) => `${e.origin}→${e.target}`).join(", ");
        const added = vertexIds(data.vertices.filter((v) => v.first_generation === g));
        const removed = vertexIds(data.vertices.filter((v) => v.last_generation === g));
        const addedEdges = data.edges.filter((e) => e.first_generation === g);
        const removedEdges = data.edges.filter((e) => edgeRemovedAt(e, g));
        // Edges out of an added vertex apply only once it has a node to send.
        const deferred = added.filter((v) => data.edges.some((e) => e.origin === v && e.first_generation === g + 1));
        const parts = [];
        if (added.length) parts.push(`added ${vertices(added)}`);
        if (deferred.length) parts.push(`edges out of ${vertices(deferred)} apply from generation ${g + 1}`);
        if (removed.length) parts.push(`removed ${vertices(removed)} (no more trials)`);
        if (addedEdges.length) parts.push(`added edges ${edges(addedEdges)}`);
        if (removedEdges.length) parts.push(`edges no longer used: ${edges(removedEdges)}`);
        // The final generation takes no trials, so it is never planned.
        const undecided = data.plans_generations && g < data.n_generations && !data.planned_generations.includes(g);
        if (parts.length) {
            element.textContent =
                `Changes at this generation: ${parts.join("; ")}.` +
                (undecided ? " plan_generation may add more when the generation is about to start." : "");
        } else if (undecided) {
            element.textContent =
                "The changes for this generation haven't been decided yet. plan_generation decides them when the generation is about to start.";
        } else if (isFinalGeneration(g)) {
            element.textContent = FINAL_TEXT;
        } else {
            element.textContent = "No changes at this generation.";
        }
    }

    function isFinalGeneration(g) {
        const vertices = data.vertices.filter((v) => appliesAt(v, g) && !failedChains.has(v.id));
        return vertices.length > 0 && vertices.every((v) => statusAt(v, g) === "final");
    }

    // A head waits to start the next generation; an added vertex that
    // hasn't started waits to start its own.
    function nextGeneration(node) {
        return node.status === "not_started" ? node.generation : node.generation + 1;
    }

    function vertexLink(vertexId, g) {
        return `<a href="#" class="graph-chain-goto" data-vertex="${escapeHtml(vertexId)}" data-generation="${escapeHtml(g)}">${escapeHtml(vertexId)}</a>`;
    }

    // A failed node that its chain will replace isn't what holds others up:
    // the earlier node the chain fell back to is.
    function latestNodeUpTo(vertexId, g) {
        let latest = null;
        data.nodes.forEach((n) => {
            if (n.vertex_id === vertexId && n.generation <= g && !(n.status === "failed" && !n.network_failed) && (latest === null || n.generation > latest.generation)) {
                latest = n;
            }
        });
        return latest;
    }

    // A stored output satisfies this generation, but a repeat can still
    // prevent its chain from reaching a later generation.
    function awaitingTrials(node, requiredGeneration) {
        return (node.generation < requiredGeneration || node.output === null)
            && (["collecting", "processing"].includes(node.status) || node.waiting_for?.repeats);
    }

    function blockerLabel(node) {
        return node.waiting_for?.repeats ? "repeat pending" : node.job || progress(node) || "not started";
    }

    // Follow waiting reasons back to nodes collecting or processing trials.
    function rootBlockers(node, seen = new Set()) {
        const roots = [];
        const g = nextGeneration(node) - 1;
        node.waiting_for.incoming.forEach((vertexId) => {
            const blocker = latestNodeUpTo(vertexId, g);
            if (blocker === null || seen.has(blocker)) {
                return;
            }
            seen.add(blocker);
            if (awaitingTrials(blocker, g)) {
                roots.push(blocker);
            } else if (blocker.waiting_for) {
                roots.push(...rootBlockers(blocker, seen));
            }
        });
        return roots;
    }

    function describeWaiting(node) {
        const next = nextGeneration(node);
        if (node.waiting_for.repeats) {
            const count = node.waiting_for.repeats;
            return `Waiting for ${count} repeat trial${count === 1 ? "" : "s"}. Repeats do not count toward the target.`;
        }
        if (node.waiting_for.newcomers) {
            const { members, needed } = node.waiting_for.newcomers;
            return `Waiting for newcomers: the group has ${members} of the ${needed} member${needed === 1 ? "" : "s"} it needs.`;
        }
        if (node.waiting_for.vacant) {
            return `Nobody holds this vertex in round ${next - 1}, so once the group finishes the round it passes on content_without_responses.`;
        }
        if (node.waiting_for.no_answer) {
            return `No usable answer. When the group finishes round ${next - 1}, this vertex passes on content_without_responses.`;
        }
        if (node.waiting_for.round) {
            return `Waiting for the rest of the group to finish round ${next - 1}.`;
        }
        const reasons = [];
        const incoming = node.waiting_for.incoming;
        if (incoming.length) {
            const links = incoming.map((v) => vertexLink(v, latestNodeUpTo(v, next - 1)?.generation ?? next - 1)).join(", ");
            const which = incoming.length === 1 ? `incoming vertex ${links} hasn't` : `incoming vertices ${links} haven't`;
            reasons.push(`${which} finished generation ${next - 1}`);
        }
        if (node.waiting_for.unscored) {
            reasons.push(`generation ${next - 1} hasn't been scored yet`);
        } else if (node.waiting_for.unplanned) {
            reasons.push(`generation ${next} hasn't been planned yet`);
        }
        const action = node.status === "not_started" ? "start" : "grow";
        let html = reasons.length
            ? `Waiting to ${action} because ${reasons.join(" and ")}.`
            : `About to ${action} into generation ${next}.`;
        const errorHint = " If this doesn't change, look for an error on the Monitor > Errors page.";
        const undecided = node.waiting_for.unplanned || node.waiting_for.unscored;
        if (undecided && data.waits_for_previous_generation) {
            const missing = new Set(data.unfinished_vertices[next - 1]);
            const unfinished = data.nodes.filter(
                (n) => missing.has(n.vertex_id) && !incoming.includes(n.vertex_id)
                    && n.generation < next && (n.status === "not_started" || awaitingTrials(n, next - 1)),
            );
            if (unfinished.length) {
                const held = unfinished.map((n) => `vertex ${vertexLink(n.vertex_id, n.generation)} (${escapeHtml(blockerLabel(n))})`);
                html += ` Generation ${next} waits for every vertex to finish generation ${next - 1}. Still unfinished: ${held.join(", ")}.`;
            } else if (!missing.size) {
                html += errorHint;
            }
        } else if (!incoming.length && (undecided || node.status === "not_started")) {
            html += errorHint;
        }
        const roots = rootBlockers(node);
        const direct = roots.every((n) => incoming.includes(n.vertex_id) && n.generation === next - 1);
        if (roots.length && !direct) {
            const held = roots.map((n) => `vertex ${vertexLink(n.vertex_id, n.generation)} at generation ${n.generation} (${escapeHtml(blockerLabel(n))})`);
            html += ` Waiting on ${held.join(", ")}.`;
        }
        return html;
    }

    function renderDetails() {
        const panel = document.getElementById("graph-chain-details");
        if (selectedVertex === null) {
            return;
        }
        const vertex = data.vertices.find((v) => v.id === selectedVertex);
        const node = nodeAt(selectedVertex, generation);
        const inNetwork = vertex && appliesAt(vertex, generation);
        const rows = [
            ["Vertex", selectedVertex],
            ["Generation", generation],
            ["Status", inNetwork ? STATUS[statusAt(vertex, generation)].label : "Not in the network"],
        ];
        if (node && node.holder !== null) {
            rows.push(["Held by", `participant ${node.holder}`]);
        }
        if (node && node.job) {
            rows.push(["Waiting for", node.job]);
        }
        if (node && node.target_n_trials !== null && node.status !== "final") {
            const unit = data.counts_groups ? "Group answers" : "Trials";
            rows.push([unit, `${node.n_completed_trials} of ${node.target_n_trials} done, ${node.n_pending_trials} in progress`]);
        }
        if (node && node.summary !== null) {
            rows.push(["Started with", node.summary]);
        }
        if (node && node.output !== null) {
            const source = node.output_without_responses ? " (no usable answer, so content_without_responses)" : "";
            rows.push(["Output", `${node.output}${source}`]);
        }
        if (vertex) {
            const until = vertex.last_generation === null ? " onwards" : ` to ${vertex.last_generation}`;
            rows.push(["In the network", `generation ${vertex.first_generation}${until}`]);
        }
        let html = '<table class="table table-sm">';
        rows.forEach(([key, value]) => {
            html += `<tr><th>${escapeHtml(key)}</th><td>${escapeHtml(value)}</td></tr>`;
        });
        html += "</table>";
        if (node && node.waiting_for) {
            html += `<p>${describeWaiting(node)}</p>`;
        }
        if (node && Number.isInteger(node.replaced_from_generation)) {
            const link = vertexLink(node.vertex_id, node.replaced_from_generation);
            html += `<p>This node failed and will be replaced. See vertex ${link} at generation ${node.replaced_from_generation} for what it is waiting for.</p>`;
        }
        if (node && node.trials.length) {
            html += '<h3 class="h6">Trials</h3><table class="table table-sm">';
            html += "<tr><th>Trial</th><th>Participant</th><th>Status</th><th>Started</th><th>Answer</th></tr>";
            node.trials.forEach((trial) => {
                const reason = trial.failed_reason || trial.job;
                const status = reason ? `${trial.status} (${reason})` : trial.status;
                const id = trial.is_repeat_trial ? `${trial.id} (repeat)` : trial.id;
                const cells = [id, trial.participant_id ?? "", status, ago(trial.seconds_since_start), trial.answer ?? ""];
                html += `<tr>${cells.map((c) => `<td>${escapeHtml(c)}</td>`).join("")}</tr>`;
            });
            html += "</table>";
        }
        panel.classList.remove("text-muted");
        panel.innerHTML = html;
    }

    function ago(seconds) {
        if (seconds < 60) return `${seconds} s ago`;
        if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
        return `${Math.floor(seconds / 3600)} h ago`;
    }

    // What a table cell says, so that states don't differ only by colour.
    function cellText(status, node) {
        switch (status) {
            case "complete":
                return "✓";
            case "collecting":
                return progress(node);
            case "processing":
                return "processing";
            case "waiting":
            case "not_started":
                return "waits";
            case "final":
                return "end";
            case "failed":
                return "failed";
            case "ended":
                return "ended";
            default:
                return "";
        }
    }

    function renderTable() {
        const table = document.getElementById("graph-chain-table");
        const generations = [...Array(data.max_generation + 1).keys()];
        let html = `<thead><tr><th rowspan="2">Vertex</th><th colspan="${generations.length}">Generation</th></tr><tr>`;
        generations.forEach((g) => {
            html += `<th class="${g === generation ? "current" : ""}">${g}</th>`;
        });
        html += "</tr></thead><tbody>";
        data.vertices.forEach((vertex) => {
            html += `<tr><th>${vertex.id}</th>`;
            generations.forEach((g) => {
                const classes = [];
                if (g === generation) classes.push("current");
                if (g === generation && vertex.id === selectedVertex) classes.push("selected");
                if (!appliesAt(vertex, g)) {
                    classes.push("outside");
                    html += `<td class="${classes.join(" ")}" title="Not in the network">·</td>`;
                    return;
                }
                const key = statusAt(vertex, g);
                const status = STATUS[key];
                html +=
                    `<td class="${classes.join(" ")}" data-vertex="${vertex.id}" data-generation="${g}"` +
                    ` title="${escapeHtml(status.label)}" style="background:${status.color};color:${status.text}">` +
                    `${escapeHtml(cellText(key, nodeAt(vertex.id, g)))}</td>`;
            });
            html += "</tr>";
        });
        table.innerHTML = html + "</tbody>";
    }

    function setGeneration(g, fromUser) {
        if (fromUser) {
            liveSwitch.checked = false;
        }
        generation = g;
        slider.value = g;
        render();
    }

    let refreshing = false;

    async function refresh() {
        if (document.hidden || refreshing) {
            return;
        }
        refreshing = true;
        const status = document.getElementById("graph-chain-refresh-status");
        try {
            // fetch refuses URLs carrying credentials, as in http://user:pass@host/.
            const url = new URL(config.dataUrl, window.location.origin);
            const response = await fetch(url, { credentials: "same-origin", signal: AbortSignal.timeout(REFRESH_TIMEOUT_MS) });
            // An expired login redirects to the login page instead of returning JSON.
            if (!response.ok || !(response.headers.get("content-type") || "").includes("application/json")) {
                throw new Error(`HTTP ${response.status} ${response.url}`);
            }
            setData(await response.json());
            status.textContent = `Updated ${new Date().toLocaleTimeString()}`;
            status.classList.remove("text-danger");
        } catch (error) {
            console.warn("Could not refresh the graph chain dashboard.", error);
            status.textContent = "Refresh failed: reload the page or log in again. Showing older data.";
            status.classList.add("text-danger");
        } finally {
            refreshing = false;
        }
    }

    function renderLegend() {
        document.getElementById("graph-chain-legend").innerHTML = Object.values(STATUS)
            .map((s) => `<span><span class="graph-chain-swatch" style="background:${s.color}"></span>${escapeHtml(s.label)}</span>`)
            .join("") +
            '<span><span class="graph-chain-swatch" style="border:3px solid #20c997"></span>Added at this generation</span>' +
            '<span><span class="graph-chain-swatch" style="border:3px dashed #dc3545"></span>Removed: takes no trials (vertex) or no longer used (edge) from this generation</span>';
    }

    cy = cytoscape({
        container: document.getElementById("graph-chain-canvas"),
        autoungrabify: false,
        // Stops a small graph being blown up to fill the canvas.
        maxZoom: 1.3,
        boxSelectionEnabled: false,
        style: [
            {
                selector: "node",
                style: {
                    "background-color": "data(color)",
                    label: "data(label)",
                    color: "data(textColor)",
                    "text-valign": "center",
                    "text-halign": "center",
                    "text-wrap": "wrap",
                    "font-size": 13,
                    width: 48,
                    height: 48,
                },
            },
            { selector: "node.absent", style: { opacity: 0.12 } },
            { selector: "node.added", style: { "border-width": 4, "border-color": "#20c997" } },
            { selector: "node.removed", style: { "border-width": 4, "border-color": "#dc3545", "border-style": "dashed" } },
            {
                selector: "node.chosen",
                style: { "overlay-opacity": 0.25, "overlay-color": "#212529", "overlay-padding": 5, "overlay-shape": "ellipse" },
            },
            {
                selector: "edge",
                style: {
                    width: 2,
                    "line-color": "#adb5bd",
                    "target-arrow-color": "#adb5bd",
                    "source-arrow-color": "#adb5bd",
                    "target-arrow-shape": "triangle",
                    "curve-style": "bezier",
                    "arrow-scale": 0.8,
                },
            },
            { selector: "edge.inactive, edge.merged", style: { display: "none" } },
            { selector: "edge.both", style: { "source-arrow-shape": "triangle", "curve-style": "straight" } },
            {
                selector: "edge.added",
                style: { "line-color": "#20c997", "target-arrow-color": "#20c997", "source-arrow-color": "#20c997", width: 3 },
            },
            {
                selector: "edge.removed",
                style: {
                    "line-color": "#dc3545",
                    "target-arrow-color": "#dc3545",
                    "source-arrow-color": "#dc3545",
                    "line-style": "dashed",
                    opacity: 0.6,
                },
            },
        ],
    });

    cy.on("dragpan scrollzoom pinchzoom", () => {
        manualViewport = true;
    });
    cy.on("resize", () => {
        if (!manualViewport && cy.nodes().length) {
            cy.fit(undefined, LAYOUT.padding);
        }
    });
    cy.on("tap", "node", (event) => {
        selectedVertex = event.target.data("vertex");
        render();
    });
    slider.addEventListener("input", () => setGeneration(Number(slider.value), true));
    liveSwitch.addEventListener("change", refresh);
    populationSelect.addEventListener("change", () => {
        populationNumber = Number(populationSelect.value);
        selectedVertex = null;
        cy.elements().remove();
        document.getElementById("graph-chain-details").innerHTML =
            "Click a vertex, or a cell of the table below, to see its node and trials.";
        document.getElementById("graph-chain-details").classList.add("text-muted");
        setData(payload);
    });
    document.getElementById("graph-chain-details").addEventListener("click", (event) => {
        const link = event.target.closest("a.graph-chain-goto");
        if (link) {
            event.preventDefault();
            selectedVertex = Number(link.dataset.vertex);
            setGeneration(Number(link.dataset.generation), true);
        }
    });
    document.getElementById("graph-chain-table").addEventListener("click", (event) => {
        const cell = event.target.closest("td[data-vertex]");
        if (cell) {
            selectedVertex = Number(cell.dataset.vertex);
            setGeneration(Number(cell.dataset.generation), true);
        }
    });

    renderLegend();
    setData(config.data);
    document.getElementById("graph-chain-refresh-status").textContent = `Loaded ${new Date().toLocaleTimeString()}`;
    setInterval(refresh, REFRESH_MS);
})();
