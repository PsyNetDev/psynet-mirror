const RESULTS = {
  win: "You won the throw.",
  loss: "You lost the throw.",
  draw: "The throw was a draw."
};

const ICONS = {rock: "✊", paper: "✋", scissors: "✌️"};

export function activate({root, psynet}) {
  let status = root.querySelector("#rps-status");
  let buttons = Array.from(root.querySelectorAll(".rps-action"));
  let score = root.querySelector("#rps-score");
  let results = root.querySelector("#rps-results");
  let latest = root.querySelector("#rps-latest");
  let latestText = root.querySelector("#rps-latest-text");
  let latestNumber = null;
  let partner = root.querySelector("#rps-partner");
  let rejection = root.querySelector("#rps-rejection");

  function enableButtons(enabled) {
    buttons.forEach((button) => {
      button.disabled = !enabled;
    });
  }

  // The page draws the player's choice at once, even if a view from before
  // the game applied it arrives first, such as one the partner's choice
  // caused.
  psynet.liveGame.predict((view, type, message) => {
    if (type === "choose" && message.throw === view.throw) {
      view.chosen = true;
    }
  });

  function describe(played) {
    return (
      `You played ${played.mine}, your partner played ${played.theirs}. ` +
      RESULTS[played.result]
    );
  }

  function hand(action) {
    let span = document.createElement("span");
    span.className = "rps-small-hand";
    span.dataset.icon = ICONS[action];
    return span;
  }

  // The latest throw, large. The hands only move when a throw is new.
  function showLatest(played) {
    if (played.length === latestNumber) return;
    latestNumber = played.length;
    let last = played.at(-1);
    let hands = latest.querySelectorAll(".rps-hand");
    [last?.mine, last?.theirs].forEach((action, i) => {
      let fresh = hands[i].cloneNode(false);
      fresh.dataset.icon = ICONS[action] ?? "";
      hands[i].replaceWith(fresh);
    });
    latest.className = last ? `rps-${last.result}` : "";
    latestText.textContent = last ? describe(last) : "";
  }

  // Each view holds every throw played so far, so a page that reloads or
  // reconnects shows the whole game again.
  function render(view) {
    results.replaceChildren(
      ...view.results.map((played) => {
        let item = document.createElement("li");
        item.className = `rps-${played.result}`;
        // Screen readers hear the sentence; everyone else sees both hands,
        // which the stylesheet writes from data-icon.
        let sentence = document.createElement("span");
        sentence.className = "visually-hidden";
        sentence.textContent = describe(played);
        item.append(sentence, hand(played.mine), hand(played.theirs));
        return item;
      })
    );
    showLatest(view.results);
    score.textContent = `Throws won: you ${view.wins}, your partner ${view.partner_wins}`;
    let playing = psynet.liveGame.playing;
    partner.textContent = playing && view.partner_chosen ? "Your partner has chosen." : "";
    enableButtons(playing && !view.chosen);
  }

  function choose(action) {
    let throwNumber = psynet.liveGame.predictedView().throw;
    psynet.liveGame.send("choose", {throw: throwNumber, action: action});
  }

  // render runs whenever the game as this player sees it changes. With the
  // predict callback above, that includes their own choice, as soon as they
  // send it.
  psynet.liveGame.onChange(render);
  psynet.liveGame.showStatus(status, (view) =>
    view.chosen
      ? "Waiting for your partner to choose"
      : `Throw ${view.throw} of ${view.n_throws}: choose your action`
  );
  psynet.liveGame.showRejections(rejection);

  for (let button of buttons) {
    button.addEventListener("click", () => choose(button.dataset.action));
  }
}
