const path = require("path");
const { test, expect } = require("./fixtures");
const { startExperiment, stopExperiment } = require("./psynetHarness");

const DASHBOARD_CREDENTIALS = { username: "playwright", password: "playwright-dashboard" };

test.use({ httpCredentials: DASHBOARD_CREDENTIALS });

// PsyNet's dashboard pages extend Dallinger's dashboard, which loads jQuery 4
// and Bootstrap 5. The checks share one experiment and assert softly, so each
// broken widget is reported.
test("dashboard widgets", { tag: "@both" }, async ({ page }) => {
  const { proc, urlPromise } = startExperiment(path.resolve("demos/experiments/trial"), {
    env: {
      dashboard_user: DASHBOARD_CREDENTIALS.username,
      dashboard_password: DASHBOARD_CREDENTIALS.password
    }
  });
  try {
    const origin = new URL(await urlPromise).origin;

    // A page that loads a second Bootstrap bundle toggles each dropdown twice,
    // so it never opens.
    await test.step("Basic data Database dropdown", async () => {
      await page.goto(`${origin}/dashboard/data`);
      await page.locator(".dropdown-toggle", { hasText: "Database" }).click();
      await expect.soft(page.locator(".dropdown-menu.show")).toBeVisible();
    });

    // Bootstrap 5 escapes tooltip HTML unless the element sets data-bs-html.
    await test.step("timeline module tooltip", async () => {
      await page.goto(`${origin}/dashboard/timeline`);
      await page.locator(".progress.modules").first().click();
      await expect.soft(page.locator(".tooltip-inner b")).toHaveText("word_ratings");
    });

    // The page script fills in the window's start and end times once it has
    // set up the range inputs and drawn the plot.
    await test.step("resources dashboard range", async () => {
      await page.goto(`${origin}/dashboard/resources`);
      await expect.soft(page.locator("#range-from")).toBeVisible();
      await expect.soft(page.locator("#range-to")).toBeVisible();
      await expect.soft(page.locator("#min")).not.toBeEmpty();
      await expect.soft(page.locator("#max")).not.toBeEmpty();
    });
  } finally {
    await stopExperiment(proc);
  }
});

test("graph dashboard follows growth and lets you inspect earlier generations", { tag: "@both" }, async ({ page }) => {
  const { proc, urlPromise } = startExperiment(path.resolve("tests/experiments/graph_network_changes"), {
    env: { dashboard_user: DASHBOARD_CREDENTIALS.username, dashboard_password: DASHBOARD_CREDENTIALS.password }
  });
  try {
    const origin = new URL(await urlPromise).origin;
    // Simulate an edge arriving one read before its new endpoint. Initial
    // rendering must still succeed so the next refresh can show both.
    await page.route("**/scripts/dashboard_graph_chain.js", async route => {
      const response = await route.fetch();
      const earlyEdge = "window.graphChainDashboard.data.populations[0].edges.push({origin:1, target:4, first_generation:1, last_generation:null});";
      await route.fulfill({ response, body: `${earlyEdge}\n${await response.text()}` });
    });
    // Start at a known size even on projects with a mobile viewport.
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${origin}/dashboard/trial_maker?trial_maker_id=growing_grid`);
    const change = page.locator("#graph-chain-change");
    await expect(change).toHaveText("The initial network.");
    // Replay a later snapshot through the normal refresh path, without waiting for bots.
    const data = await page.evaluate(() => window.graphChainDashboard.data);
    const [initial] = data.populations;
    expect(initial.edges.some(edge => edge.target === 4)).toBe(true);
    data.populations.push({ ...initial, number: 1, label: "A & B" });
    const growing = structuredClone(initial);
    data.populations[0] = growing;
    for (let id = 4; id <= 12; id++) {
      growing.vertices.push({ id, first_generation: 1, last_generation: null });
      if (id > 4) growing.edges.push({ origin: 1, target: id, first_generation: 1, last_generation: null });
      growing.nodes.push({ ...initial.nodes[1], vertex_id: id, generation: 1 });
    }
    growing.planned_generations.push(1);
    growing.max_generation = 1;
    growing.nodes[0].network_failed = true;
    growing.nodes[0].status = "failed";
    // Vertex 1 has supplied generation 0, but its repeat blocks generation 1.
    Object.assign(growing.nodes.find(n => n.vertex_id === 1), {
      status: "waiting", output: "done", waiting_for: { incoming: [], repeats: 1 }
    });
    Object.assign(growing.nodes.find(n => n.vertex_id === 4), {
      status: "waiting", waiting_for: { incoming: [1], unplanned: true }
    });
    // Vertex 2 also has a repeat, but retired at generation 1. The planner
    // needs 1 and 5, not 2, before it can plan generation 2.
    growing.vertices.find(v => v.id === 2).last_generation = 1;
    Object.assign(growing.nodes.find(n => n.vertex_id === 2), {
      status: "waiting", output: "done", waiting_for: { incoming: [], repeats: 1 }
    });
    growing.unfinished_vertices = { 1: [1, 5] };
    // In the other population, only the repeat without a stored output blocks planning.
    data.waits_for_previous_generation = true;
    const [waiting, pending, stored] = initial.nodes;
    Object.assign(waiting, { status: "waiting", waiting_for: { incoming: [], unplanned: true } });
    for (const node of [pending, stored]) {
      Object.assign(node, { status: "waiting", waiting_for: { incoming: [], repeats: 1 } });
    }
    stored.output = "done";
    data.populations[1].unfinished_vertices = { 0: [pending.vertex_id] };
    // Vertex 1 failed at generation 1 and will be replaced from generation 0,
    // which is what holds vertex 0 up. Only the plan holds vertex 2 up.
    const retrying = { ...initial, number: 2, label: "Retrying", max_generation: 1, planned_generations: [1], unfinished_vertices: { 1: [] } };
    const node = (vertex_id, generation, fields) => ({ ...initial.nodes[0], vertex_id, generation, output: null, waiting_for: null, ...fields });
    retrying.nodes = [
      node(1, 0, { status: "collecting" }),
      node(1, 1, { status: "failed", network_failed: false, replaced_from_generation: 0 }),
      node(0, 1, { status: "waiting", waiting_for: { incoming: [1] } }),
      node(2, 1, { status: "waiting", output: "done", waiting_for: { incoming: [], unplanned: true } })
    ];
    data.populations.push(retrying);
    await page.route("**/dashboard/trial_maker/data?*", route => route.fulfill({ json: data }));

    const live = page.locator("#graph-chain-live");
    const population = page.locator("#graph-chain-population");
    await live.uncheck();
    await expect(population).toBeVisible();
    await live.check();
    await expect(change).toContainText("added vertices 4");
    await expect(change).toContainText("1→4");
    // The graph itself, not just its table, must show the new vertices.
    const canvas = page.locator("#graph-chain-canvas");
    const fitsCanvas = () => canvas.evaluate(el => {
      const cy = el._cyreg.cy;
      if (cy.getElementById("v12").empty()) return false;
      const box = cy.nodes().renderedBoundingBox();
      return box.x1 >= 0 && box.y1 >= 0 && box.x2 <= cy.width() && box.y2 <= cy.height();
    });
    await expect.poll(fitsCanvas).toBe(true);
    const graphWidth = () => canvas.evaluate(el => el._cyreg.cy.width());
    const initialWidth = await graphWidth();
    await page.setViewportSize({ width: 800, height: 800 });
    await expect.poll(graphWidth).toBeLessThan(initialWidth);
    await expect.poll(fitsCanvas).toBe(true);
    // Replay Cytoscape's scroll zoom without depending on native wheel timing.
    const manual = await canvas.evaluate(el => {
      const cy = el._cyreg.cy;
      cy.zoom(cy.zoom() / 2);
      cy.emit("scrollzoom");
      return cy.zoom();
    });
    const narrowWidth = await graphWidth();
    await page.setViewportSize({ width: 1440, height: 900 });
    await expect.poll(graphWidth).toBeGreaterThan(narrowWidth);
    expect(await canvas.evaluate(el => el._cyreg.cy.zoom())).toBeCloseTo(manual);
    await expect(page.locator('td[data-vertex="0"][data-generation="1"]')).toHaveText("failed");
    const details = page.locator("#graph-chain-details");
    await page.locator('td[data-vertex="4"][data-generation="1"]').click();
    await expect(details).toContainText("vertex 1 at generation 0 (repeat pending)");
    await expect(details).toContainText("Still unfinished: vertex 5");
    await expect(details).not.toContainText("vertex 2 (repeat pending)");
    await details.getByRole("link", { name: "1", exact: true }).first().click();
    await expect(details).toContainText("Waiting for 1 repeat trial");
    await population.selectOption("1");
    await expect(change).toHaveText("The initial network.");
    await page.locator(`td[data-vertex="${waiting.vertex_id}"][data-generation="0"]`).click();
    await expect(details).toContainText(`vertex ${pending.vertex_id} (repeat pending)`);
    await expect(details).not.toContainText(`vertex ${stored.vertex_id} (repeat pending)`);
    await population.selectOption("2");
    const cell = (vertex, generation) => page.locator(`td[data-vertex="${vertex}"][data-generation="${generation}"]`);
    await cell(1, 1).click();
    await expect(details).toContainText("This node failed and will be replaced");
    await cell(0, 1).click();
    await expect(details).toContainText("Waiting on vertex 1 at generation 0");
    await expect(details).not.toContainText("Errors page");
    await cell(2, 1).click();
    await expect(details).toContainText("Monitor > Errors page");
    await population.selectOption("0");
    await live.check();
    await expect(change).toContainText("added vertices 4");
    await page.locator("#graph-chain-generation").press("Home");
    await expect(live).not.toBeChecked();
    await expect(change).toHaveText("The initial network.");
  } finally {
    await stopExperiment(proc);
  }
});
