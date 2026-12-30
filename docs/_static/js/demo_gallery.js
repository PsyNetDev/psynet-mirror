// Filters for the demo catalog: by section, and by any words typed.
{
  const grids = [...document.querySelectorAll(".demo-grid")];
  if (grids.length) {
    const sections = grids.map((grid) => grid.closest("section"));
    const name = (section) => section.querySelector("h2").firstChild.textContent;
    const cards = grids.flatMap((grid, i) =>
      [...grid.children].map((card) => ({
        card,
        section: i,
        text: card.textContent.toLowerCase(),
      })),
    );

    const box = document.createElement("div");
    box.className = "demo-filter";
    box.innerHTML =
      '<div class="row"><input type="search" placeholder="Search the demos" aria-label="Search the demos">' +
      '<p role="status"></p></div><div class="chips" role="group" aria-label="Kind of demo"></div>';
    sections[0].before(box);
    const [input, status, chips] = box.querySelectorAll("input, p, .chips");

    let chosen = -1;
    const draw = () => {
      const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
      const shown = new Set();
      let count = 0;
      for (const { card, section, text } of cards) {
        const fits =
          (chosen < 0 || section === chosen) && words.every((word) => text.includes(word));
        card.hidden = !fits;
        if (fits) {
          count++;
          shown.add(section);
        }
      }
      sections.forEach((section, i) => {
        section.hidden = !shown.has(i);
      });
      status.textContent = `${count} ${count === 1 ? "demo" : "demos"}`;
      [...chips.children].forEach((chip, i) => chip.setAttribute("aria-pressed", i - 1 === chosen));
    };
    ["All", ...sections.map(name)].forEach((label, i) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.textContent = label;
      chip.onclick = () => {
        chosen = i - 1;
        draw();
        const top = box.getBoundingClientRect().top;
        if (top < 80) sections.find((section) => !section.hidden)?.scrollIntoView();
      };
      chips.append(chip);
    });
    input.oninput = draw;
    // A link to a section, from the list on the right, brings everything back
    addEventListener("hashchange", () => {
      chosen = -1;
      input.value = "";
      draw();
      document.getElementById(location.hash.slice(1))?.scrollIntoView();
    });
    draw();
  }
}
