import { Lake } from "/static/lake.js";

// The boats' colours.
const COLORS = {
  you: "#f9b233",
  purple: "#6d5bd0",
  green: "#22a05a",
  pink: "#e86a9a",
  grey: "#7b8794",
  orange: "#e8662e",
};
// Seconds a boat takes to shift within a spot when another boat arrives or leaves.
const SHUFFLE_SECONDS = 0.4;
// Why a member's time on the lake ended, as the view's "left" says.
const LEFT_TEXT = {
  retired: "A newcomer has taken your place.",
  stayed: "Your time on the lake is up.",
};

function whoText(who) {
  return who[0].toUpperCase() + who.slice(1);
}

// A boat's catch, as "🐟 12", with "You" on the player's own.
function fishCount(who, n) {
  let count = document.createElement("span");
  count.className = `fish-count fish-who-${who}`;
  let number = document.createElement("span");
  number.className = "fish-count-number";
  number.textContent = n;
  count.append(who === "you" ? "You 🐟 " : "🐟 ", number);
  return count;
}

function byWho(fish) {
  // "you" first, then the others in the order they joined.
  let entries = Object.entries(fish);
  return [...entries.filter(([who]) => who === "you"), ...entries.filter(([who]) => who !== "you")];
}

export function activate({root, config, psynet}) {
  let live = psynet.liveGame;
  let timings = config.fishing_timings;
  let status = root.querySelector("#fish-status");
  if (!live.hasGame) {
    // PsyNet says why in a notice, and shows the Next button. Without a
    // game, the page doesn't start its clock.
    return;
  }
  let stage = root.querySelector("#fish-lake");
  let layer = root.querySelector("#fish-boats");
  let timeLeft = root.querySelector("#fish-time-left");
  let secondsLeft = root.querySelector("#fish-seconds");
  let rejection = root.querySelector("#fish-rejection");
  let results = root.querySelector("#fish-results");
  let lake = new Lake(root.querySelector("#fish-canvas"));
  let spots = [...root.querySelectorAll(".fish-spot")];
  // Each player's boat: its label, and the spot it is at or heading to.
  let boats = new Map();
  let view = null;
  let seenCatch = 0;
  let clock = null;

  live.predict((predicted, type, message, sentAt) => {
    if (type === "move") {
      let mine = predicted.boats.find((boat) => boat.who === "you");
      mine.spot = message.spot;
      mine.arrives_at = sentAt + timings.travel_seconds;
    }
  });

  spots.forEach((button, index) => {
    button.addEventListener("click", () => move(index + 1));
  });

  function move(spot) {
    live.send("move", {spot});
  }

  function drawBoats(now) {
    let groups = new Map();
    for (let boat of view.boats) {
      groups.set(boat.spot, [...(groups.get(boat.spot) ?? []), boat.who]);
    }
    // Boats of members who have left the lake.
    for (let [who, boat] of boats) {
      if (!view.boats.some((shown) => shown.who === who)) {
        boat.label.remove();
        boats.delete(who);
        lake.removeBoat(who);
      }
    }
    for (let {who, spot, arrives_at} of view.boats) {
      let group = groups.get(spot);
      let place = [group.indexOf(who), group.length];
      let target = spot === null ? lake.home(...place) : lake.berth(spot, ...place);
      if (!boats.has(who)) {
        lake.addBoat(who, COLORS[who], target);
        let label = document.createElement("span");
        label.className = "fish-boat-wrapper";
        label.title = whoText(who);
        label.append(fishCount(who, 0));
        layer.append(label);
        boats.set(who, {label, spot});
      }
      let {label} = boats.get(who);
      label.querySelector(".fish-count-number").textContent = view.fish[who];
      let sailing = arrives_at !== null && arrives_at > now;
      lake.sail(who, target, spot, sailing ? Math.max(arrives_at - now, SHUFFLE_SECONDS) : SHUFFLE_SECONDS);
    }
    lake.mark(view.boats.find((boat) => boat.who === "you").spot);
  }

  function showCatches(latest) {
    for (let caught of latest) {
      if (!boats.has(caught.who)) {
        continue;
      }
      lake.land(caught.who, caught.spot, caught.fish);
      let bubble = document.createElement("span");
      bubble.className = `fish-catch fish-who-${caught.who}`;
      bubble.textContent = `+${caught.fish}`;
      boats.get(caught.who).label.append(bubble);
      bubble.addEventListener("animationend", () => bubble.remove());
    }
  }

  // Lays the spots' buttons and the boats' labels over the picture.
  function placeLabels() {
    spots.forEach((button, index) => {
      let box = lake.spotBox(index + 1);
      button.style.transform = `translate(${box.left}px, ${box.top}px)`;
      button.style.width = `${box.right - box.left}px`;
      button.style.height = `${box.bottom - box.top}px`;
    });
    for (let [who, {label}] of boats) {
      let [x, y] = lake.boatAt(who);
      // Labels stay on the page when a boat is at its edge.
      let inside = Math.max(46, Math.min(label.parentElement.clientWidth - 46, x));
      label.style.transform = `translate(${inside}px, ${y}px)`;
    }
  }

  function render() {
    view = live.predictedView();
    if (view === null) {
      // Before the first view.
      return;
    }
    let playing = live.playing;
    stage.classList.toggle("fish-playing", playing);
    for (let button of spots) {
      button.disabled = !playing;
    }
    drawBoats(live.gameTime() ?? 0);
    if (view.catch_number > seenCatch) {
      seenCatch = view.catch_number;
      showCatches(view.latest);
    }
  }

  function endedText(final) {
    return LEFT_TEXT[final.left] ?? "The lake has closed.";
  }

  function showResults() {
    let catches = document.createElement("div");
    catches.className = "fish-results-boats";
    let fish = byWho(view ? view.fish : {});
    let most = Math.max(0, ...fish.map(([, n]) => n));
    for (let [who, n] of fish) {
      let crown = document.createElement("span");
      crown.className = "fish-crown";
      // Ties share the crown, and nobody gets it for catching nothing.
      crown.textContent = n === most && most > 0 ? "👑" : "";
      let item = document.createElement("div");
      item.className = "fish-results-boat";
      item.title = whoText(who);
      let dot = document.createElement("span");
      dot.className = `fish-dot fish-who-${who}`;
      item.append(crown, dot, fishCount(who, n));
      catches.append(item);
    }
    let next = document.createElement("p");
    next.className = "fish-results-next";
    results.replaceChildren(catches, next);
    results.hidden = false;
    // PsyNet moves the page on once the page's show_result_for is up.
    live.onResultTimeLeft((left) => {
      next.textContent = `Continuing in ${Math.max(1, Math.ceil(left))} s`;
    });
  }

  // The member's own time on the lake, which starts when they join it.
  clock = setInterval(() => {
    let now = live.gameTime();
    if (view === null || now === null) {
      return;
    }
    let left = live.ended ? 0 : Math.max(0, view.leaves_at - now);
    timeLeft.style.setProperty("--psynet-time-left", left / timings.stay_seconds);
    secondsLeft.textContent = `${Math.ceil(left)} s`;
  }, 250);

  stage.classList.toggle("fish-flat", !lake.view.drawn);
  lake.view.start((seconds) => {
    lake.tick(seconds);
    placeLabels();
  });
  live.onChange(render);
  // The lake shows what's happening, so the status says nothing while the
  // member fishes, and then why they left.
  live.showStatus(status, null, {ended: endedText});
  live.showRejections(rejection);
  live.onResultSaved(showResults);
  return () => {
    clearInterval(clock);
    lake.view.stop();
  };
}
