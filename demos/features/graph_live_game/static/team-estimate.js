export function activate({root, psynet}) {
  const live = psynet.liveGame;
  if (!live.hasGame) {
    return;
  }
  const status = root.querySelector("#game-status");
  const jar = root.querySelector("#jar");
  const sticker = root.querySelector("#partner-sticker");
  const guess = root.querySelector("#guess");
  const input = root.querySelector("#guess-number");
  live.enableWhilePlaying(input, guess);
  live.onChange((view) => {
    if (view === null) {
      return;
    }
    if (!jar.hasAttribute("src")) {
      jar.src = `/static/jar-${live.player}.webp`;
    }
    const partner = live.players.find(player => !player.you);
    if (partner) {
      // PsyNet renders and escapes the sticker on the server.
      sticker.innerHTML = partner.sticker_html;
    }
    const name = partner?.label ?? "your teammate";
    if (view.guessed !== null) {
      input.disabled = guess.disabled = true;
      status.textContent = `You guessed ${view.guessed}. Waiting for ${name}…`;
    } else if (live.started) {
      status.textContent = `You’re playing with ${name}.`;
    }
  });
  live.onRejected((message, reason) => {
    root.querySelector("#game-error").textContent = reason;
  });
  guess.addEventListener("click", () => {
    if (input.reportValidity()) {
      live.send("guess", {number: input.valueAsNumber});
    }
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      guess.click();
    }
  });
}
