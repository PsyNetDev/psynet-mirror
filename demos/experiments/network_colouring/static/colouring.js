const COLOURS = ["red", "green", "blue"];

export function activate({root, psynet}) {
  let status = root.querySelector("#colouring-status");
  let buttons = Array.from(root.querySelectorAll(".colouring-pick"));
  let neighbours = root.querySelector("#colouring-neighbours");
  let rejection = root.querySelector("#colouring-rejection");

  // The player's own pick shows at once, before the game's view comes back.
  psynet.liveGame.predict((view, type, message) => {
    if (type === "pick") {
      view.colour = message.colour;
    }
  });

  function swatch(colour) {
    let span = document.createElement("span");
    span.className = "colouring-swatch";
    if (colour !== null) {
      span.classList.add(`colouring-${COLOURS[colour]}`);
    }
    return span;
  }

  function render(view) {
    let playing = psynet.liveGame.playing;
    buttons.forEach((button) => {
      button.disabled = !playing;
      button.classList.toggle("active", Number(button.dataset.colour) === view.colour);
    });
    neighbours.replaceChildren(
      ...view.neighbours.map((neighbour) => {
        let item = document.createElement("li");
        let clash = neighbour.colour !== null && neighbour.colour === view.colour;
        item.append(swatch(neighbour.colour), ` Player ${neighbour.name}`);
        if (clash) {
          item.append(" (same colour as you)");
          item.classList.add("colouring-clash");
        }
        return item;
      })
    );
  }

  psynet.liveGame.onChange(render);
  psynet.liveGame.showStatus(status, (view) => {
    if (view.colour === null) {
      return `Round ${view.round}: pick a colour`;
    }
    if (view.uncoloured > 0) {
      return `Round ${view.round}: waiting for everyone to pick a colour`;
    }
    return view.conflicts === 1
      ? `Round ${view.round}: one link still joins two players of the same colour`
      : `Round ${view.round}: ${view.conflicts} links still join players of the same colour`;
  });
  psynet.liveGame.showRejections(rejection);

  for (let button of buttons) {
    button.addEventListener("click", () =>
      psynet.liveGame.send("pick", {colour: Number(button.dataset.colour)})
    );
  }
}
