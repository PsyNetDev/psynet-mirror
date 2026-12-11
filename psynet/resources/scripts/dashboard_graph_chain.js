// Graph chain dashboard page: draws a graph chain trial maker's network at a
// chosen generation from the data of psynet/dashboard/graph_chain.py.
(function () {
    "use strict";

    const STATUS = {
        future: { label: "Not reached yet", color: "#e9ecef", text: "#495057" },
        not_started: { label: "Added, not started", color: "#ced4da", text: "#212529" },
        collecting: { label: "Collecting trials", color: "#0d6efd", text: "#fff" },
        waiting: { label: "Waiting to grow", color: "#fd7e14", text: "#fff" },
        complete: { label: "Complete", color: "#198754", text: "#fff" },
        final: { label: "Final node (no trials)", color: "#6c757d", text: "#fff" },
        failed: { label: "Failed", color: "#dc3545", text: "#fff" },
    };
    const REFRESH_MS = 5000;

    const config = window.graphChainDashboard;
    const slider = document.getElementById("graph-chain-generation");
    const liveSwitch = document.getElementById("graph-chain-live");
    let data = null;
    let nodeIndex = new Map();
    let generation = 0;
    let selectedVertex = null;
    let cy = null;

    function escapeHtml(value) {
        return String(value).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
    }

    function appliesAt(item, g) {
        return item.first_generation <= g && (item.last_generation === null || g <= item.last_generation);
    }

    function nodeAt(vertexId, g) {
        return nodeIndex.get(`${vertexId}:${g}`) || null;
    }

    function statusAt(vertex, g) {
        const node = nodeAt(vertex.id, g);
        return node ? node.status : "future";
    }

    function latestActiveGeneration() {
        const active = data.nodes.filter((n) => ["collecting", "waiting", "not_started"].includes(n.status));
        if (active.length === 0) {
            return data.max_generation;
        }
        return Math.max(...active.map((n) => n.generation));
    }

    function progress(node) {
        if (!node || node.target_n_trials === null || node.status === "final") {
            return "";
        }
        return `${node.n_completed_trials}/${node.target_n_trials}`;
    }

    function setData(newData) {
        data = newData;
        nodeIndex = new Map(data.nodes.map((n) => [`${n.vertex_id}:${n.generation}`, n]));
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

    function syncElements() {
        // Positions are computed over every vertex and edge of every
        // generation, so moving through generations doesn't move vertices.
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
            cy.layout({ name: "cose", animate: !firstLayout, randomize: false, fit: true, padding: 30 }).run();
        }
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
            data.edges.forEach((edge) => {
                const element = cy.getElementById(edgeId(edge));
                const removed = edge.last_generation === g - 1;
                element.toggleClass("inactive", !appliesAt(edge, g) && !removed);
                element.toggleClass("added", g > 0 && edge.first_generation === g);
                element.toggleClass("removed", removed);
            });
        });
        renderDetails();
        renderTable();
    }

    function renderChange(g) {
        const element = document.getElementById("graph-chain-change");
        if (g === 0) {
            element.textContent = "The initial network.";
            return;
        }
        const change = data.generations[g];
        if (change === undefined) {
            element.textContent = data.plans_generations
                ? "This generation hasn't been planned yet."
                : "The network is unchanged from the previous generation.";
            return;
        }
        const edges = (list) => list.map(([o, t]) => `${o}→${t}`).join(", ");
        const parts = [];
        if (change.add_vertices.length) parts.push(`added vertices ${change.add_vertices.join(", ")}`);
        if (change.remove_vertices.length) parts.push(`removed vertices ${change.remove_vertices.join(", ")}`);
        if (change.add_edges.length) parts.push(`added edges ${edges(change.add_edges)}`);
        if (change.remove_edges.length) parts.push(`removed edges ${edges(change.remove_edges)}`);
        element.textContent = parts.length ? `Planned change: ${parts.join("; ")}.` : "Planned with no change.";
    }

    function describeWaiting(waiting) {
        if (!waiting) {
            return "";
        }
        const reasons = [];
        if (waiting.incoming.length) {
            reasons.push(`incoming vertices ${waiting.incoming.join(", ")} haven't finished the previous generation`);
        }
        if (waiting.unplanned) {
            reasons.push("the next generation hasn't been planned yet");
        }
        return reasons.length ? `Waiting because ${reasons.join(" and ")}.` : "About to grow.";
    }

    function renderDetails() {
        const panel = document.getElementById("graph-chain-details");
        if (selectedVertex === null) {
            return;
        }
        const vertex = data.vertices.find((v) => v.id === selectedVertex);
        const node = nodeAt(selectedVertex, generation);
        const status = STATUS[vertex ? statusAt(vertex, generation) : "future"];
        const rows = [
            ["Vertex", selectedVertex],
            ["Generation", generation],
            ["Status", status.label],
        ];
        if (node && node.target_n_trials !== null) {
            rows.push(["Trials", `${node.n_completed_trials} of ${node.target_n_trials} done, ${node.n_pending_trials} in progress`]);
        }
        if (node && node.summary !== null) {
            rows.push(["Content", node.summary]);
        }
        if (vertex) {
            const until = vertex.last_generation === null ? " onwards" : ` to ${vertex.last_generation}`;
            rows.push(["Generations", `${vertex.first_generation}${until}`]);
        }
        let html = '<table class="table table-sm">';
        rows.forEach(([key, value]) => {
            html += `<tr><th>${escapeHtml(key)}</th><td>${escapeHtml(value)}</td></tr>`;
        });
        html += "</table>";
        if (node && node.waiting_for) {
            html += `<p>${escapeHtml(describeWaiting(node.waiting_for))}</p>`;
        }
        if (node && node.trials.length) {
            html += `<h3 class="h6">Trials of node ${node.id}</h3><table class="table table-sm">`;
            html += "<tr><th>Trial</th><th>Participant</th><th>Status</th><th>Answer</th></tr>";
            node.trials.forEach((trial) => {
                const cells = [trial.id, trial.participant_id, trial.status, trial.answer === null ? "" : trial.answer];
                html += `<tr>${cells.map((c) => `<td>${escapeHtml(c)}</td>`).join("")}</tr>`;
            });
            html += "</table>";
        }
        panel.classList.remove("text-muted");
        panel.innerHTML = html;
    }

    function renderTable() {
        const table = document.getElementById("graph-chain-table");
        const generations = [...Array(data.max_generation + 1).keys()];
        let html = "<thead><tr><th>Vertex</th>";
        generations.forEach((g) => {
            html += `<th class="${g === generation ? "current" : ""}">${g}</th>`;
        });
        html += "</tr></thead><tbody>";
        data.vertices.forEach((vertex) => {
            html += `<tr><th>${vertex.id}</th>`;
            generations.forEach((g) => {
                const classes = g === generation ? "current" : "";
                if (!appliesAt(vertex, g)) {
                    html += `<td class="${classes}"></td>`;
                    return;
                }
                const node = nodeAt(vertex.id, g);
                const status = STATUS[statusAt(vertex, g)];
                html += `<td class="${classes}" data-vertex="${vertex.id}" data-generation="${g}" title="${escapeHtml(status.label)}" style="background:${status.color};color:${status.text}">${escapeHtml(progress(node))}</td>`;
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

    async function refresh() {
        if (!liveSwitch.checked) {
            return;
        }
        const response = await fetch(config.dataUrl, { credentials: "same-origin" });
        if (response.ok) {
            setData(await response.json());
        }
    }

    function renderLegend() {
        document.getElementById("graph-chain-legend").innerHTML = Object.values(STATUS)
            .map((s) => `<span><span class="graph-chain-swatch" style="background:${s.color}"></span>${escapeHtml(s.label)}</span>`)
            .join("") +
            '<span><span class="graph-chain-swatch" style="border:3px solid #20c997"></span>Added at this generation</span>' +
            '<span><span class="graph-chain-swatch" style="border:3px dashed #dc3545"></span>Removed at this generation</span>';
    }

    cy = cytoscape({
        container: document.getElementById("graph-chain-canvas"),
        autoungrabify: false,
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
                    "font-size": 10,
                    width: 40,
                    height: 40,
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
                    "target-arrow-shape": "triangle",
                    "curve-style": "bezier",
                    "arrow-scale": 0.8,
                },
            },
            { selector: "edge.inactive", style: { display: "none" } },
            { selector: "edge.added", style: { "line-color": "#20c997", "target-arrow-color": "#20c997", width: 3 } },
            {
                selector: "edge.removed",
                style: { "line-color": "#dc3545", "target-arrow-color": "#dc3545", "line-style": "dashed", opacity: 0.6 },
            },
        ],
    });

    cy.on("tap", "node", (event) => {
        selectedVertex = event.target.data("vertex");
        render();
    });
    slider.addEventListener("input", () => setGeneration(Number(slider.value), true));
    liveSwitch.addEventListener("change", refresh);
    document.getElementById("graph-chain-table").addEventListener("click", (event) => {
        const cell = event.target.closest("td[data-vertex]");
        if (cell) {
            selectedVertex = Number(cell.dataset.vertex);
            setGeneration(Number(cell.dataset.generation), true);
        }
    });

    renderLegend();
    setData(config.data);
    setInterval(refresh, REFRESH_MS);
})();
