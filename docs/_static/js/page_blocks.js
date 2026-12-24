// The moving parts of the directives in docs/_ext/page_blocks.py.
{
  const arrow = (d) =>
    `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${d}"/></svg>`;

  // Dots that show which card is in view, and two buttons to move on.
  for (const frame of document.querySelectorAll(".slides-frame")) {
    const row = frame.querySelector(".slides");
    const cards = [...row.children];
    const nav = document.createElement("div");
    nav.className = "slides-nav";
    nav.innerHTML =
      `<div class="pips" aria-hidden="true">${"<i></i>".repeat(cards.length)}</div>` +
      `<div class="turn"><button type="button" aria-label="Back">${arrow("m15 5-7 7 7 7")}</button>` +
      `<button type="button" aria-label="Next">${arrow("m9 5 7 7-7 7")}</button></div>`;
    row.after(nav);
    row.tabIndex = 0;
    const pips = [...nav.querySelectorAll("i")];
    const [back, next] = nav.querySelectorAll("button");
    const step = () => cards[1].offsetLeft - cards[0].offsetLeft;
    const end = () => row.scrollLeft > row.scrollWidth - row.clientWidth - 4;
    const at = () => (end() ? cards.length - 1 : Math.round(row.scrollLeft / step()));
    const draw = () => {
      nav.hidden = row.scrollWidth <= row.clientWidth + 4;
      const here = at();
      pips.forEach((pip, i) => pip.classList.toggle("on", i === here));
      back.disabled = row.scrollLeft < 4;
      next.disabled = end();
    };
    back.onclick = () => row.scrollBy({ left: -step() });
    next.onclick = () => row.scrollBy({ left: step() });
    row.addEventListener("scroll", draw, { passive: true });
    new ResizeObserver(draw).observe(row);
  }

  // A game loads only when somebody starts it.
  for (const game of document.querySelectorAll(".game[data-game]")) {
    game.querySelector("a").addEventListener("click", (event) => {
      if (event.ctrlKey || event.metaKey || event.shiftKey) return;
      // On a phone a game needs the whole screen.
      if (game.clientWidth < 520) return;
      event.preventDefault();
      const frame = document.createElement("iframe");
      frame.src = game.dataset.game;
      frame.title = game.dataset.title;
      frame.allow = "microphone; fullscreen";
      game.replaceChildren(frame);
      game.classList.add("playing");
      frame.focus();
    });
  }

  for (const list of document.querySelectorAll(".moving-list")) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "hold";
    const name = () => {
      const held = list.classList.contains("held");
      button.setAttribute("aria-label", held ? "Play the moving list" : "Pause the moving list");
    };
    button.onclick = () => {
      list.classList.toggle("held");
      name();
    };
    name();
    list.querySelector(".head").append(button);
  }
}
