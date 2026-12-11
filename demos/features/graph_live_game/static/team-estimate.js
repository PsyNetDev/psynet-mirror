export function activate({root, psynet}) {
  let status = root.querySelector("#game-status");
  if (!psynet.liveGame.hasGame) {
    return;
  }
  let guess = root.querySelector("#guess");
  psynet.liveGame.enableWhilePlaying(guess);
  psynet.liveGame.onChange((view) => {
    if (view === null) {
      return;
    }
    if (!psynet.liveGame.started) {
      status.textContent = "Waiting for your teammate";
    } else if (view.guessed === null) {
      status.textContent = "Make your guess";
    } else {
      status.textContent = "Waiting for your teammate's guess";
    }
  });
  psynet.liveGame.onRejected((message, reason) => {
    root.querySelector("#game-error").textContent = reason;
  });
  guess.addEventListener("click", () => {
    psynet.liveGame.send("guess", {
      number: Number(root.querySelector("#guess-number").value),
    });
  });
}
