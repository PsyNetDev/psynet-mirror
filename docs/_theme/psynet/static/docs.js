// Inside a docs page: the section list on small screens, and where you are.
{
  const side = document.getElementById("side");
  if (side) {
    const button = side.querySelector("button");
    button.onclick = () => {
      const open = side.classList.toggle("open");
      button.setAttribute("aria-expanded", open);
    };
    // Bring the current page into view in a long list
    const here = side.querySelector('nav [aria-current="page"]');
    if (here && side.scrollHeight > side.clientHeight) {
      side.scrollTop = here.offsetTop - side.clientHeight / 3;
    }
  }

  const links = [...document.querySelectorAll('.onpage nav a[href^="#"]')];
  const spots = links
    .map((link) => [link, document.getElementById(decodeURIComponent(link.hash.slice(1)))])
    .filter(([, spot]) => spot);
  let queued = false;
  const mark = () => {
    queued = false;
    const end = innerHeight + scrollY >= document.body.scrollHeight - 4;
    let now = null;
    for (const [link, spot] of spots) {
      const { top } = spot.getBoundingClientRect();
      if (top < 130 || (end && top < innerHeight)) now = link;
    }
    for (const [link] of spots) link.classList.toggle("here", link === now);
  };
  if (spots.length) {
    addEventListener(
      "scroll",
      () => {
        if (!queued) {
          queued = true;
          requestAnimationFrame(mark);
        }
      },
      { passive: true },
    );
    mark();
  }

  // Wide tables scroll inside their own box
  for (const table of document.querySelectorAll(".doc table.docutils")) {
    const box = document.createElement("div");
    box.className = "tablebox";
    table.replaceWith(box);
    box.append(table);
  }

}
