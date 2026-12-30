const path = require("path");
const { test, expect } = require("./fixtures");
const { startExperiment, stopExperiment } = require("./psynetHarness");

const DASHBOARD_CREDENTIALS = { username: "playwright", password: "playwright-dashboard" };

test.use({ httpCredentials: DASHBOARD_CREDENTIALS });

// Changes what the server wrote into a page.
async function replaceInPage(page, url, replacements) {
  await page.route(url, async (route) => {
    const response = await route.fetch();
    const body = replacements.reduce(
      (html, [pattern, text]) => html.replace(pattern, () => text),
      await response.text()
    );
    await route.fulfill({ response, body });
  });
}

// PsyNet's base/dashboard.html loads jQuery 4 and Bootstrap 5 for every page.
// The checks share one experiment and assert softly, so each broken widget is
// reported.
test("dashboard widgets", { tag: "@both" }, async ({ page }) => {
  const { proc, urlPromise } = startExperiment(path.resolve("demos/experiments/trial"), {
    env: {
      dashboard_user: DASHBOARD_CREDENTIALS.username,
      dashboard_password: DASHBOARD_CREDENTIALS.password
    }
  });
  try {
    const origin = new URL(await urlPromise).origin;

    // Phones and tablets run this spec too, and hide the menu until asked.
    await page.setViewportSize({ width: 1280, height: 800 });

    await test.step("menu", async () => {
      await page.goto(`${origin}/dashboard/data`);
      const menu = page.locator("#dashboard-navigation");
      await expect.soft(menu.locator("[aria-current=page]")).toHaveText("Basic data");
      const table = menu.getByRole("link", { name: "ExperimentConfig", exact: true });
      await expect.soft(table).toBeHidden();
      await menu.locator("summary", { hasText: "Database" }).click();
      await expect.soft(table).toBeVisible();
      // Read the page rather than open it: it loads DataTables from a CDN.
      const response = await page.request.get(await table.evaluate((link) => link.href));
      expect.soft(await response.text()).toMatch(/aria-current="page">ExperimentConfig</);
    });

    // A page that loads a second Bootstrap bundle toggles the menu twice, so
    // it never opens.
    await test.step("menu on a phone", async () => {
      await page.setViewportSize({ width: 390, height: 844 });
      await page.goto(`${origin}/dashboard/data`);
      const menu = page.locator("#dashboard-navigation");
      await expect.soft(menu).toBeHidden();
      await page.getByRole("button", { name: "Menu", exact: true }).click();
      await expect.soft(menu).toBeVisible();
      await page.setViewportSize({ width: 1280, height: 800 });
    });

    // Bootstrap 5 escapes tooltip HTML unless the element sets data-bs-html.
    await test.step("timeline module tooltip and details", async () => {
      await page.goto(`${origin}/dashboard/timeline`);
      const module = page.locator(".timeline-module").first();
      await module.hover();
      await expect.soft(page.locator(".tooltip-inner b")).toHaveText("word_ratings");
      await module.click();
      await expect.soft(page.locator("#element-details")).toContainText("Module: word_ratings");
    });

    await test.step("timeline spending limits", async () => {
      await page.goto(`${origin}/dashboard/timeline`);
      await page.getByRole("button", { name: "Change limits" }).click();
      await page.locator("#soft-max-experiment-payment").fill("12.5");
      await page.getByRole("button", { name: "Save limits" }).click();
      await expect.soft(page.locator("#spending-text")).toContainText("of $12.50 spent");
    });

    // The first values can take a minute, so the page gets four of its own.
    await test.step("resources plots", async () => {
      const minute = 60 * 1000;
      const start = Date.now() - 4 * minute;
      const data = {
        time: [0, 1, 2, 3].map((i) => start + i * minute),
        cpu: [10, 20, 30, 97],
        memory: [40, 41, 42, 43],
        disk: [80, 80, 80, 80],
        participants: [0, 1, 2, 3],
        requests: [0, 5, 9, 12],
        response_time: [null, 0.05, 0.05, 0.06]
      };
      await replaceInPage(page, "**/dashboard/resources", [
        [/window\.resourceData = .*;/, `window.resourceData = ${JSON.stringify(data)};`]
      ]);
      await page.goto(`${origin}/dashboard/resources`);
      const cpu = page.locator("[data-measure=cpu]");
      await expect.soft(page.locator(".resource-line")).toHaveCount(6);
      await expect.soft(cpu.locator(".resource-value strong")).toHaveText("97%");
      await expect.soft(cpu.locator(".resource-warning")).toHaveText("Above 95%");
      // The arrow keys read earlier values off all plots.
      await cpu.locator("svg").focus();
      await page.keyboard.press("ArrowLeft");
      await page.keyboard.press("ArrowLeft");
      await expect.soft(cpu.locator(".resource-value strong")).toHaveText("30%");
      await expect.soft(page.locator("[data-measure=participants] .resource-value strong")).toHaveText("2");
    });

    // The demo has no networks until someone takes part, so the page gets one.
    await test.step("networks", async () => {
      const structure = {
        networks: [{ id: 1, object_type: "Network", type: "TestNetwork", role: "default" }],
        nodes: [{ id: 1, object_type: "Node", type: "TestSource", network_id: 1, participant_id: null }],
        infos: [{ id: 1, object_type: "Trial", type: "TestTrial", network_id: 1, origin_id: 1, participant_id: 4, answer: "blue", complete: true, finalized: true }],
        vectors: [],
        participants: [{ id: 4, object_type: "Participant", status: "approved" }],
        trans: []
      };
      await replaceInPage(page, "**/dashboard/monitoring", [
        [/const network_structure = .*;/, `const network_structure = ${JSON.stringify(structure)};`],
        ['network-ids">', 'network-ids"><label><input class="network-input" type="checkbox" value="1" checked>1</label>']
      ]);
      await page.goto(`${origin}/dashboard/monitoring`);
      const canvas = page.locator("#mynetwork canvas");
      await expect.soft(canvas).toBeVisible();
      await expect.soft(page.locator("#network-count")).toHaveText("1 network");
      // The only trial is right of the middle, in the plot's first row.
      const { width } = await canvas.boundingBox();
      await canvas.click({ position: { x: width / 2 + 96, y: 170 } });
      const details = page.locator("#network-details");
      await expect.soft(details.locator("h2")).toHaveText("TestTrial 1");
      await expect.soft(details).toContainText("blue");
      await expect.soft(details.getByRole("link", { name: "4" })).toHaveAttribute("href", /participant_id=4/);
      await page.locator("#search").fill("nothing has this name");
      await expect.soft(page.locator("#network-empty")).toBeVisible();
    });

    // Four chains have four nodes, and the fifth has only its source. Trials
    // fail in the first network, in the second its participant has left one
    // open, the third belongs to a participant who failed, and nodes fail in
    // the fourth.
    await test.step("networks by iteration", async () => {
      const networks = [1, 2, 3, 4, 5].map((id) => ({
        id, object_type: "Network", type: "TestNetwork", role: "default", trial_maker_id: "chains", full: false,
        participant_id: id === 3 ? 3 : null
      }));
      const nodes = networks.flatMap(({ id }) =>
        Array.from({ length: id === 5 ? 1 : 4 }, (_, degree) => ({
          id: 10 * id + degree, object_type: "Node", type: "TestNode", network_id: id, degree,
          definition: `{'word': ${degree ? "'cat'" : "None"}, 'number': ${degree < 2 ? 9851700 : 9851700 + degree}}`
        }))
      );
      nodes.push(...[91, 92].map((id) => ({ ...nodes.at(-2), id, degree: 3, failed: true })));
      const trial = (id, network, state) => ({
        id, object_type: "Trial", type: "TestTrial", network_id: network, origin_id: 10 * network, participant_id: network, ...state
      });
      const failed = { failed: true, complete: true };
      const infos = [
        ...[1, 2, 3].map((id) => trial(id, 1, failed)),
        trial(4, 2, { failed: false, complete: false }),
        ...[5, 6, 7].map((id) => trial(id, 3, failed))
      ];
      const participants = [1, 2, 3].map((id) => ({ id, object_type: "Participant", status: "approved", failed: id === 3 }));
      const structure = { networks, nodes, infos, vectors: [], participants, trans: [] };
      const boxes = networks.map(({ id }) => `<label><input class="network-input" type="checkbox" value="${id}" checked>${id}</label>`);
      await replaceInPage(page, "**/dashboard/monitoring", [
        [/const network_structure = .*;/, `const network_structure = ${JSON.stringify(structure)};`],
        ['network-ids">', `network-ids">${boxes.join("")}`]
      ]);
      await page.goto(`${origin}/dashboard/monitoring`);
      await page.locator("label[for=view-iterations]").click();
      const table = page.locator("#network-iterations");
      await expect.soft(table.locator(".iterations-count").last()).toContainText("4 of 5");
      await expect.soft(table.getByRole("button", { name: "13", exact: true })).toBeVisible();
      await expect.soft(table.getByText("9851703").first()).toBeVisible();
      // The new word stands out, but not the number, which is as before.
      const second = table.locator(".iteration-node", { has: page.getByRole("button", { name: "11", exact: true }) });
      await expect.soft(second.locator(".is-same")).toHaveText("9851700");
      await expect.soft(page.locator(".network-flag")).toHaveText([
        "Slow growth 1", "Failed nodes 1", "Failed trials 1", "Abandoned trials 1"
      ]);
      // The slow network is flagged, and the flag limits the page to it.
      await page.getByRole("button", { name: "Slow growth 1" }).click();
      await expect.soft(page.locator("#network-count")).toHaveText("1 of 5 networks");
      await table.getByRole("button", { name: "Network 5" }).click();
      await expect.soft(page.locator("#network-details")).toContainText("Is at iteration 0");
    });
  } finally {
    await stopExperiment(proc);
  }
});
