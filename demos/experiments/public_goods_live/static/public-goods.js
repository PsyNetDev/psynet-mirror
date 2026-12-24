// Used when the page doesn't know the players' own colours, or two are the same.
const COLORS = ["#f2b632", "#5b9bd5", "#e0698c"];

// Each player's coins have the colour of their name, such as "Red panda".
function coinColors(players) {
  let colors = COLORS.map((_, player) => players[player]?.css_color);
  return colors.every(Boolean) && new Set(colors).size === COLORS.length ? colors : COLORS;
}

function coin(color) {
  let token = document.createElement("span");
  token.className = "pg-token";
  token.style.setProperty("--pg-color", color);
  return token;
}

// Where coin number n of a player lies in the pot, from 0 to 1 each way. The
// place is the same on every page and doesn't change as other coins come in.
function place(player, n) {
  let position = n * COLORS.length + player;
  let angle = position * 2.4;
  let distance = Math.sqrt((position + 0.5) / 30);
  return [0.5 + 0.44 * distance * Math.cos(angle), 0.5 + 0.44 * distance * Math.sin(angle)];
}

// Adds and removes only the coins that changed, so that new ones drop in.
function drawPot(table, contributions, noShows, colors) {
  contributions.forEach((tokens, player) => {
    let mine = [...table.querySelectorAll(`[data-player="${player}"]`)];
    let wanted = noShows.includes(player) ? 0 : tokens;
    mine.slice(wanted).forEach((token) => token.remove());
    for (let n = mine.length; n < wanted; n++) {
      let token = coin(colors[player % colors.length]);
      let [x, y] = place(player, n);
      token.dataset.player = player;
      token.style.left = `${x * 100}%`;
      token.style.top = `${y * 100}%`;
      token.style.animationDelay = `${(n - mine.length) * 40}ms`;
      table.append(token);
    }
  });
}

function playerRow(name, player, colors, tokens, endowment, you, absent) {
  let row = document.createElement("div");
  row.className = `pg-row${you ? " pg-row-you" : ""}${absent ? " pg-row-absent" : ""}`;
  let label = document.createElement("span");
  label.className = "pg-name";
  label.append(coin(colors[player % colors.length]), name);
  let count = document.createElement("span");
  count.className = "pg-count";
  count.textContent = absent ? "Not here" : `${tokens} in the pot`;
  row.append(label, count);
  return row;
}

export function activate({root, psynet}) {
  let live = psynet.liveGame;
  let status = root.querySelector("#pg-status");
  let slider = root.querySelector("#pg-tokens");
  let table = root.querySelector("#pg-table");
  let rows = root.querySelector("#pg-rows");
  let pot = root.querySelector("#pg-pot");
  let earn = root.querySelector("#pg-earn");
  let instructions = root.querySelector("#pg-instructions");
  let rejection = root.querySelector("#pg-rejection");

  live.enableWhilePlaying(slider);
  live.predict((predicted, type, message) => {
    if (type === "contribute") {
      let change = message.tokens - predicted.contributions[live.player];
      predicted.contributions[live.player] = message.tokens;
      if (predicted.pot !== null && !predicted.no_shows.includes(live.player)) {
        predicted.pot += change;
        predicted.share = (predicted.multiplier * predicted.pot) / predicted.n_players;
        predicted.payoffs[live.player] = predicted.endowment - message.tokens + predicted.share;
      }
    }
  });

  function render(view) {
    // The settings come in the view, so the page shows what the server pays.
    let {contributions, endowment, multiplier} = view;
    let mine = contributions[live.player];
    if (document.activeElement !== slider) {
      slider.value = mine;
    }
    // Before the round starts, every player who isn't ready yet is a no-show,
    // and so is this player for a moment after, until their page is ready.
    // A round that too few players opened ends without starting, maybe
    // before this player's page was ready too.
    let noShows = live.ended
      ? view.no_shows
      : live.started
        ? view.no_shows.filter((player) => player !== live.player)
        : [];
    let colors = coinColors(live.players);
    drawPot(table, contributions, noShows, colors);
    rows.replaceChildren(
      ...contributions.map((tokens, player) =>
        playerRow(
          // "You", or the player's pseudonym, as the group's other pages show them.
          live.players[player]?.label ?? `Player ${player + 1}`,
          player,
          colors,
          tokens,
          endowment,
          player === live.player,
          noShows.includes(player)
        )
      )
    );
    instructions.hidden = live.ended;
    // PsyNet ended a round that too few players opened without starting it,
    // and the page's no-game notice says so to the players who opened it.
    if (view.psynet.too_few_ready) {
      pot.textContent = "No pot this round.";
      earn.textContent = view.payoffs[live.player]
        ? `You keep your ${endowment} tokens.`
        : "Too few players opened the game.";
      return;
    }
    // The server's pot and payoffs, as the round's outcome counts them.
    let total = view.pot;
    pot.textContent = `Pot: ${total} tokens × ${multiplier} = ${+(multiplier * total).toFixed(2)}`;
    let shareText = +view.share.toFixed(2);
    let earned =
      live.started || live.ended ? +view.payoffs[live.player].toFixed(2) : endowment;
    earn.textContent = live.ended
      ? `Each player gets ${shareText} tokens from the pot, and you earn ${earned} tokens.`
      : `If the round ended now, each player would get ${shareText} tokens ` +
        `from the pot, and you would earn ${earned} tokens.`;
  }

  live.showTimeLeft(root.querySelector("#pg-time-left"));
  live.onChange(render);
  // The rows show what's happening, so the status says nothing while the
  // round is played.
  live.showStatus(status, null, {
    ended: (view, reason) =>
      reason === "too_few_ready" ? "The round can't be played." : "Time's up.",
  });
  live.showRejections(rejection);
  slider.addEventListener("input", () => {
    live.send("contribute", {tokens: Number(slider.value)});
  });
}
