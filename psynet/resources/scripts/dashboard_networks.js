/*
 * Draws the dashboard's Networks page (templates/dashboard_monitor.html) with
 * vis.js. It replaces Dallinger's scripts/network-monitor.js.
 *
 * vis.js draws the shapes and handles zooming, dragging and clicking. This
 * script decides where everything goes: each network is a tile, its nodes run
 * down the tile's left side in the order in which they grew, and each trial has
 * a row to the right of its node. The dashed line between the two is level and
 * longer than its label, so that the participant's ID can always be read.
 * Tiles are placed in reading order, in the order in which they are sorted.
 *
 * The "Iterations" view answers another question: do the networks grow at the
 * same speed, and what changes from one iteration to the next? It is a table
 * with a row for each network and a column for each iteration, made of ordinary
 * HTML instead of vis.js.
 *
 * Both views mark networks that differ from others of their kind, see
 * "Anomalies" below.
 *
 * An experiment can change the options of vis.js by overriding
 * Experiment.node_visualization_options. If it sets "layout" or "physics",
 * vis.js places the shapes and there are no tiles.
 *
 * Text in the plot comes from the page's CSS variables, as do the colors, so
 * that it follows light and dark mode.
 */
(function () {
    "use strict";

    const { network_structure: structure, vis_options: visOptions } = window.templateGlobals();
    const byId = (id) => document.getElementById(id);
    const frame = document.querySelector(".network-frame");
    const canvas = byId("mynetwork");
    const details = byId("network-details");
    const table = byId("network-iterations");

    // Audits set this to false in their copies, which have no server to ask.
    const hasServer = true;

    // "Only networks and sources" leaves out what the comparison needs.
    const isPartial = new URLSearchParams(window.location.search).has("collapsed");

    // Participants take turns with these colors, which leave out red because it
    // means "failed". Neighbors differ also for color-blind readers. With more
    // participants than colors, the labels tell them apart.
    const PARTICIPANT_COLORS = {
        light: ["#257de0", "#f2a600", "#00b894", "#6a4ce2", "#ee7fac", "#008a17"],
        dark: ["#338ced", "#d28e05", "#00a888", "#9887ef", "#e24d8b", "#0aac23"]
    };

    const FONT = "Inter, system-ui, sans-serif";
    const ROW = 38; // from one trial to the next
    const PAD = 14; // inside a tile
    const HEAD = 56; // from the top of a tile to its first node
    const GAP = 12; // between tiles
    const LANE = 30; // between the columns of a wrapped chain or of many trials
    const TALL = 1300; // from this height on, a chain wraps
    const MANY = 12; // from this number on, a node's trials wrap
    const SHAPE = 1.6; // width to height of what wraps, like the frame's
    const INDENT = 22; // of the tiles below their role
    const BRANCH = 40; // from the middle of a node to where its trials' lines are level
    const LINE_END = 14; // of a trial's line that shows on each side of its label
    const MARGIN = 16; // around the tiles
    const CONTROLS = 40; // for the zoom buttons above an overview
    const MAX_SHAPES = 4000; // that vis.js draws at once
    const READABLE = 0.85; // the scale to zoom in to
    const LEGIBLE = 0.36; // below this scale, vis.js leaves out the labels

    // The table of the "Iterations" view, in pixels.
    const AXIS = 36; // height of the row with the iterations' numbers
    const GROUP = 46; // height of the heading of a group of networks
    const NODE = 50; // height of a node with its trials
    const NARROW = 112; // the narrowest column
    const WIDE = 420; // the widest column

    // What makes a network unusual.
    const PEERS = 4; // so many networks make a fair comparison
    const FLAGS = {
        slow: ["Slow growth",
            "At least a third behind the median of similar networks, and more than chance would usually explain"],
        nodes: ["Failed nodes", "At least two failed nodes, and a fifth of all nodes"],
        trials: ["Failed trials", "At least three failed trials, and a third of all trials"],
        left: ["Abandoned trials", "An open trial of someone who no longer takes part"]
    };

    // vis.js places the shapes if the experiment asks for it.
    const ownLayout = !("layout" in visOptions) && !("physics" in visOptions);

    let network = null;
    let fitAll = null;
    let records = new Map(); // what each shape and line of the plot stands for

    // ---------------------------------------------------------------- Data

    const participants = new Map(structure.participants.map((p) => [p.id, p]));

    function groupBy(records, key) {
        const groups = new Map();
        records.forEach((record) => {
            const value = record[key];
            if (!groups.has(value)) groups.set(value, []);
            groups.get(value).push(record);
        });
        return groups;
    }

    /** The largest value; Math.max(...list) fails for very long lists. */
    const largest = (list, value) => list.reduce((most, item) => Math.max(most, value(item)), 0);

    const nodesByNetwork = groupBy(structure.nodes, "network_id");
    const trialsByNode = groupBy(structure.infos, "origin_id");
    const vectorsByNetwork = groupBy(structure.vectors, "network_id");

    const trialsByNetwork = groupBy(structure.infos, "network_id");
    // For each network, what sorting, searching and drawing need again and again.
    const trialCounts = new Map();
    const searchTexts = new Map();
    const layouts = new Map();
    structure.networks.forEach((net) => {
        const trials = trialsByNetwork.get(net.id) || [];
        searchTexts.set(net, JSON.stringify(net).toLowerCase());
        trialCounts.set(net, {
            finished_trials: trials.filter((t) => !t.failed && t.complete).length,
            unfinished_trials: trials.filter((t) => !t.failed && !t.complete).length,
            failed_trials: trials.filter((t) => t.failed).length
        });
    });

    // ----------------------------------------------------------- Iterations

    /** For each network, the lists of its nodes at each position in the chain. */
    const iterations = new Map(structure.networks.map((net) => {
        const nodes = [...(nodesByNetwork.get(net.id) || [])].sort((a, b) => a.id - b.id);
        const parents = new Map((vectorsByNetwork.get(net.id) || []).map((v) => [v.destination_id, v.origin_id]));
        const depths = new Map();
        const lists = [];
        nodes.forEach((node) => {
            // Nodes that are not part of a chain do not know their position.
            const depth = node.degree ?? (depths.get(parents.get(node.id)) ?? -1) + 1;
            depths.set(node.id, depth);
            (lists[depth] ??= []).push(node);
        });
        return [net, Array.from(lists, (list) => list || [])];
    }));

    /** The last iteration with a node that has not failed, or -1. */
    const reached = (net) => iterations.get(net).findLastIndex((nodes) => nodes.some((node) => !node.failed));

    /** Networks of one kind, which should look alike. */
    const kinds = new Map();
    const kindOf = new Map();
    structure.networks.forEach((net) => {
        const key = JSON.stringify([net.trial_maker_id, net.role, net.type, net.block, net.participant_group]);
        if (!kinds.has(key)) kinds.set(key, []);
        kinds.get(key).push(net);
        kindOf.set(net, kinds.get(key));
    });

    // ------------------------------------------------------------ Anomalies

    /** For each unusual network, its flags: a key of FLAGS and an explanation. */
    const flags = new Map();

    function flag(net, kind, reason) {
        if (!flags.has(net)) flags.set(net, []);
        flags.get(net).push({ kind, reason });
    }

    /** For each network, how far it has come, also as a share of the furthest. */
    const progress = new Map();

    const flagTitles = (net) => (flags.get(net) || []).map(({ kind }) => FLAGS[kind][0]);

    if (!isPartial) kinds.forEach((networks) => {
        // A network of one participant grows only while that participant works.
        const owner = (net) => participants.get(net.participant_id);
        const comparable = networks.filter((net) => !net.failed
            && (net.participant_id == null || (owner(net)?.status === "approved" && !owner(net).failed)));
        const areChains = networks.some((net) => iterations.get(net).length > 1);
        const growth = (net) => (areChains ? reached(net) : trialCounts.get(net).finished_trials);
        const furthest = largest(networks, growth);
        networks.forEach((net) => {
            const value = growth(net);
            const share = areChains ? (value + 1) / (furthest + 1) : value / (furthest || 1);
            const text = areChains
                ? (value < 0 ? "no nodes" : `iteration ${value}`)
                : `${value} trial${value === 1 ? "" : "s"}`;
            progress.set(net, { share, text });
        });
        const sorted = comparable.map(growth).sort((a, b) => a - b);
        const usual = sorted[Math.floor(sorted.length / 2)];
        // Small numbers vary a lot by chance, by about their square root.
        const gap = Math.max(usual / 3, 1.5 * Math.sqrt(usual));
        if (sorted.length >= PEERS) comparable.forEach((net) => {
            const value = growth(net);
            if (net.full || usual < 1 || usual - value < gap) return;
            flag(net, "slow", areChains
                ? `${value < 0 ? "Has no nodes" : `Is at iteration ${value}`}, while half of the similar networks are at ${usual} or more.`
                : `Has ${value} finished trial${value === 1 ? "" : "s"}, while half of the similar networks have ${usual} or more.`);
        });

        // If the participant failed, that explains the failures in their networks.
        networks.filter((net) => !owner(net)?.failed).forEach((net) => {
            const nodes = nodesByNetwork.get(net.id) || [];
            const failedNodes = nodes.filter((node) => node.failed).length;
            if (failedNodes >= 2 && failedNodes >= nodes.length / 5) {
                flag(net, "nodes", `${failedNodes} of ${nodes.length} nodes failed.`);
            }
            const trials = trialsByNetwork.get(net.id) || [];
            const failedTrials = trialCounts.get(net).failed_trials;
            if (failedTrials >= 3 && failedTrials >= trials.length / 3) {
                flag(net, "trials", `${failedTrials} of ${trials.length} trials failed.`);
            }
            const abandoned = trials.filter((trial) => {
                const status = participants.get(trial.participant_id)?.status;
                return !trial.failed && !trial.complete && status && status !== "working";
            });
            if (abandoned.length) {
                const [{ id, participant_id: participant }] = abandoned;
                flag(net, "left", `Trial ${id} is still open, but participant ${participant} no longer takes part`
                    + (abandoned.length > 1 ? `. So are ${abandoned.length - 1} more.` : "."));
            }
        });
    });

    // The kinds of flags to which the page is limited; none means all networks.
    const shownFlags = new Set();

    function listFlags() {
        const box = byId("network-flags");
        if (isPartial) {
            box.replaceChildren(element("span", "", "Unusual networks are not listed, because the page has only networks and sources."));
            box.hidden = false;
            return;
        }
        const counts = new Map();
        flags.forEach((list) => list.forEach(({ kind }) => counts.set(kind, (counts.get(kind) || 0) + 1)));
        box.replaceChildren(element("span", "", flags.size
            ? `${flags.size} unusual network${flags.size === 1 ? "" : "s"}:`
            : "No unusual networks"));
        box.title = flags.size ? "" : Object.values(FLAGS).map(([title, rule]) => `${title}: ${rule}`).join("\n");
        box.hidden = !structure.networks.length;
        Object.entries(FLAGS).filter(([kind]) => counts.has(kind)).forEach(([kind, [title, rule]]) => {
            const button = element("button", "network-flag", `${title} `);
            button.type = "button";
            button.title = rule;
            button.setAttribute("aria-pressed", "false");
            button.append(element("strong", "", String(counts.get(kind))));
            button.addEventListener("click", () => {
                if (!shownFlags.delete(kind)) shownFlags.add(kind);
                button.setAttribute("aria-pressed", String(shownFlags.has(kind)));
                draw();
            });
            box.append(button);
        });
    }

    // ---------------------------------------------------- Choosing networks

    const isSource = (node) => (node.type || "").toLowerCase().includes("source");

    function trialStatus(trial) {
        if (trial.failed) return "Failed";
        if (trial.finalized) return "Finished";
        return trial.complete ? "Answered, being processed" : "In progress";
    }

    function selectedNetworks() {
        const checked = (selector) => new Set(
            Array.from(document.querySelectorAll(`${selector}:checked`), (input) => input.value)
        );
        const roles = document.querySelector(".network-role") && checked(".network-role");
        const ids = checked(".network-input");
        const search = byId("search").value.trim().toLowerCase();
        const sortBy = byId("sortBy").value;
        const direction = byId("order-desc").checked ? -1 : 1;
        const value = (net) => trialCounts.get(net)[sortBy] ?? net[sortBy] ?? 0;
        const limit = byId("max-networks").valueAsNumber || Infinity;

        return structure.networks
            .filter((net) => ids.has(String(net.id)) && (!roles || roles.has(net.role)))
            .filter((net) => searchTexts.get(net).includes(search))
            .filter((net) => !shownFlags.size || (flags.get(net) || []).some(({ kind }) => shownFlags.has(kind)))
            .sort((a, b) => sortBy === "network_id"
                ? direction * (a.id - b.id)
                : direction * (value(a) - value(b)) || a.id - b.id)
            .slice(0, limit);
    }

    // -------------------------------------------------------------- Colors

    let ink = null;

    function readColors() {
        const style = getComputedStyle(document.documentElement);
        const token = (name) => style.getPropertyValue(`--psynet-${name}`).trim();
        const dark = document.documentElement.getAttribute("data-bs-theme") === "dark";
        ink = {
            surface: token("surface") || "#ffffff",
            tile: token("tile") || "#f3f3f4",
            shade: token("tile-hover") || "#e6e6e8",
            text: token("text") || "#1b1b1d",
            muted: token("text-muted") || "#626266",
            line: token("control-border") || "#85858a",
            solid: token("accent-solid") || "#1b1b1d",
            danger: token("danger") || "#c0454c",
            warning: token("warning") || "#9a6700",
            warningSoft: token("warning-soft") || "#fbf3e2",
            participants: PARTICIPANT_COLORS[dark ? "dark" : "light"]
        };
    }

    const channels = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));

    /** A color thinned with the surface's. */
    function wash(color, share = 0.2) {
        const base = channels(ink.surface);
        return "#" + channels(color)
            .map((c, i) => Math.round(base[i] + share * (c - base[i])).toString(16).padStart(2, "0"))
            .join("");
    }

    /** Black or white, whichever has more contrast on a color. */
    function textOn(color) {
        const [r, g, b] = channels(color).map((c) => {
            const s = c / 255;
            return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
        });
        return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.3 ? "#1b1b1d" : "#ffffff";
    }

    const participantColor = (id) => id == null
        ? ink.line
        : ink.participants[(id - 1) % ink.participants.length];

    const trialParticipant = (trial, node) => trial.participant_id ?? node.participant_id;

    function nodeColor(node) {
        if (node.failed) return ink.danger;
        const ids = new Set((trialsByNode.get(node.id) || []).map((t) => trialParticipant(t, node)));
        ids.delete(null);
        ids.delete(undefined);
        if (node.participant_id != null) ids.add(node.participant_id);
        if (ids.size > 1) return ink.solid;
        return ids.size === 1 ? participantColor([...ids][0]) : ink.line;
    }

    // -------------------------------------------------------------- Layout

    const measuring = document.createElement("canvas").getContext("2d");

    function textWidth(text, size) {
        measuring.font = `${size}px ${FONT}`;
        return measuring.measureText(text).width;
    }

    const spaced = (text) => `\u2002${text}\u2002`; // room at the ends of a pill
    const trialLabel = (trial) =>
        spaced(`${trial.type || "Trial"} ${trial.id}${trial.failed ? " · failed" : ""}`);
    const participantLabel = (id) => (id == null ? "" : `\u2005participant ${id}\u2005`);

    /**
     * Places a node's trials to its right, given where their labels start.
     * Many trials take several columns, which hang from a trunk at the height
     * of the node.
     */
    function placeTrials(node, x, top, start, labelWidth) {
        const trials = trialsByNode.get(node.id) || [];
        const pills = labelWidth + 2 * LINE_END;
        const cell = pills + largest(trials, (trial) => textWidth(trialLabel(trial), 13)) + 10;
        const many = trials.length > MANY;
        const columns = many ? Math.ceil(Math.sqrt((trials.length * ROW * SHAPE) / cell)) : 1;
        const rows = Math.ceil(trials.length / columns);
        const first = many ? top + 32 : top;
        return {
            x,
            y: top,
            trials: trials.map((trial, i) => {
                const left = start + Math.floor(i / rows) * (cell + LANE);
                const width = textWidth(trialLabel(trial), 13) + 10;
                return { trial, start: left, x: left + pills + width / 2, y: first + (i % rows) * ROW };
            }),
            trunk: many && Array.from({ length: columns }, (_, i) => ({
                x: start + i * (cell + LANE),
                bottom: first + (Math.min(rows, trials.length - i * rows) - 1) * ROW
            })),
            right: trials.length ? start + columns * (cell + LANE) - LANE : x,
            bottom: first + Math.max(0, rows - 1) * ROW
        };
    }

    /**
     * Places a network's nodes and trials relative to the tile's corner.
     * Children go below their parent, side by side if there are several. A long
     * chain continues at the top of a new column.
     */
    function layOutNetwork(net) {
        const nodes = nodesByNetwork.get(net.id) || [];
        const known = new Map(nodes.map((node) => [node.id, node]));
        const children = new Map();
        const hasParent = new Set();
        (vectorsByNetwork.get(net.id) || []).forEach(({ origin_id: from, destination_id: to }) => {
            if (!known.has(from) || !known.has(to) || from === to || hasParent.has(to)) return;
            hasParent.add(to);
            if (!children.has(from)) children.set(from, []);
            children.get(from).push(to);
        });

        const placed = new Map();
        const wraps = new Map(); // for the first node of a new column, how to get there
        const heading = spaced(`${flags.has(net) ? "\u26a0\ufe0e " : ""}Network ${net.id}`);
        const labelWidth = largest(nodes, (node) => largest(trialsByNode.get(node.id) || [],
            (trial) => textWidth(participantLabel(trialParticipant(trial, node)), 13)));

        // The middle of the nodes, so that the widest one starts at the padding.
        const middle = Math.max(20, largest(nodes, (node) => textWidth(nodeLabel(node), 14) / 2 + 5));
        const toLabels = Math.max(BRANCH, middle + LINE_END);

        /** The nodes from this one on that have a single child each. */
        function chainFrom(id) {
            const chain = [];
            const seen = new Set();
            for (let next = id; next != null && !placed.has(next) && !seen.has(next);) {
                seen.add(next);
                chain.push(next);
                const after = children.get(next) || [];
                next = after.length === 1 ? after[0] : null;
            }
            return chain;
        }

        function place(id, left, top) {
            const chain = chainFrom(id).map((nodeId) => {
                const block = placeTrials(known.get(nodeId), middle, 0, middle + toLabels, labelWidth);
                const rows = (trialsByNode.get(nodeId) || []).length;
                return { nodeId, block, step: block.bottom + ROW + (rows > 1 ? 8 : 14) };
            });
            const total = chain.reduce((sum, { step }) => sum + step, 0);
            const widest = largest(chain, ({ block }) => block.right) + LANE;
            const columns = total > TALL ? Math.ceil(Math.sqrt((total * SHAPE) / widest)) : 1;

            let x = left;
            let y = top;
            let right = left;
            let bottom = top;
            chain.forEach(({ nodeId, block, step }, i) => {
                if (i > 0 && y - top > total / columns) {
                    wraps.set(nodeId, { from: chain[i - 1].nodeId, lane: right + LANE / 2, below: y - 18, above: top - 24 });
                    x = right + LANE;
                    y = top;
                }
                placed.set(nodeId, {
                    node: known.get(nodeId),
                    x: x + block.x,
                    y,
                    trials: block.trials.map((entry) => ({
                        ...entry, start: x + entry.start, x: x + entry.x, y: y + entry.y
                    })),
                    trunk: block.trunk && block.trunk.map((column) => ({ x: x + column.x, bottom: y + column.bottom }))
                });
                right = Math.max(right, x + Math.max(block.right, 2 * middle));
                bottom = Math.max(bottom, y + block.bottom + 18);
                y += step;
            });

            let childLeft = x;
            (children.get(chain[chain.length - 1].nodeId) || []).forEach((child) => {
                if (placed.has(child)) return;
                const block = place(child, childLeft, y);
                childLeft = block.right + LANE;
                right = Math.max(right, block.right);
                bottom = Math.max(bottom, block.bottom);
            });
            return { right, bottom };
        }

        let right = PAD + textWidth(heading, 14) + 10;
        let bottom = HEAD - 18;
        let left = PAD;
        // The second pass finds nodes that only a circle of vectors leads to.
        [nodes.filter((node) => !hasParent.has(node.id)), nodes].forEach((roots) => roots.forEach((root) => {
            if (placed.has(root.id)) return;
            const block = place(root.id, left, HEAD + 10);
            left = block.right + LANE;
            right = Math.max(right, block.right);
            bottom = Math.max(bottom, block.bottom);
        }));
        return { net, placed, wraps, heading, labelWidth, width: right + PAD, height: bottom + PAD + (wraps.size ? 14 : 0) };
    }

    /** Places the tiles in rows no wider than the given width, role by role. */
    function layOutTiles(blocks, maxWidth) {
        const roles = [];
        // Tiles share a width, so that they line up. Only unusually wide ones,
        // which have branches, are wider.
        const widths = blocks.map((block) => block.width).sort((a, b) => a - b);
        const usual = 1.25 * widths[Math.floor(widths.length / 2)];
        const shared = widths.filter((width) => width <= usual).pop();
        let y = 62;
        groupBy(blocks.map((block) => ({ role: block.net.role, block })), "role").forEach((entries, role) => {
            const heading = { role, y, count: entries.length };
            roles.push(heading);
            y += 26;
            let x = INDENT;
            let row = [];
            const finishRow = () => {
                const height = largest(row, (block) => block.height);
                row.forEach((block) => { block.tile.height = height; });
                y += height + GAP;
                x = INDENT;
                row = [];
            };
            entries.forEach(({ block }) => {
                const width = Math.max(block.width, shared);
                if (row.length && x + width > maxWidth) finishRow();
                block.tile = { x, y, width };
                x += width + GAP;
                row.push(block);
            });
            finishRow();
            y += 26;
        });
        return {
            roles,
            width: largest(blocks, (block) => block.tile.x + block.tile.width),
            height: y - 26 - GAP
        };
    }

    /**
     * Uses the largest scale at which everything fits, if that is readable.
     * Otherwise the plot starts at the readable scale at which the tiles fill the
     * width best, and shows the first ones. The rest is further down. If that
     * would be a long way, the tiles take the shape of the frame, so that
     * "Fit all" gives a useful overview.
     */
    function layOut(networks) {
        const blocks = networks.map((net) => {
            if (!layouts.has(net)) layouts.set(net, layOutNetwork(net));
            return layouts.get(net);
        });
        const space = { width: canvas.clientWidth - 2 * MARGIN, height: canvas.clientHeight - 2 * MARGIN };
        const screens = (page, scale) => (page.height * scale) / space.height;
        const attempt = (scale) => layOutTiles(blocks, space.width / scale);
        let scale = 1;
        let page = attempt(scale);
        while (screens(page, scale) > 1 && scale > 0.7) {
            scale -= 0.05;
            page = attempt(scale);
        }
        if (screens(page, scale) > 1) {
            const filled = (candidate) => {
                const width = attempt(candidate).width * candidate;
                return width > space.width ? -width : width;
            };
            scale = [0.9, 0.85, 0.8, 0.75].reduce((best, other) => (filled(other) > filled(best) ? other : best));
            page = attempt(scale);
            if (screens(page, scale) > 3) {
                let overview = scale;
                while (screens(page, overview) > 1) {
                    overview *= 0.9;
                    page = attempt(overview);
                }
            }
        }
        return { blocks, scale, ...page };
    }

    // ------------------------------------------------------------- Drawing

    const nodeLabel = (node) => isSource(node)
        ? spaced(`source ${node.id}`)
        : `\u2009${node.failed ? "✕ " : ""}${node.id}\u2009`;

    const solid = (color) => ({
        background: color,
        border: color,
        highlight: { background: color, border: ink.text },
        hover: { background: color, border: ink.text }
    });

    const plain = (color) => ({ color, highlight: color, hover: color });
    const at = (x, y) => (ownLayout ? { x, y } : {});
    const point = (id, x, y) => ({ id, x, y, shape: "dot", size: 0, borderWidth: 0, borderWidthSelected: 0 });

    const pill = (id, label, title, color, size, place, data) => ({
        id, label, title, data, shape: "box", color: solid(color),
        font: { color: textOn(color), size, face: FONT }, ...place
    });

    function nodeShape({ node, x, y }) {
        return {
            ...pill(`node-${node.id}`, nodeLabel(node), `${node.type || "Node"} ${node.id}${node.failed ? " (failed)" : ""}`,
                nodeColor(node), 14, at(x, y), node),
            shape: isSource(node) ? "box" : "circle"
        };
    }

    const lineColor = (trial, node) =>
        trial.failed ? ink.danger : participantColor(trialParticipant(trial, node));

    function trialShape({ trial, node, x, y }) {
        return pill(`trial-${trial.id}`, trialLabel(trial),
            `${trial.type || "Trial"} ${trial.id}: ${trialStatus(trial).toLowerCase()}`,
            wash(lineColor(trial, node)), 13, at(x, y), trial);
    }

    /** A trial, and the line to it with the participant's ID. */
    function trialShapes(entry, place, labelWidth) {
        const { trial, node, start, y } = entry;
        const id = trialParticipant(trial, node);
        const participant = participants.get(id);
        const label = participantLabel(id);
        const title = label && `${label}${participant ? ` (${participant.status})` : ""}`;
        const line = { color: plain(lineColor(trial, node)), dashes: [5, 4], title, data: participant };
        const font = { color: ink.text, size: 13, face: FONT, background: ink.surface, strokeWidth: 0 };
        const shapes = { nodes: [trialShape(entry)], edges: [] };
        let from = `node-${node.id}`;
        if (!ownLayout) {
            shapes.edges.push({ ...line, id: `line-${trial.id}`, from, to: `trial-${trial.id}`, label, font });
            return shapes;
        }
        if (y !== place.y) {
            // The line bends toward the trial's row or starts at the trunk.
            const corner = `corner-${trial.id}`;
            shapes.nodes.push(point(corner, start, y));
            if (!place.trunk) shapes.edges.push({
                ...line, id: `bend-${trial.id}`, from, to: corner,
                smooth: { enabled: true, type: "cubicBezier", forceDirection: "horizontal", roundness: 0.55 }
            });
            from = corner;
        }
        shapes.edges.push({ ...line, id: `line-${trial.id}`, from, to: `trial-${trial.id}` });
        // vis.js puts a line's label halfway between the middles of two shapes,
        // where the trial would cover it, so the label is a shape of its own.
        if (label) shapes.nodes.push({
            id: `participant-${trial.id}`, label, title, data: participant, shape: "text",
            font: { ...font, background: ink.tile }, x: start + LINE_END + labelWidth / 2, y
        });
        return shapes;
    }

    /** An arrow between two shapes, on the way that the layout gave it. */
    function arrow(record, prefix, from, to, title, route, extra) {
        const color = plain(record.failed ? ink.danger : ink.line);
        const shapes = { nodes: [], edges: [] };
        let last = from;
        route.forEach(({ x, y }, i) => {
            const corner = `${prefix}-${record.id}-corner-${i}`;
            shapes.nodes.push(point(corner, x, y));
            shapes.edges.push({ id: `${prefix}-${record.id}-${i}`, from: last, to: corner, title, data: record, color });
            last = corner;
        });
        shapes.edges.push({
            id: `${prefix}-${record.id}`, from: last, to, title, data: record, color,
            arrows: { to: { enabled: true, scaleFactor: 0.6 } }, ...extra
        });
        return shapes;
    }

    /**
     * Divides the plot into parts: a heading, a node with its trials, or an
     * arrow. Each part knows where it is and how many shapes it has, but makes
     * them only once it comes into view.
     */
    function divide(page) {
        const parts = [];
        const add = (left, top, right, bottom, size, build) => parts.push({ left, top, right, bottom, size, build });
        const heading = (x, y, width, build) => add(x, y - 14, x + width, y + 14, 1, build);
        const structural = (id, from, to) => (ownLayout ? [] : [{ id, from, to, color: plain(ink.line) }]);
        const nodePlaces = new Map();
        const trialPlaces = new Map();

        const experiment = spaced("Experiment");
        const width = textWidth(experiment, 14) + 10;
        heading(0, 14, width, () => ({
            nodes: [pill("experiment", experiment, "Experiment", ink.solid, 14, at(width / 2, 14))], edges: []
        }));
        page.roles.forEach(({ role, count, y }) => {
            const label = `${role} networks`;
            const size = textWidth(label, 17);
            heading(INDENT, y, size, () => ({
                nodes: [{
                    id: `role-${role}`, label, title: `${label}: ${count}`, shape: "text",
                    font: { color: ink.text, size: 17, face: FONT }, ...at(INDENT + size / 2, y)
                }],
                edges: structural(`to-role-${role}`, "experiment", `role-${role}`)
            }));
        });

        page.blocks.forEach(({ net, placed, wraps, heading: label, labelWidth, tile }) => {
            const id = `network-${net.id}`;
            const size = textWidth(label, 14) + 10;
            heading(tile.x + PAD, tile.y + PAD + 12, size, () => ({
                nodes: [{
                    ...pill(id, label, [`${net.type} ${net.id} (${net.role})`, ...flagTitles(net)].join(", "),
                        flags.has(net) ? ink.warningSoft : ink.shade, 14,
                        at(tile.x + PAD + size / 2, tile.y + PAD + 12), net),
                    ...(flags.has(net) && { font: { color: ink.warning, size: 14, face: FONT } })
                }],
                edges: structural(`to-${id}`, `role-${net.role}`, id)
            }));
            placed.forEach((position, nodeId) => {
                const { node } = position;
                const place = { ...position, x: tile.x + position.x, y: tile.y + position.y };
                nodePlaces.set(nodeId, place);
                const entries = position.trials.map((entry) => ({
                    ...entry, node, start: tile.x + entry.start, x: tile.x + entry.x, y: tile.y + entry.y
                }));
                entries.forEach((entry) => trialPlaces.set(entry.trial.id, entry));
                place.trials = entries;
                const last = entries[entries.length - 1];
                add(place.x - 60, place.y - 20, largest(entries, ({ x }) => x + 100) || place.x + 60,
                    Math.max(place.y, largest(entries, ({ y }) => y), last?.y ?? 0) + 20, 1 + 3 * entries.length, () => {
                        const shapes = entries.map((entry) => trialShapes(entry, place, labelWidth));
                        return {
                            nodes: [nodeShape(place), ...shapes.flatMap(({ nodes }) => nodes)],
                            edges: [
                                ...structural(`to-node-${nodeId}`, id, `node-${nodeId}`).filter(() => isSource(node)),
                                ...shapes.flatMap(({ edges }) => edges)
                            ]
                        };
                    });
            });
            wraps.forEach(({ from, lane, below, above }, to) => {
                nodePlaces.get(to).route = {
                    from,
                    points: [[placed.get(from).x, below], [lane, below], [lane, above], [placed.get(to).x, above]]
                        .map(([x, y]) => ({ x: tile.x + x, y: tile.y + y }))
                };
            });
        });

        const connect = (a, b, points, build) => {
            const all = [a, b, ...points];
            const [xs, ys] = [all.map(({ x }) => x), all.map(({ y }) => y)];
            add(Math.min(...xs) - 60, Math.min(...ys), Math.max(...xs) + 60, Math.max(...ys), 3 + points.length, build);
        };
        structure.vectors.forEach((vector) => {
            const [from, to] = [nodePlaces.get(vector.origin_id), nodePlaces.get(vector.destination_id)];
            if (!from || !to) return;
            const points = ownLayout && to.route?.from === vector.origin_id ? to.route.points : [];
            connect(from, to, points, () => {
                const { nodes, edges } = arrow(vector, "vector", `node-${vector.origin_id}`, `node-${vector.destination_id}`,
                    `vector ${vector.id} (${vector.origin_id} → ${vector.destination_id})`, points,
                    points.length || from.x === to.x
                        ? {}
                        : { smooth: { enabled: true, type: "cubicBezier", forceDirection: "vertical", roundness: 0.5 } });
                return { nodes: [nodeShape(from), nodeShape(to), ...nodes], edges };
            });
        });
        structure.trans.forEach((change) => {
            const [from, to] = [trialPlaces.get(change.info_in_id), trialPlaces.get(change.info_out_id)];
            if (!from || !to) return;
            connect(from, to, [], () => ({
                nodes: [trialShape(from), trialShape(to)],
                edges: arrow(change, "transformation", `trial-${change.info_in_id}`, `trial-${change.info_out_id}`,
                    `transformation ${change.id} (${change.info_in_id} → ${change.info_out_id})`, [],
                    { dashes: [2, 4], smooth: { enabled: true, type: "curvedCW", roundness: 0.3 } }).edges
            }));
        });
        return { parts, nodePlaces };
    }

    /** All nodes and trials as plain blocks, by color. */
    function outline({ nodePlaces }) {
        const blocks = new Map();
        const add = (color, x, y, width, height) => {
            if (!blocks.has(color)) blocks.set(color, new Path2D());
            blocks.get(color).rect(x, y, width, height);
        };
        nodePlaces.forEach((place) => {
            add(nodeColor(place.node), place.x - 16, place.y - 16, 32, 32);
            // Failed trials stand out even where a trial is less than a pixel.
            place.trials.forEach(({ trial, node, x, y }) =>
                add(trial.failed ? ink.danger : wash(lineColor(trial, node), 0.55), x - 50, y - 13, 100, 26));
        });
        return blocks;
    }

    /** Without labels, blocks in full colors say more than pale shapes. */
    function drawOutline(ctx, plot) {
        plot.outline ??= outline(plot);
        plot.outline.forEach((path, color) => {
            ctx.fillStyle = color;
            ctx.fill(path);
        });
        // The blocks cover the shapes, and so the ring around the selected one.
        ctx.strokeStyle = ink.text;
        ctx.lineWidth = 2 / network.getScale();
        Object.values(network.getPositions(network.getSelectedNodes()))
            .forEach(({ x, y }) => ctx.strokeRect(x - 58, y - 21, 116, 42));
    }

    /** The tiles and the lines that the layout draws, below the shapes. */
    function drawTiles(ctx, page, view) {
        const visible = page.blocks.filter(({ tile }) => overlaps(
            { left: tile.x, top: tile.y, right: tile.x + tile.width, bottom: tile.y + tile.height }, view
        ));
        ctx.fillStyle = ink.tile;
        visible.forEach(({ tile }) => {
            ctx.beginPath();
            ctx.roundRect(tile.x, tile.y, tile.width, tile.height, 16);
            ctx.fill();
        });
        // Unusual networks have a border, which also shows from far away.
        ctx.strokeStyle = ink.warning;
        ctx.lineWidth = 1.5 / network.getScale();
        visible.filter(({ net }) => flags.has(net)).forEach(({ tile }) => {
            ctx.beginPath();
            ctx.roundRect(tile.x, tile.y, tile.width, tile.height, 16);
            ctx.stroke();
        });
        ctx.strokeStyle = ink.shade;
        ctx.lineWidth = 2;
        ctx.beginPath();
        page.roles.forEach(({ y }) => {
            ctx.moveTo(8, 28);
            ctx.lineTo(8, y - 8);
            ctx.quadraticCurveTo(8, y, 16, y);
        });
        visible.forEach(({ placed, tile }) => placed.forEach(({ x, y, trunk }) => {
            if (!trunk) return;
            ctx.moveTo(tile.x + x, tile.y + y);
            ctx.lineTo(tile.x + trunk[trunk.length - 1].x, tile.y + y);
            trunk.forEach((column) => {
                ctx.moveTo(tile.x + column.x, tile.y + y);
                ctx.lineTo(tile.x + column.x, tile.y + column.bottom);
            });
        }));
        ctx.stroke();

        if (network.getScale() < 0.3) return;
        ctx.font = `13px ${FONT}`;
        ctx.fillStyle = ink.muted;
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        visible.forEach(({ net, tile, heading }) => {
            if (!net.trial_maker_id) return;
            const start = PAD + textWidth(heading, 14) + 22;
            if (start + textWidth(net.trial_maker_id, 13) > tile.width - PAD) return;
            ctx.fillText(net.trial_maker_id, tile.x + start, tile.y + PAD + 12);
        });
    }

    const overlaps = (a, b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;

    /** The part of the plot in the frame, and a margin as a share of the frame. */
    function currentView(margin) {
        const { x, y } = network.getViewPosition();
        const scale = network.getScale();
        const [width, height] = [canvas.clientWidth, canvas.clientHeight]
            .map((size) => (size / scale) * (0.5 + margin));
        return { left: x - width, right: x + width, top: y - height, bottom: y + height, scale };
    }

    /**
     * Gives vis.js the shapes in view and some around it, and takes away the
     * others: it goes through everything it has for each picture, which is too
     * slow for thousands of shapes. If even the view has too many, they are too
     * small to read, and drawing their outline is enough.
     */
    function loadView(plot) {
        const everything = { left: -Infinity, right: Infinity, top: -Infinity, bottom: Infinity };
        for (const margin of ownLayout ? [0.6, 0.15, 0] : [Infinity]) {
            const area = margin === Infinity ? everything : currentView(margin);
            const parts = plot.parts.filter((part) => overlaps(part, area));
            const size = parts.reduce((sum, part) => sum + part.size, 0);
            if (size > MAX_SHAPES && margin > 0 && ownLayout) continue;
            plot.simple = ownLayout && size > MAX_SHAPES;
            plot.loaded = plot.simple ? { ...everything, scale: network.getScale() } : { ...area, scale: 0 };
            const wanted = { nodes: new Map(), edges: new Map() };
            if (!plot.simple) parts.forEach((part) => {
                part.shapes ??= part.build();
                ["nodes", "edges"].forEach((kind) => part.shapes[kind].forEach((shape) => wanted[kind].set(shape.id, shape)));
            });
            // Remove lines before the shapes that they connect, and add them after.
            // vis.js would copy the data, so it stays here.
            const missing = (kind) => [...wanted[kind].values()]
                .filter(({ id }) => !plot[kind].get(id))
                .map(({ data, ...shape }) => shape);
            const extra = (kind) => plot[kind].getIds().filter((id) => !wanted[kind].has(id));
            // The tooltip would outlive the shape that it belongs to.
            const tooltip = canvas.querySelector(".vis-network-tooltip");
            if (tooltip) tooltip.style.visibility = "hidden";
            plot.edges.remove(extra("edges"));
            plot.nodes.remove(extra("nodes"));
            plot.nodes.add(missing("nodes"));
            plot.edges.add(missing("edges"));
            records = new Map([...wanted.nodes.values(), ...wanted.edges.values()]
                .filter(({ data }) => data).map(({ id, data }) => [id, data]));
            return;
        }
    }

    /** Whether the view has left the loaded area, or could show more than its outline. */
    function isStale(plot) {
        const view = currentView(0);
        const { loaded } = plot;
        return view.left < loaded.left || view.right > loaded.right || view.top < loaded.top
            || view.bottom > loaded.bottom || (plot.simple && view.scale > loaded.scale);
    }

    function draw() {
        const networks = selectedNetworks();
        const total = document.querySelectorAll(".network-input").length;
        const empty = byId("network-empty");
        const asTable = byId("view-iterations").checked;
        network?.destroy();
        network = null;
        hideDetails();
        frame.classList.toggle("has-iterations", asTable);
        table.replaceChildren();
        byId("network-count").textContent = networks.length === total
            ? `${total} network${total === 1 ? "" : "s"}`
            : `${networks.length} of ${total} networks`;
        empty.hidden = networks.length > 0;
        empty.textContent = total === 0
            ? "There are no networks yet."
            : "No networks match your search and filter.";
        if (networks.length === 0) return;

        readColors();
        if (asTable) {
            drawTable(networks);
            return;
        }
        const page = layOut(networks);
        const plot = { ...divide(page), nodes: new window.vis.DataSet(), edges: new window.vis.DataSet() };
        const options = Object.assign({
            layout: { improvedLayout: false },
            physics: { enabled: false, stabilization: false },
            interaction: { dragNodes: false, hover: true, tooltipDelay: 150 },
            nodes: {
                borderWidth: 1,
                borderWidthSelected: 2,
                labelHighlightBold: false,
                shapeProperties: { borderRadius: 13 },
                scaling: { label: { drawThreshold: 5 } }
            },
            edges: { width: 1.5, selectionWidth: 1, hoverWidth: 0.5, smooth: false, labelHighlightBold: false }
        }, visOptions);
        network = new window.vis.Network(canvas, { nodes: plot.nodes, edges: plot.edges }, options);

        if (ownLayout) {
            // Start at the top, with the tiles in the middle.
            const { scale } = page;
            const middle = (canvas.clientWidth / 2 - MARGIN) / scale;
            network.moveTo({
                scale,
                position: { x: Math.min(page.width / 2, middle), y: (canvas.clientHeight / 2 - MARGIN) / scale }
            });
            loadView(plot);
            const drawn = network;
            network.on("beforeDrawing", (ctx) => drawTiles(ctx, page, currentView(0)));
            // Thousands of shapes are too small to select, so a click goes there.
            network.on("click", ({ pointer }) => {
                if (plot.simple) network.moveTo({ position: pointer.canvas, scale: READABLE });
            });
            network.on("afterDrawing", (ctx) => {
                if (plot.simple || network.getScale() < LEGIBLE) drawOutline(ctx, plot);
                if (plot.waiting || !isStale(plot)) return;
                plot.waiting = true;
                requestAnimationFrame(() => {
                    plot.waiting = false;
                    if (network === drawn) loadView(plot);
                });
            });
            fitAll = () => {
                const fit = Math.min(1, (canvas.clientWidth - 2 * MARGIN) / page.width,
                    (canvas.clientHeight - 2 * MARGIN - CONTROLS) / page.height);
                network.moveTo({ scale: fit, position: { x: page.width / 2, y: page.height / 2 - CONTROLS / 2 / fit } });
            };
        } else {
            loadView(plot);
            network.fit();
            fitAll = () => network.fit();
        }
        network.on("select", showDetails);
        ["hoverNode", "hoverEdge", "blurNode", "blurEdge"].forEach((event) => network.on(event, ({ node, edge }) => {
            canvas.style.cursor = event.startsWith("hover") && records.has(node ?? edge) ? "pointer" : "";
        }));
    }

    // --------------------------------------------- Table of the iterations

    const contents = new Map();

    /** The values in a node's definition, by their place in it, such as "/vector/0". */
    function contentOf(node) {
        if (!node) return new Map();
        if (contents.has(node)) return contents.get(node);
        let content = node.definition ?? [];
        if (typeof content === "string") {
            // The server writes definitions the way that Python prints them.
            const words = { None: "null", True: "true", False: "false", "(": "[", ")": "]" };
            const escapes = { n: "\n", t: "\t" };
            const unescaped = (text) => text.replace(/\\(.)/g, (_, letter) => escapes[letter] ?? letter);
            const json = content.replace(/'((?:[^'\\]|\\.)*)'|"(?:[^"\\]|\\.)*"|\b(?:None|True|False)\b|[()]/g,
                (match, text) => words[match] ?? (text == null ? match : JSON.stringify(unescaped(text))));
            try {
                content = JSON.parse(json);
            } catch {
                content = [content];
            }
        }
        const values = new Map();
        const collect = (value, place) => {
            if (value == null || value === "") return;
            if (typeof value !== "object") values.set(place, value);
            // Which value a Gibbs trial changes is not part of what it shows.
            else Object.entries(value).forEach(([key, item]) => {
                if (!key.endsWith("_index")) collect(item, `${place}/${key}`);
            });
        };
        collect(content, "");
        contents.set(node, values);
        return values;
    }

    const isNumeric = (values) => values.size > 1 && values.size <= 24
        && [...values.values()].every((value) => typeof value === "number");

    /** The lowest and highest value at each place, in all networks of a kind. */
    const ranges = new Map();
    function rangesOf(networks) {
        if (!ranges.has(networks)) {
            const found = new Map();
            networks.forEach((net) => (nodesByNetwork.get(net.id) || []).forEach((node) => {
                const values = contentOf(node);
                if (isNumeric(values)) values.forEach((value, place) => {
                    const [low, high] = found.get(place) || [value, value];
                    found.set(place, [Math.min(low, value), Math.max(high, value)]);
                });
            }));
            ranges.set(networks, found);
        }
        return ranges.get(networks);
    }

    /** Fractions are shortened, whole numbers never. */
    const written = (value) => String(
        typeof value === "number" && !Number.isInteger(value) ? Number(value.toPrecision(4)) : value
    );

    /** Numbers as bars and anything else as text; what is new stands out. */
    function contentElement(node, previous, net) {
        const values = contentOf(node);
        const before = contentOf(previous);
        const isSame = (value, place) => before.get(place) === value;
        const box = element("span", "iteration-content");
        if (isNumeric(values)) {
            box.classList.add("is-numeric");
            const limits = rangesOf(kindOf.get(net));
            values.forEach((value, place) => {
                const [low, high] = limits.get(place);
                const bar = element("span", isSame(value, place) ? "is-same" : "");
                bar.style.height = `${high > low ? 12 + 88 * ((value - low) / (high - low)) : 50}%`;
                box.append(bar);
            });
        } else {
            values.forEach((value, place) => {
                if (box.hasChildNodes()) box.append(", ");
                box.append(element("span", isSame(value, place) ? "is-same" : "", written(value)));
            });
        }
        return box;
    }

    /** A button that shows an object's details. */
    function recordButton(record, className, label, title) {
        const button = element("button", className, label);
        button.type = "button";
        button.title = title;
        button.addEventListener("click", () => {
            showRecord(record);
            button.classList.add("is-selected");
            // The table has made room for the details.
            button.scrollIntoView({ block: "nearest", inline: "nearest" });
        });
        return button;
    }

    function nodeElement(node, previous, net, columnWidth) {
        const box = element("div", "iteration-node");
        const color = nodeColor(node);
        const button = recordButton(node, "iteration-id", `${node.failed ? "✕ " : ""}${node.id}`,
            `${recordTitle(node)}${node.failed ? " (failed)" : ""}: ${[...contentOf(node).values()].map(written).join(", ") || "no definition"}`);
        button.style.background = color;
        button.style.color = textOn(color);
        const trials = element("div", "iteration-trials");
        const all = trialsByNode.get(node.id) || [];
        const label = (trial) => `${trial.failed ? "✕ " : ""}${trialParticipant(trial, node) ?? "–"}`;
        const width = (trial) => Math.max(24, textWidth(label(trial), 12) + 12) + 4;
        // As many trials as fit, with room for the number of the others.
        let nShown = 0;
        for (let room = columnWidth - 12; nShown < all.length; nShown++) {
            room -= width(all[nShown]);
            if (room < (nShown === all.length - 1 ? 0 : 30)) break;
        }
        all.slice(0, nShown).forEach((trial) => {
            const id = trialParticipant(trial, node);
            const who = id == null ? "" : `, participant ${id}`;
            const chip = recordButton(trial, "iteration-trial", label(trial),
                `${trial.type || "Trial"} ${trial.id}${who}: ${trialStatus(trial).toLowerCase()}`);
            chip.style.setProperty("--color", lineColor(trial, node));
            if (!trial.failed && !trial.complete) chip.classList.add("is-open");
            trials.append(chip);
        });
        if (all.length > nShown) {
            const others = element("span", "", `+${all.length - nShown}`);
            others.title = "The Tiles view shows all trials";
            trials.append(others);
        }
        box.append(button, contentElement(node, previous, net), trials);
        return box;
    }

    /**
     * Draws the table. Only the rows and columns in view exist, because an
     * experiment can have thousands of each.
     */
    function drawTable(networks) {
        const nColumns = Math.max(1, largest(networks, (net) => iterations.get(net).length));
        const names = table.clientWidth < 600 ? 128 : 190;
        const columnWidth = Math.min(WIDE, Math.max(NARROW, Math.floor((table.clientWidth - names - 16) / nColumns)));
        const left = (column) => names + column * columnWidth;

        const rows = [];
        let height = AXIS;
        const add = (row, size) => { rows.push({ ...row, top: height, height: size }); height += size; };
        const shown = new Map();
        networks.forEach((net) => {
            const kind = kindOf.get(net);
            if (!shown.has(kind)) shown.set(kind, []);
            shown.get(kind).push(net);
        });
        shown.forEach((group) => {
            add({ group }, GROUP);
            group.forEach((net) => add({ net }, 14 + NODE * Math.max(1, largest(iterations.get(net), (nodes) => nodes.length))));
        });

        const page = element("div", "iterations-page");
        page.style.width = `${left(nColumns)}px`;
        page.style.height = `${height}px`;
        page.style.setProperty("--names", `${names}px`);
        page.style.setProperty("--column", `${columnWidth}px`);
        const axis = element("div", "iterations-axis");
        page.append(axis);
        table.replaceChildren(page);
        table.scrollTop = 0;
        table.scrollLeft = 0;

        const put = (parent, child, column) => {
            child.style.left = `${left(column)}px`;
            parent.append(child);
        };

        function groupRow({ group }, columns) {
            const [net] = group;
            const row = element("div", "iterations-row iterations-group");
            const name = element("div", "iterations-name");
            const kind = [`${net.role} networks`, net.block, net.participant_group];
            name.append(
                element("strong", "", net.trial_maker_id || net.type),
                element("span", "", kind.filter((part) => part && part !== "default").join(" · "))
            );
            row.append(name);
            columns.forEach((column) => {
                const count = group.filter((other) => reached(other) >= column).length;
                if (!count) return;
                const box = element("div", "iterations-count", `${count} of ${group.length}`);
                box.title = `${count} of ${group.length} networks have reached iteration ${column}`;
                const bar = element("span", "iterations-bar");
                bar.append(element("span"));
                bar.firstChild.style.width = `${(100 * count) / group.length}%`;
                box.append(bar);
                put(row, box, column);
            });
            return row;
        }

        function networkRow({ net }, columns) {
            const row = element("div", `iterations-row${flags.has(net) ? " is-flagged" : ""}`);
            const name = element("div", "iterations-name");
            const title = element("div", "iterations-title");
            title.append(recordButton(net, "iterations-network", `Network ${net.id}`, `${net.type} ${net.id}`));
            name.append(title);
            if (progress.has(net)) {
                const { share, text } = progress.get(net);
                const bar = element("span", "iterations-bar");
                bar.append(element("span"));
                bar.firstChild.style.width = `${100 * share}%`;
                bar.title = "Compared to the furthest network of this kind";
                title.append(element("span", "", text));
                name.append(bar);
            }
            if (flags.has(net)) {
                const note = element("span", "iterations-flags", `\u26a0\ufe0e ${flagTitles(net).join(", ")}`);
                note.title = flags.get(net).map(({ reason }) => reason).join(" ");
                name.append(note);
            }
            row.append(name);
            const lists = iterations.get(net);
            columns.filter((column) => lists[column]?.length).forEach((column) => {
                const cell = element("div", "iterations-cell");
                const earlier = lists[column - 1] || [];
                cell.append(...lists[column].map((node) => nodeElement(node,
                    earlier.find(({ id }) => id === node.parent_id) || earlier.find((other) => !other.failed), net, columnWidth)));
                put(row, cell, column);
            });
            return row;
        }

        const drawn = new Map();
        let drawnColumns = "";
        function render() {
            const from = Math.max(0, Math.floor(table.scrollLeft / columnWidth) - 1);
            const to = Math.min(nColumns, Math.ceil((table.scrollLeft + table.clientWidth - names) / columnWidth) + 1);
            const columns = Array.from({ length: to - from }, (_, i) => from + i);
            if (drawnColumns !== `${from}-${to}`) {
                drawnColumns = `${from}-${to}`;
                drawn.forEach((row) => row.remove());
                drawn.clear();
                axis.replaceChildren(element("div", "iterations-name", "Iteration"));
                columns.forEach((column) => put(axis, element("span", "", String(column)), column));
            }
            const [top, bottom] = [table.scrollTop - 200, table.scrollTop + table.clientHeight + 200];
            // The first row that ends below the top of the view.
            let [low, high] = [0, rows.length];
            while (low < high) {
                const middle = (low + high) >> 1;
                if (rows[middle].top + rows[middle].height < top) low = middle + 1;
                else high = middle;
            }
            const wanted = new Set();
            for (let i = low; i < rows.length && rows[i].top < bottom; i++) wanted.add(rows[i]);
            drawn.forEach((box, row) => {
                if (wanted.has(row)) return;
                box.remove();
                drawn.delete(row);
            });
            wanted.forEach((row) => {
                if (drawn.has(row)) return;
                const box = row.group ? groupRow(row, columns) : networkRow(row, columns);
                box.style.top = `${row.top}px`;
                box.style.height = `${row.height}px`;
                page.append(box);
                drawn.set(row, box);
            });
        }
        render();
        table.onscroll = render;
    }

    // ------------------------------------------------------------- Details

    // The fields to show first; "All fields" has the rest.
    const FACTS = {
        Network: [["Role", "role"], ["Trial maker", "trial_maker_id"], ["Chain type", "chain_type"],
            ["Participant", "participant_id"], ["Block", "block"], ["Nodes", "n_alive_nodes"],
            ["Trials per node", "trials_per_node"], ["Target number of trials", "target_n_trials"],
            ["Definition", "definition"], ["Created", "creation_time"]],
        Node: [["Network", "network_id"], ["Participant", "participant_id"], ["Position in chain", "degree"],
            ["Definition", "definition"], ["Target number of trials", "target_n_trials"], ["Created", "creation_time"]],
        Trial: [["Answer", "answer"], ["Participant", "participant_id"], ["Node", "node_id"],
            ["Definition", "definition"], ["Score", "score"], ["Seconds taken", "time_taken"], ["Created", "creation_time"]],
        Participant: [["Status", "status"], ["Progress", "progress"], ["Created", "creation_time"], ["Finished", "end_time"]]
    };

    function element(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text != null) node.textContent = text;
        return node;
    }

    function recordTitle(record) {
        const kind = record.object_type;
        if (kind === "Vector") return `Vector ${record.id}: node ${record.origin_id} → ${record.destination_id}`;
        const name = ["Network", "Node", "Participant"].includes(kind) ? kind : record.type || kind;
        return `${isSource(record) ? "Source" : name} ${record.id}`;
    }

    function factList(record) {
        const list = element("dl");
        const add = (label, content) => {
            const value = element("dd");
            value.append(content);
            list.append(element("dt", "", label), value);
        };
        if (record.object_type === "Trial") add("Status", trialStatus(record));
        else if (record.failed) add("Status", "Failed");
        if (record.failed_reason) add("Reason", record.failed_reason);
        (FACTS[record.object_type] || [["Created", "creation_time"]]).forEach(([label, key]) => {
            const value = record[key];
            if (value == null || value === "" || (typeof value === "object" && !Object.keys(value).length)) return;
            if (key === "participant_id" && hasServer) {
                const link = element("a", "", String(value));
                link.href = `/dashboard/participants?participant_id=${encodeURIComponent(value)}`;
                add(label, link);
            } else if (key === "progress") {
                add(label, `${Math.round(100 * value)}%`);
            } else {
                add(label, typeof value === "object" ? JSON.stringify(value) : String(value));
            }
        });
        return list;
    }

    function allFields(record, summary) {
        const section = element("details");
        const text = element("pre");
        section.append(element("summary", "", summary), text);
        section.addEventListener("toggle", () => {
            text.textContent = JSON.stringify(record, null, 2);
        }, { once: true });
        return section;
    }

    /** What the plot connects to a node or trial. */
    function connectedTo(record) {
        const participantsOf = (trials, node) => [...new Set(trials.map((t) => trialParticipant(t, node)))]
            .map((id) => participants.get(id)).filter(Boolean);
        if (record.object_type === "Trial") return participantsOf([record], {});
        if (record.object_type !== "Node") return [];
        const vectors = (vectorsByNetwork.get(record.network_id) || [])
            .filter((vector) => [vector.origin_id, vector.destination_id].includes(record.id));
        return [...vectors, ...participantsOf(trialsByNode.get(record.id) || [], record)];
    }

    /** The experiment's own picture of an object, such as a trial's page. */
    function preview(record) {
        const box = element("div", "node-details");
        if (!hasServer) {
            box.textContent = "Previews are not available in this copy.";
            return box;
        }
        fetch(`/dashboard/node_details/${record.object_type}/${record.id}`)
            .then((response) => (response.ok ? response.text() : Promise.reject(new Error(response.statusText))))
            // jQuery also runs the scripts that a preview brings along.
            .then((html) => { if (html.trim()) window.jQuery(box).html(html); })
            .catch(() => { box.textContent = "The preview could not be loaded."; });
        return box;
    }

    function hideDetails() {
        table.querySelector(".is-selected")?.classList.remove("is-selected");
        details.hidden = true;
        details.replaceChildren();
    }

    function showRecord(record) {
        hideDetails();
        const connected = connectedTo(record);

        const header = element("header");
        const close = element("button", "btn-close");
        close.type = "button";
        close.setAttribute("aria-label", "Close");
        close.addEventListener("click", () => { network?.unselectAll(); hideDetails(); });
        header.append(element("h2", "", recordTitle(record)), close);
        details.append(header);
        if (flags.has(record)) {
            const reasons = element("ul", "network-reasons");
            reasons.append(...flags.get(record).map(({ kind, reason }) => {
                const item = element("li", "", ` ${reason}`);
                item.prepend(element("strong", "", `${FLAGS[kind][0]}.`));
                return item;
            }));
            details.append(reasons);
        }
        details.append(factList(record), preview(record), allFields(record, "All fields"));

        if (connected.length) {
            details.append(element("h3", "", "Connected"));
            connected.forEach((other) => details.append(allFields(other, recordTitle(other))));
        }
        details.hidden = false;
        details.scrollTop = 0;
    }

    /** Shows what was selected in the plot. */
    function showDetails({ nodes, edges, pointer }) {
        // A click on a shape also selects its lines.
        const record = records.get(nodes.length ? nodes[0] : edges[0]);
        hideDetails();
        if (!record) return;
        showRecord(record);

        // On wide screens the panel covers the plot's right side.
        const covered = pointer.DOM.x + 60 - (frame.clientWidth - details.offsetWidth);
        if (getComputedStyle(details).position === "absolute" && covered > 0) {
            const { x, y } = network.getViewPosition();
            network.moveTo({ position: { x: x + covered / network.getScale(), y } });
        }
    }

    // ------------------------------------------------------------ Controls

    function drawSoon() {
        clearTimeout(drawSoon.timer);
        drawSoon.timer = setTimeout(draw, 150);
    }

    function zoom(factor) {
        network?.moveTo({ scale: Math.min(4, Math.max(0.02, network.getScale() * factor)) });
    }

    // The address can restrict which networks the server sends.
    const sent = new Set(structure.networks.map((net) => String(net.id)));
    document.querySelectorAll(".network-input").forEach((input) => {
        if (!sent.has(input.value)) {
            input.checked = false;
            input.disabled = true;
        }
    });

    byId("search").addEventListener("input", drawSoon);
    byId("max-networks").addEventListener("input", drawSoon);
    byId("order").addEventListener("change", draw);
    byId("sortBy").addEventListener("change", () => {
        // IDs start with the first network, counts with the largest.
        byId(byId("sortBy").value === "network_id" ? "order-asc" : "order-desc").checked = true;
        draw();
    });
    document.querySelectorAll(".network-input, .network-role").forEach((input) => input.addEventListener("change", draw));
    [["networks-all", true], ["networks-none", false]].forEach(([id, checked]) => {
        byId(id).addEventListener("click", () => {
            document.querySelectorAll(".network-input:not(:disabled)").forEach((input) => { input.checked = checked; });
            draw();
        });
    });
    byId("network-contents").addEventListener("change", (event) => event.currentTarget.submit());
    // The address keeps the view, so that it survives a reload.
    byId(window.location.hash === "#iterations" ? "view-iterations" : "view-tiles").checked = true;
    byId("view").addEventListener("change", () => {
        window.location.replace(byId("view-iterations").checked ? "#iterations" : "#tiles");
        draw();
    });
    window.addEventListener("resize", () => { if (byId("view-iterations").checked) drawSoon(); });
    byId("zoom-in").addEventListener("click", () => zoom(1.25));
    byId("zoom-out").addEventListener("click", () => zoom(0.8));
    byId("zoom-fit").addEventListener("click", () => network && fitAll());

    new MutationObserver(draw).observe(document.documentElement, { attributeFilter: ["data-bs-theme"] });

    listFlags();
    // Text is measured and painted on a canvas, which does not wait for fonts.
    Promise.resolve(document.fonts?.load(`14px ${FONT}`)).catch(() => {}).then(draw);
})();
