const KEYS = {
  arrowup: "up",
  arrowdown: "down",
  arrowleft: "left",
  arrowright: "right",
  w: "up",
  s: "down",
  a: "left",
  d: "right",
};

// A move takes this many milliseconds to draw, a little less than a tick.
const MOVE_MS = 100;
// A mouthful of food fades out over this many milliseconds.
const EATEN_MS = 450;
// A swipe turns the snake once the finger has moved this many pixels.
const SWIPE = 24;

function drawGrass(context, board) {
  let size = board.square;
  context.fillStyle = "#e9f4df";
  context.fillRect(0, 0, board.size * size, board.size * size);
  context.fillStyle = "#e0eed3";
  for (let x = 0; x < board.size; x++) {
    for (let y = x % 2; y < board.size; y += 2) {
      context.fillRect(x * size, y * size, size, size);
    }
  }
}

function drawFood(context, board, [x, y]) {
  let size = board.square;
  // Emoji sit slightly high in their line box.
  context.fillText("🍎", (x + 0.5) * size, (y + 0.55) * size);
}

// The squares of a snake as it moves on from where it was, from 0 to 1. Every
// part follows the one ahead of it, so only the two ends change.
function movedBody(before, after, progress) {
  if (!before.length || !after.length || progress >= 1) {
    return after;
  }
  let between = (from, to) => from.map((value, i) => value + (to[i] - value) * progress);
  let head = between(before[0], after[0]);
  let grew = after.length > before.length;
  let body = [head, ...after.slice(1)];
  if (!grew) {
    let tail = after.at(-1);
    body.push(between(before.at(-1), tail));
  }
  return body;
}

function drawSnake(context, board, body, color, mine) {
  let size = board.square;
  let point = ([x, y]) => [(x + 0.5) * size, (y + 0.5) * size];
  context.lineCap = "round";
  context.lineJoin = "round";
  context.strokeStyle = color;
  context.lineWidth = size * 0.74;
  context.beginPath();
  context.moveTo(...point(body[0]));
  for (let square of body.slice(1)) {
    context.lineTo(...point(square));
  }
  context.stroke();
  // Heads are larger. The player's own has a white center and the others a
  // white ring.
  let circle = (radius, fill) => {
    context.fillStyle = fill;
    context.beginPath();
    context.arc(...point(body[0]), size * radius, 0, 2 * Math.PI);
    context.fill();
  };
  circle(0.5, color);
  circle(0.3, "#ffffff");
  if (!mine) {
    circle(0.18, color);
  }
}

// Each snake is drawn in its player's pseudonym colour, as their sticker in
// the scores shows it. The game's own colours are used instead when two
// players share a colour, or when the page doesn't know a player's, as on
// an anonymous page.
function snakeColors(board, players, count) {
  let colors = Array.from({ length: count }, (_, player) => players[player]?.css_color);
  if (colors.every(Boolean) && new Set(colors).size === count) {
    return { colors, pseudonyms: true };
  }
  return { colors: board.colors.slice(0, count), pseudonyms: false };
}

function draw(context, board, scene, now) {
  let { view, before, movedAt, eaten, me, colors } = scene;
  let progress = Math.min(1, (now - movedAt) / MOVE_MS);
  drawGrass(context, board);
  context.font = `${board.square * 0.85}px sans-serif`;
  context.textAlign = "center";
  context.textBaseline = "middle";
  for (let square of view.food) {
    drawFood(context, board, square);
  }
  view.snakes.forEach((snake, player) => {
    if (snake.body.length) {
      let body = movedBody(before?.snakes[player].body ?? [], snake.body, progress);
      drawSnake(context, board, body, colors[player], player === me);
    }
  });
  for (let { square, color, at } of eaten) {
    let done = (now - at) / EATEN_MS;
    if (done < 1) {
      context.globalAlpha = 1 - done;
      context.strokeStyle = color;
      context.lineWidth = board.square * 0.16;
      context.beginPath();
      context.arc(
        ...square.map((value) => (value + 0.5) * board.square),
        board.square * (0.5 + done),
        0,
        2 * Math.PI
      );
      context.stroke();
      context.globalAlpha = 1;
    }
  }
}

export function activate({ root, config, psynet }) {
  let status = root.querySelector("#snake-status");
  let live = psynet.liveGame;
  let board = config.snake_board;
  let canvas = root.querySelector("#snake-board");
  let context = canvas.getContext("2d");
  let calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  // What the board shows: the last view, the one before it, and mouthfuls.
  let scene = null;
  let frame = null;
  let game = root.querySelector("#snake-game");
  let scores = root.querySelector("#snake-scores");
  let shownScores = null;

  function turn(direction) {
    // The page doesn't show the reasons the game rejects a turn, such as a
    // turn back into the snake's neck: the turn just has no effect.
    let view = live.predictedView();
    let crashed = view !== null && view.snakes[live.player].body.length === 0;
    if (live.playing && !crashed) {
      live.send("turn", { direction });
    }
  }

  psynet.addPageEventListener(window, "keydown", (event) => {
    // Leave shortcuts such as Cmd+S alone.
    if (event.metaKey || event.ctrlKey || event.altKey) {
      return;
    }
    // Chrome's autofill sends keydown events without a key.
    let direction = KEYS[(event.key || "").toLowerCase()];
    if (direction) {
      event.preventDefault();
      if (!event.repeat) {
        turn(direction);
      }
    }
  });

  // One finger can turn the snake several times without lifting.
  let touch = null;
  psynet.addPageEventListener(canvas, "pointerdown", (event) => {
    touch = [event.clientX, event.clientY];
    canvas.setPointerCapture(event.pointerId);
  });
  psynet.addPageEventListener(canvas, "pointerup", () => (touch = null));
  psynet.addPageEventListener(canvas, "pointercancel", () => (touch = null));
  psynet.addPageEventListener(canvas, "pointermove", (event) => {
    if (touch === null) {
      return;
    }
    let dx = event.clientX - touch[0];
    let dy = event.clientY - touch[1];
    if (Math.max(Math.abs(dx), Math.abs(dy)) >= SWIPE) {
      touch = [event.clientX, event.clientY];
      if (Math.abs(dx) > Math.abs(dy)) {
        turn(dx > 0 ? "right" : "left");
      } else {
        turn(dy > 0 ? "down" : "up");
      }
    }
  });

  function showScores(view, { colors, pseudonyms }) {
    let key = JSON.stringify([
      view.snakes.map((snake) => [snake.food, snake.crashes]),
      colors,
      live.players.map((shown) => [shown.label, shown.you, shown.sticker_html]),
    ]);
    if (key === shownScores) {
      return;
    }
    shownScores = key;
    scores.replaceChildren(
      ...view.snakes.map((snake, player) => {
        let item = document.createElement("li");
        let shown = live.players[player];
        // The sticker shows the snake's colour, unless the snakes have the
        // game's own colours, which a swatch then shows.
        if (shown?.sticker_html) {
          let sticker = document.createElement("span");
          sticker.className = "snake-sticker";
          // PsyNet escapes the sticker's HTML on the server.
          sticker.innerHTML = shown.sticker_html;
          item.append(sticker);
        }
        if (!pseudonyms) {
          let swatch = document.createElement("span");
          swatch.className = "snake-swatch";
          swatch.style.background = colors[player];
          item.append(swatch);
        }
        // The stickers show who's who, so only the player's own row says so
        // ("You"). The others' pseudonyms are there for screen readers.
        let name = shown?.label ?? `Player ${player + 1}`;
        let crashes = snake.crashes === 1 ? "1 crash" : `${snake.crashes} crashes`;
        let label = document.createElement("span");
        label.textContent = `${name}: `;
        if (!shown?.you) {
          label.className = "visually-hidden";
        }
        let text = document.createElement("span");
        text.append(label, `🍎 ${snake.food}`);
        if (snake.crashes) {
          text.append(`, ${crashes}`);
        }
        item.append(text);
        return item;
      })
    );
  }

  live.showStatus(status, (view) => {
    let time = live.gameTime();
    let me = view.snakes[live.player];
    if (me.back_at !== null && time !== null) {
      let seconds = Math.max(1, Math.ceil(me.back_at - time));
      return `You crashed! Your snake will be back in ${seconds} s.`;
    }
    return "Eat the food!";
  });

  live.showTimeLeft(root.querySelector("#snake-time"));

  // The game moves every snake on its ticks, and each tick's view shows the
  // whole board. The page draws the move from the last view to this one, and
  // then waits for the next.
  function drawFrame(now) {
    draw(context, board, scene, now);
    let busy =
      now - scene.movedAt < MOVE_MS || scene.eaten.some(({ at }) => now - at < EATEN_MS);
    frame = busy ? requestAnimationFrame(drawFrame) : null;
  }

  live.onChange((view) => {
    let colors = snakeColors(board, live.players, view.snakes.length);
    let now = performance.now();
    let before = scene?.view;
    let eaten = (scene?.eaten ?? []).filter(({ at }) => now - at < EATEN_MS);
    view.snakes.forEach((snake, player) => {
      if (before && !calm && snake.food > before.snakes[player].food && snake.body.length) {
        eaten.push({ square: snake.body[0], color: colors.colors[player], at: now });
      }
    });
    let moved =
      !before || JSON.stringify(before.snakes) !== JSON.stringify(view.snakes);
    scene = {
      view,
      before: moved ? before : scene.before,
      movedAt: calm ? -Infinity : moved ? now : scene.movedAt,
      eaten,
      me: live.player,
      colors: colors.colors,
    };
    if (frame === null) {
      drawFrame(now);
    }
    showScores(view, colors);
  });

  return () => cancelAnimationFrame(frame);
}
