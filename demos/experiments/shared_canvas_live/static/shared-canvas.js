import { Island } from "/static/island.js";
import { advance } from "/static/moves.js";
import { clamp } from "/static/packages/psynet/scripts/scene-3d.js";

// The page sends a move about 30 times a second while its player is moving.
const SECONDS_PER_MOVE = 1 / 30;

const KEYS = {
  arrowleft: [-1, 0],
  arrowright: [1, 0],
  arrowup: [0, -1],
  arrowdown: [0, 1],
  a: [-1, 0],
  d: [1, 0],
  w: [0, -1],
  s: [0, 1],
};

function isMoving(player) {
  return player.vx !== 0 || player.vy !== 0;
}

// Places each player between two tick views.
function interpolate(a, b, fraction) {
  let players = b.players.map((to, player) => {
    let from = a.players[player];
    return {
      ...to,
      x: from.x + (to.x - from.x) * fraction,
      y: from.y + (to.y - from.y) * fraction,
    };
  });
  return { ...b, players: players };
}

export function activate({ root, config, psynet }) {
  let status = root.querySelector("#canvas-status");
  let live = psynet.liveGame;
  if (!live.hasGame) {
    // Without a game there's nothing to animate, so the page doesn't start
    // its drawing loop.
    return;
  }
  let rules = config.canvas_rules;
  let canvas = root.querySelector("#canvas");
  let island = new Island(canvas, rules);
  // Where a finger or the mouse is held, in the game's pixels.
  let target = null;
  let scores = root.querySelector("#canvas-scores");
  let shownScores = null;
  let held = new Set();
  let direction = [0, 0];
  // Seconds the player has moved since the page last sent a move.
  let pending = 0;
  // The view the page last drew.
  let shown = null;
  let lastFrame = null;

  live.predict((view, type, message) => {
    if (type === "move") {
      advance(rules, view, live.player, message.dx, message.dy, message.seconds);
    }
  });
  live.interpolate(interpolate);

  psynet.addPageEventListener(window, "keydown", (event) => {
    // Leave shortcuts such as Cmd+S alone. Their keyup may never arrive.
    if (event.metaKey || event.ctrlKey || event.altKey) {
      return;
    }
    // Chrome's autofill sends keydown events without a key.
    let key = (event.key || "").toLowerCase();
    if (KEYS[key]) {
      held.add(key);
      event.preventDefault();
    }
  });
  psynet.addPageEventListener(window, "keyup", (event) => {
    held.delete((event.key || "").toLowerCase());
  });
  psynet.addPageEventListener(window, "blur", () => held.clear());

  function aim(event) {
    let box = canvas.getBoundingClientRect();
    target = island.positionAt(event.clientX - box.left, event.clientY - box.top) ?? target;
  }
  psynet.addPageEventListener(canvas, "pointerdown", (event) => {
    canvas.setPointerCapture(event.pointerId);
    aim(event);
  });
  psynet.addPageEventListener(canvas, "pointermove", (event) => target && aim(event));
  psynet.addPageEventListener(canvas, "pointerup", () => (target = null));
  psynet.addPageEventListener(canvas, "pointercancel", () => (target = null));

  // The player heads for the finger, in one of the eight directions of the keys.
  function targetDirection() {
    let me = shown.players[live.player];
    return [target[0] - me.x, target[1] - me.y].map((distance) =>
      Math.abs(distance) > rules.player_radius ? Math.sign(distance) : 0
    );
  }

  function heldDirection() {
    if (target !== null && shown !== null) {
      return targetDirection();
    }
    let dx = 0;
    let dy = 0;
    for (let key of held) {
      dx += KEYS[key][0];
      dy += KEYS[key][1];
    }
    return [clamp(dx, -1, 1), clamp(dy, -1, 1)];
  }

  function sendMove() {
    if (pending > 0) {
      live.send("move", { dx: direction[0], dy: direction[1], seconds: pending });
    }
    pending = 0;
  }

  // Counts the time the player moves, and sends it as a move about 30 times
  // a second, and once more when they come to rest.
  function move(elapsed) {
    let next = heldDirection();
    if (next[0] !== direction[0] || next[1] !== direction[1]) {
      sendMove();
      direction = next;
    }
    if (!live.playing || shown === null) {
      pending = 0;
      return;
    }
    let keysHeld = direction[0] !== 0 || direction[1] !== 0;
    if (keysHeld || isMoving(shown.players[live.player])) {
      pending = Math.min(rules.longest_move, pending + elapsed);
      if (pending >= SECONDS_PER_MOVE) {
        sendMove();
      }
    } else {
      // The movement that brought the player to rest.
      sendMove();
    }
  }

  // The predicted view, plus the movement the page hasn't sent yet.
  function shownView() {
    let view = live.predictedView();
    if (view === null || pending === 0) {
      return view;
    }
    view = structuredClone(view);
    advance(rules, view, live.player, direction[0], direction[1], pending);
    return view;
  }

  function showScores(view) {
    let key = view.players.map((player) => player.coins).join();
    if (key === shownScores) {
      return;
    }
    shownScores = key;
    scores.replaceChildren(
      ...view.players.map((player, number) => {
        let item = document.createElement("li");
        item.className = "psynet-stage-pill";
        let swatch = document.createElement("span");
        swatch.className = "canvas-swatch";
        swatch.style.background = island.colors[number];
        // "You", or the player's pseudonym, as the group's other pages show them.
        let name = live.players[number]?.label ?? `Player ${number + 1}`;
        item.append(swatch, `${name}: ${player.coins}`);
        return item;
      })
    );
  }

  // The page draws about 60 times a second, so it changes text only when the
  // text has changed.
  function setText(element, text) {
    if (element.textContent !== text) {
      element.textContent = text;
    }
  }

  live.showStatus(status, () => "Collect the coins!");

  live.showTimeLeft(root.querySelector("#canvas-time"));

  function frame(_, now) {
    let elapsed = lastFrame === null ? 0 : (now - lastFrame) / 1000;
    lastFrame = now;
    move(elapsed);
    shown = shownView();
    // The view is null before the first view.
    if (shown !== null) {
      // The player's own figure is where the page predicts it, and the others
      // where the server had them a moment ago.
      let others = live.interpolatedView() || shown;
      let players = others.players.map((player, number) =>
        number === live.player ? shown.players[number] : player
      );
      island.useColors(live.players, players.length);
      island.show(players, live.player, shown.coins, elapsed);
      showScores(shown);
    }
  }
  island.view.start(frame);

  return () => island.view.stop();
}
