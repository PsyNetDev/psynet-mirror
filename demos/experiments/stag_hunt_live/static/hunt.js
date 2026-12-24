import { Meadow } from "/static/meadow.js";

const KEYS = {
  arrowup: [0, -1], w: [0, -1],
  arrowdown: [0, 1], s: [0, 1],
  arrowleft: [-1, 0], a: [-1, 0],
  arrowright: [1, 0], d: [1, 0],
};
// How long the status names the latest catch.
const NEWS_SECONDS = 2.5;

export function activate({ root, config, psynet }) {
  let status = root.querySelector("#hunt-status");
  let live = psynet.liveGame;
  if (!live.hasGame) {
    return;
  }
  let { meadow: rules } = config;
  let canvas = root.querySelector("#hunt-meadow");
  let scores = root.querySelector("#hunt-scores");
  let meadow = new Meadow(canvas, rules);
  let view = null;
  let seen = null;
  let news = "";
  let newsUntil = 0;

  live.predict((predicted, type, message) => {
    if (type === "go") {
      predicted.target = [message.x, message.y];
    }
  });

  function go([x, y]) {
    let inside = [x, y].every((at) => at >= 0 && at < rules.size);
    if (live.playing && inside && String([x, y]) !== String(live.predictedView().target)) {
      live.send("go", { x, y });
    }
  }

  psynet.addPageEventListener(canvas, "pointerdown", (event) => {
    let box = canvas.getBoundingClientRect();
    let square = meadow.squareAt(event.clientX - box.left, event.clientY - box.top);
    if (square !== null) {
      go(square);
    }
  });

  psynet.addPageEventListener(document, "keydown", (event) => {
    let direction = KEYS[event.key.toLowerCase()];
    if (direction === undefined || view === null || event.ctrlKey || event.metaKey || event.altKey) {
      return;
    }
    event.preventDefault();
    // Holding a key keeps the target a step ahead of the hunter.
    let [x, y] = view.hunters[live.player];
    go([x + direction[0], y + direction[1]]);
  });

  function name(number) {
    return live.players[number]?.label ?? `Player ${number + 1}`;
  }

  function newsText({ animal, hunters }) {
    if (animal === "stag") {
      return hunters.includes(live.player) ? "Together! You caught the stag." : "The others caught the stag.";
    }
    return hunters[0] === live.player ? "You caught a rabbit." : `${name(hunters[0])} caught a rabbit.`;
  }

  function showScores() {
    let items = view.points.map((points, number) => {
      let item = document.createElement("li");
      item.className = "psynet-stage-pill";
      let dot = document.createElement("span");
      dot.className = "hunt-dot";
      dot.style.background = meadow.playerColors[number];
      item.append(dot, `${name(number)}: ${points}`);
      return item;
    });
    scores.replaceChildren(...items);
  }

  function showStatus() {
    let text = live.ended
      ? "Time's up!"
      : !live.playing
        ? "Waiting for the other hunter"
        : performance.now() < newsUntil
          ? news
          : "Rabbit alone, or stag together?";
    if (status.textContent !== text) {
      status.textContent = text;
    }
  }

  live.onChange(() => {
    view = live.predictedView();
    if (view === null) {
      return;
    }
    let caught = seen !== null && view.latest.number > seen;
    seen = view.latest.number;
    if (caught) {
      news = newsText(view.latest);
      newsUntil = performance.now() + NEWS_SECONDS * 1000;
    }
    meadow.useColors(live.players, view.hunters.length);
    meadow.show(view, live.player, caught);
    showScores();
  });
  live.showTimeLeft(root.querySelector("#hunt-time"));
  meadow.view.start((seconds) => {
    meadow.tick(seconds);
    showStatus();
  });
  if (!meadow.view.drawn) {
    let message = document.createElement("p");
    message.className = "psynet-stage-pill";
    message.textContent = "This game needs 3D graphics, which are switched off in your browser.";
    scores.before(message);
  }

  return () => meadow.view.stop();
}
