import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { afterEach, beforeEach, describe, it, mock } from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const read = (name) => fs.readFileSync(path.join(ROOT, "psynet/resources/scripts", name), "utf8");
const SOURCE = read("live-game.js");
const CALLBACKS = ["onView", "onRejected", "onEnded", "onResultSaved", "onRefused"];
// The callbacks psynet.liveGame hands straight to the socket.
const PASSED_ON = CALLBACKS.filter(
  (name) => !["onView", "onEnded", "onResultSaved"].includes(name)
);
const AWAY_NOTICE = "psynet-player-away-notice";
const READY = ["pick_numbers", { type: "psynet_ready", message: {} }];

// Stands in for the dallinger.Socket that openExperimentSocket returns.
class FakeSocket {
  constructor(options) {
    this.options = options;
    this.gameChannel = options.gameChannel;
    this.sent = [];
    this.closed = false;
    // Stands in for the ReconnectingWebSocket.
    this.raw = new EventTarget();
    this.callbacks = Object.fromEntries(
      [...CALLBACKS, "onClock", "onOpen"].map((name) => [name, []])
    );
    for (const name of [...CALLBACKS, "onClock", "onOpen"]) {
      this[name] = (callback) => {
        this.callbacks[name].push(callback);
        return this;
      };
    }
  }
  send(channel, payload) {
    this.sent.push([channel, payload]);
    return this.sent.length;
  }
  close() {
    this.closed = true;
  }
  sessionTime() {
    return this.time ?? null;
  }
  fire(name, ...args) {
    this.callbacks[name].slice().forEach((callback) => callback(...args));
  }
  // As Dallinger does: the view, then its details, which say whether it's
  // the final view.
  view(view, ended = null) {
    this.fire("onView", view, { ended: ended });
  }
}

const view = (startedAt, away = [], endsAt = null, duration = null, players = 2) => ({
  psynet: {
    ready: [],
    away: away,
    away_since: Array(players).fill(null),
    duration: duration,
    started_at: startedAt,
    ends_at: endsAt,
  },
});

// The script builds its objects in another realm, so compare JSON copies.
const plain = (value) => JSON.parse(JSON.stringify(value));

let sockets;
let errors;
let fetchedPlayers;
let serverPlayers;
let leavePage;
let context;
let session;
let liveGame;
let pageContext;
let pageReady;
let nextPages;
let events;
let notices;
let hiddenGames;
let nextButtonHidden;

beforeEach(() => {
  sockets = [];
  errors = [];
  fetchedPlayers = [];
  serverPlayers = [];
  session = {
    players: [
      { label: "You", you: true, name: "Blue fox" },
      { label: "Pink koala", you: false, name: "Pink koala" },
    ],
    playId: "pick_numbers",
    liveGameId: 7,
    gameChannel: "pick_numbers",
    autoAdvance: true,
    playerLeftMessage: "Another player has left the game.",
  };
  pageReady = true;
  notices = [];
  hiddenGames = 0;
  nextButtonHidden = [];
  nextPages = 0;
  events = new EventTarget();
  context = {
    addEventListener: events.addEventListener.bind(events),
    removeEventListener: events.removeEventListener.bind(events),
    // Looked up at each call, so a test's mocked timers apply.
    // Unreferenced, so a page's repeating connection check doesn't keep the
    // test process alive.
    setTimeout: (...args) => {
      const timer = setTimeout(...args);
      timer?.unref?.();
      return timer;
    },
    clearTimeout: (...args) => clearTimeout(...args),
    setInterval: (...args) => {
      const timer = setInterval(...args);
      timer?.unref?.();
      return timer;
    },
    clearInterval: (...args) => clearInterval(...args),
    console: { error: (error) => errors.push(error.message) },
    WebSocket: { OPEN: 1 },
    dallinger: {
      pageScope: "load-1",
      openExperimentSocket(options) {
        const socket = new FakeSocket(options);
        sockets.push(socket);
        return socket;
      },
    },
  };
  Object.defineProperty(context, "Date", { get: () => Date });
  context.window = context;
  vm.createContext(context);
  pageContext = context;
  vm.runInContext(SOURCE, context);
  liveGame = context.PsyNetLiveGame.create(
    () => session,
    {
      websocketScope: () => "scope-7",
      ready: () => pageReady,
      nextPage: () => nextPages++,
      setNextButtonHidden: (hidden) => nextButtonHidden.push(hidden),
      showNotice: (id, text) => notices.push([id, text]),
      hideGame: () => hiddenGames++,
      fetchPlayers: (playId) => {
        fetchedPlayers.push(playId);
        return Promise.resolve(serverPlayers);
      },
    }
  );
  leavePage = liveGame.activatePage();
});

// Moves the participant on to another page with a LiveGameControl, as
// PsyNet does: the old page's cleanup, then the new page's code.
function changePage() {
  leavePage();
  leavePage = liveGame.activatePage();
}

afterEach(() => {
  mock.timers.reset();
});

describe("psynet.liveGame", () => {
  it("joins the page's game once, scoped by the participant's scope and page load", () => {
    assert.equal(sockets.length, 0);
    liveGame.onChange(() => {});
    liveGame.send("pick", { number: 7 });
    assert.equal(sockets.length, 1);
    assert.deepEqual(plain(sockets[0].options), {
      session: 7,
      gameChannel: "pick_numbers",
      scope: "scope-7.load-1.1",
    });
    assert.equal(liveGame.socket, sockets[0]);
    assert.ok(!Object.keys(liveGame).includes("socket"));
    assert.ok(!Object.keys(liveGame).includes("activatePage"));
  });

  it("joins once the page is ready, for a page whose JavaScript doesn't use it", () => {
    events.dispatchEvent(new Event("timelinePageReady"));
    assert.equal(sockets.length, 1);
    events.dispatchEvent(new Event("timelinePageReady"));
    liveGame.onChange(() => {});
    assert.equal(sockets.length, 1);

    // Not for a page that has gone, or one without a game.
    changePage();
    leavePage();
    session = { playId: "pick_numbers", liveGameId: null, gameChannel: null };
    leavePage = liveGame.activatePage();
    events.dispatchEvent(new Event("timelinePageReady"));
    assert.equal(sockets.length, 1);
  });

  it("is created by the control's page code, once for the pages a document shows", () => {
    const shown = [];
    const psynet = {
      pageConfig: { liveGame: { liveGameId: null, noGameMessage: "No game." } },
      showStatusNotice: (id, text) => shown.push([id, text]),
    };
    // The page's game area, which PsyNet hides without a game.
    const gameArea = { hidden: false };
    context.document = {
      querySelectorAll: (selector) => (selector === "[data-live-game]" ? [gameArea] : []),
    };
    const leave = context.PsyNetLiveGame.activatePage(psynet);
    const created = psynet.liveGame;
    assert.equal(created.hasGame, false);
    assert.equal(gameArea.hidden, true);
    assert.deepEqual(shown, [["psynet-no-game-notice", "No game."]]);
    leave();
    assert.deepEqual(shown.at(-1), ["psynet-no-game-notice", null]);

    psynet.pageConfig = { liveGame: session };
    context.PsyNetLiveGame.activatePage(psynet);
    assert.equal(psynet.liveGame, created);
    assert.equal(created.hasGame, true);
  });

  it("sends a message's type and fields on the game's channel", () => {
    assert.equal(liveGame.send("pick", { number: 7 }), 1);
    assert.equal(liveGame.send("pass"), 2);
    assert.deepEqual(plain(sockets[0].sent), [
      ["pick_numbers", { type: "pick", message: { number: 7 } }],
      ["pick_numbers", { type: "pass" }],
    ]);
  });

  it("passes callbacks to the socket and returns itself", () => {
    const callback = () => {};
    for (const name of PASSED_ON) {
      assert.equal(liveGame[name](callback), liveGame);
      assert.equal(sockets[0].callbacks[name].at(-1), callback);
    }
    let saved = 0;
    assert.equal(liveGame.onResultSaved(() => saved++), liveGame);
    sockets[0].fire("onResultSaved");
    assert.equal(saved, 1);
  });

  it("says the player is ready after the first clock measurement of each connection", () => {
    liveGame.send("pick", { number: 7 });
    assert.deepEqual(plain(sockets[0].sent), [
      ["pick_numbers", { type: "pick", message: { number: 7 } }],
    ]);
    for (const reconnect of [1, 2]) {
      sockets[0].fire("onOpen", {});
      sockets[0].fire("onClock", {});
      sockets[0].fire("onClock", {});
    }
    assert.deepEqual(plain(sockets[0].sent.slice(1)), [READY, READY]);
  });

  it("calls onStarted once, with the first view after the start", () => {
    const started = [];
    liveGame.onStarted(() => {
      throw new Error("a page's mistake");
    });
    liveGame.onStarted((v) => started.push(["early", v]));
    sockets[0].view(view(null));
    sockets[0].view(null);
    assert.deepEqual(started, []);
    sockets[0].view(view(4));
    sockets[0].view(view(4));
    liveGame.onStarted((v) => started.push(["late", v]));
    assert.deepEqual(plain(started), [
      ["early", view(4)],
      ["late", view(4)],
    ]);
    assert.deepEqual(errors, ["a page's mistake"]);
  });

  it("knows the player in onStarted when the first view is already started", () => {
    let player;
    liveGame.onStarted(() => {
      player = liveGame.player;
    });
    const first = view(4);
    first.psynet.you = 1;
    sockets[0].view(first);
    assert.equal(player, 1);
  });

  it("enables elements only while the game is played", () => {
    const pick = { disabled: false };
    const pass = { disabled: false };
    assert.equal(liveGame.enableWhilePlaying(pick, pass), liveGame);
    assert.deepEqual([pick.disabled, pass.disabled], [true, true]);
    sockets[0].view(view(null));
    assert.deepEqual([pick.disabled, pass.disabled], [true, true]);
    sockets[0].view(view(4));
    assert.deepEqual([pick.disabled, pass.disabled], [false, false]);

    const late = { disabled: false };
    liveGame.enableWhilePlaying(late);
    assert.equal(late.disabled, false);

    sockets[0].view(view(4), "finished");
    assert.deepEqual([pick.disabled, pass.disabled, late.disabled], [true, true, true]);
  });

  it("says whether the game has started, up to date in onChange, without joining", () => {
    assert.equal(liveGame.started, false);
    assert.equal(sockets.length, 0);
    const seen = [];
    liveGame.onChange(() => seen.push(liveGame.started));
    sockets[0].view(view(null));
    sockets[0].view(view(4));
    assert.deepEqual(seen, [false, true]);
    assert.equal(liveGame.started, true);
    assert.ok(Object.keys(liveGame).includes("started"));
    changePage();
    assert.equal(liveGame.started, false);
  });

  it("says whether the game is being played, without joining", () => {
    assert.equal(liveGame.playing, false);
    assert.equal(sockets.length, 0);
    const seen = [];
    liveGame.onChange(() => seen.push(liveGame.playing));
    sockets[0].view(view(null));
    sockets[0].view(view(4));
    sockets[0].view(view(4), "finished");
    assert.deepEqual(seen, [false, true, false]);
    assert.ok(Object.keys(liveGame).includes("playing"));
  });

  it("gives the game time, on the same clock as the game's now", () => {
    liveGame.onChange(() => {});
    sockets[0].time = 30;
    assert.equal(liveGame.gameTime(), null);
    sockets[0].view(view(4));
    sockets[0].time = null;
    assert.equal(liveGame.gameTime(), null);
    sockets[0].time = 30;
    assert.equal(liveGame.gameTime(), 26);
  });

  it("moves on once the result is saved, or the connection is refused", () => {
    liveGame.onChange(() => {});
    sockets[0].fire("onResultSaved");
    assert.equal(nextPages, 1);
    sockets[0].fire("onRefused", 1008, "Gone");
    assert.equal(nextPages, 2);

    changePage();
    // A connection closed with the page it belonged to moves nothing on.
    sockets[0].fire("onRefused", 1008, "Gone");
    assert.equal(nextPages, 2);
    session = { ...session, autoAdvance: false };
    liveGame.onChange(() => {});
    sockets[1].fire("onResultSaved");
    sockets[1].fire("onRefused", 1008, "Gone");
    assert.equal(nextPages, 2);
    // Only the page that moves on by itself hides its Next button.
    assert.deepEqual(nextButtonHidden, [true]);
  });

  it("shows the result for the control's show_result_for seconds before moving on", () => {
    mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"] });
    session = { ...session, showResultFor: 8 };
    const left = [];
    liveGame.onResultTimeLeft((seconds) => left.push(seconds));
    sockets[0].fire("onResultSaved");
    mock.timers.tick(7999);
    assert.equal(nextPages, 0);
    mock.timers.tick(1);
    assert.equal(nextPages, 1);
    // The countdown runs from the result to the move on.
    assert.equal(left[0], 8);
    assert.ok(left.slice(1).every((seconds, i) => seconds <= left[i]));
    assert.equal(left.at(-1), 0);

    // A page that has gone doesn't move the next one on, or count down.
    changePage();
    const gone = [];
    liveGame.onResultTimeLeft((seconds) => gone.push(seconds));
    sockets[1].fire("onResultSaved");
    changePage();
    mock.timers.tick(8000);
    assert.equal(nextPages, 1);
    assert.deepEqual(gone, [8]);
  });

  it("counts down to the end of a game with a duration", () => {
    liveGame.onChange(() => {});
    assert.equal(liveGame.secondsLeft(), null);
    sockets[0].view(view(5, [], 45, 40));
    assert.equal(liveGame.duration, 40);
    sockets[0].time = 30;
    assert.equal(liveGame.secondsLeft(), 15);
    sockets[0].time = 50;
    assert.equal(liveGame.secondsLeft(), 0);
  });

  it("counts down to 0 on a page that opens after the game has ended", () => {
    mock.timers.enable({ apis: ["setInterval"] });
    const left = [];
    liveGame.onTimeLeft((seconds) => left.push(seconds));
    sockets[0].time = 60;
    sockets[0].fire("onEnded", "finished", view(5, [], 45, 40));
    // At once, without waiting for the next tick.
    assert.deepEqual(left, [0]);
    assert.equal(liveGame.secondsLeft(), 0);
    assert.equal(liveGame.duration, 40);
    assert.equal(liveGame.started, false);
    mock.timers.tick(250);
    assert.deepEqual(left, [0, 0]);
  });

  it("shows the latest rejection until the page sends again", () => {
    const element = { textContent: "" };
    assert.equal(liveGame.showRejections(element), liveGame);
    liveGame.send("pick", { number: 70 });
    sockets[0].fire("onRejected", 1, "Pick a number up to 10.");
    assert.equal(element.textContent, "Pick a number up to 10.");
    liveGame.send("pick", { number: 7 });
    assert.equal(element.textContent, "");
  });

  it("calls onTimeLeft with each view and a few times a second until the page goes", () => {
    mock.timers.enable({ apis: ["setInterval"] });
    const left = [];
    assert.equal(
      liveGame.onTimeLeft((seconds) => left.push(seconds)),
      liveGame
    );
    sockets[0].time = 30;
    mock.timers.tick(250);
    // Nothing before the page knows the time left.
    assert.deepEqual(left, []);
    sockets[0].view(view(5, [], 45, 40));
    assert.deepEqual(left, [15]);
    sockets[0].time = 30.5;
    mock.timers.tick(250);
    sockets[0].view(view(5, [], 45, 40), "finished");
    assert.deepEqual(left, [15, 14.5, 0]);

    leavePage();
    mock.timers.tick(1000);
    assert.deepEqual(left, [15, 14.5, 0]);
  });

  it("shows the time left as a bar with the seconds, from the first view", () => {
    mock.timers.enable({ apis: ["setInterval"] });
    const fakeElement = () => {
      const properties = {};
      const element = {
        attributes: {},
        children: [],
        classList: { add: (name) => (element.className = name) },
        className: "",
        replaceChildren: (...children) => (element.children = children),
        setAttribute: (name, value) => (element.attributes[name] = value),
        style: { properties, setProperty: (name, value) => (properties[name] = value) },
        textContent: ""
      };
      return element;
    };
    pageContext.document = { createElement: fakeElement };
    const element = fakeElement();
    assert.equal(liveGame.showTimeLeft(element), liveGame);
    assert.deepEqual(element.children, []);
    sockets[0].time = 34.5;
    sockets[0].view(view(5, [], 45, 40));
    const [track, seconds] = element.children;
    assert.equal(track.style.properties["--psynet-time-left"], 10.5 / 40);
    assert.equal(seconds.textContent, "11 s");
  });

  it("shows the Next button again once the connection has been down for ten seconds", () => {
    mock.timers.enable({ apis: ["setTimeout", "Date"] });
    liveGame.onChange(() => {});
    // Hidden from the start, for ten seconds even if it never connects.
    assert.deepEqual(nextButtonHidden, [true]);
    mock.timers.tick(9999);
    sockets[0].raw.dispatchEvent(new Event("open"));
    mock.timers.tick(60000);
    assert.deepEqual(nextButtonHidden, [true, true]);

    sockets[0].raw.dispatchEvent(new Event("close"));
    mock.timers.tick(5000);
    // A failed attempt to reconnect doesn't start the ten seconds again.
    sockets[0].raw.dispatchEvent(new Event("close"));
    mock.timers.tick(4999);
    assert.deepEqual(nextButtonHidden, [true, true]);
    mock.timers.tick(1);
    assert.deepEqual(nextButtonHidden, [true, true, false]);
    sockets[0].raw.dispatchEvent(new Event("open"));
    assert.deepEqual(nextButtonHidden, [true, true, false, true]);

    // A page that has gone leaves the next page's button alone, whether it
    // went while its connection was down
    sockets[0].raw.dispatchEvent(new Event("close"));
    changePage();
    mock.timers.tick(60000);
    assert.deepEqual(nextButtonHidden, [true, true, false, true]);
    // or up.
    liveGame.onChange(() => {});
    sockets[1].raw.dispatchEvent(new Event("open"));
    const shown = nextButtonHidden.length;
    changePage();
    sockets[1].raw.dispatchEvent(new Event("close"));
    mock.timers.tick(60000);
    sockets[1].raw.dispatchEvent(new Event("open"));
    assert.equal(nextButtonHidden.length, shown);
  });

  it("waits for the page to be ready before moving on, on that page only", () => {
    pageReady = false;
    liveGame.onChange(() => {});
    sockets[0].fire("onResultSaved");
    assert.equal(nextPages, 0);
    events.dispatchEvent(new Event("timelinePageReady"));
    assert.equal(nextPages, 1);
    events.dispatchEvent(new Event("timelinePageReady"));
    assert.equal(nextPages, 1);

    sockets[0].fire("onRefused", 1008, "Gone");
    changePage();
    events.dispatchEvent(new Event("timelinePageReady"));
    assert.equal(nextPages, 1);
  });

  it("leaves the game when the page changes", () => {
    liveGame.send("pick", { number: 1 });
    changePage();
    assert.equal(sockets[0].closed, true);
    liveGame.send("pick", { number: 2 });
    // The engine counts each connection as a page of its own.
    assert.equal(sockets[1].options.scope, "scope-7.load-1.2");
    assert.deepEqual(plain(sockets[1].sent), [
      ["pick_numbers", { type: "pick", message: { number: 2 } }],
    ]);

    leavePage();
    assert.equal(sockets[1].closed, true);
    assert.equal(sockets.length, 2);
  });

  it("says whether the group has a game, without joining it", () => {
    assert.equal(liveGame.hasGame, true);
    session = { playId: "pick_numbers", liveGameId: null, gameChannel: null };
    assert.equal(liveGame.hasGame, false);
    session = undefined;
    assert.equal(liveGame.hasGame, false);
    assert.equal(sockets.length, 0);
  });

  it("shows the control's notice on a page with no game, until the page ends", () => {
    assert.deepEqual(notices, []);
    session = {
      playId: "pick_numbers",
      liveGameId: null,
      gameChannel: null,
      noGameMessage: null,
    };
    changePage();
    assert.deepEqual(
      notices.filter(([, text]) => text !== null),
      []
    );
    session = { ...session, noGameMessage: "Your group couldn't start the game." };
    changePage();
    assert.deepEqual(notices.at(-1), [
      "psynet-no-game-notice",
      "Your group couldn't start the game.",
    ]);
    leavePage();
    assert.deepEqual(notices.at(-1), ["psynet-no-game-notice", null]);
    assert.equal(sockets.length, 0);
  });

  it("shows the no-game notice to a ready player whose game too few players were ready for", () => {
    session = { ...session, noGameMessage: "No partner." };
    const final = (you) => ({ ...view(null), psynet: { ...view(null).psynet, ready: [0], you } });
    for (const you of [1, 0]) {
      changePage();
      liveGame.onChange(() => {});
      sockets.at(-1).view(final(you), "too_few_ready");
    }
    // Only the ready player, 0, sees it, and it goes with the page.
    assert.deepEqual(
      notices.filter(([, text]) => text !== null),
      [["psynet-no-game-notice", "No partner."]]
    );
    assert.equal(hiddenGames, 0);
    const before = notices.length;
    leavePage();
    assert.ok(plain(notices.slice(before)).some(([id, text]) => id === "psynet-no-game-notice" && text === null));

    // A page that loads once the game has ended shows it too, unless the
    // page has no such message.
    for (const noGameMessage of ["No partner.", null]) {
      session = { ...session, noGameMessage };
      changePage();
      liveGame.onChange(() => {});
      const shown = notices.length;
      sockets.at(-1).fire("onEnded", "too_few_ready", final(0));
      assert.equal(
        notices.slice(shown).some(([id, text]) => id === "psynet-no-game-notice" && text !== null),
        noGameMessage !== null
      );
      leavePage();
    }
  });

  it("turns away a newcomer to a game that had stopped taking players, with the Next button", () => {
    session = {
      ...session,
      tooLateMessage: "The game had already stopped taking new players.",
      showResultFor: 5,
    };
    changePage();
    const seen = [];
    liveGame.onChange(() => seen.push("change"));
    liveGame.onEnded(() => seen.push("ended"));
    liveGame.onResultSaved(() => seen.push("saved"));
    liveGame.onResultTimeLeft(() => seen.push("result time left"));
    sockets[0].raw.dispatchEvent(new Event("open"));
    sockets[0].view(view(4), "too_late");
    sockets[0].fire("onEnded", "too_late", view(4));
    sockets[0].fire("onResultSaved");
    sockets[0].raw.dispatchEvent(new Event("open"));
    assert.deepEqual(seen, []);
    assert.equal(liveGame.ended, true);
    assert.equal(hiddenGames, 1);
    assert.deepEqual(notices.at(-1), [
      "psynet-no-game-notice",
      "The game had already stopped taking new players.",
    ]);
    assert.equal(nextButtonHidden.at(-1), false);
    assert.equal(nextPages, 0);
  });

  it("turns away a newcomer whom the game ended before adding, but not a player of a failed game", () => {
    session = { ...session, tooLateMessage: "Too late." };
    changePage();
    const seen = [];
    liveGame.onEnded((reason) => seen.push(reason));
    // Dallinger has no final view for a player it never added.
    sockets[0].fire("onEnded", "finished", null);
    sockets[0].fire("onResultSaved");
    assert.deepEqual(seen, []);
    assert.equal(hiddenGames, 1);
    assert.deepEqual(notices.at(-1), ["psynet-no-game-notice", "Too late."]);
    assert.equal(nextPages, 0);

    changePage();
    liveGame.onEnded((reason) => seen.push(reason));
    sockets[1].fire("onEnded", "failed", null);
    assert.deepEqual(seen, ["failed"]);
    assert.equal(hiddenGames, 1);
  });

  it("does nothing on a page without a game, and explains a page that isn't a game page", () => {
    session = undefined;
    assert.throws(() => liveGame.send("pick"), /isn't a LiveGamePage/);
    session = { playId: "pick_numbers", liveGameId: null, gameChannel: null };
    changePage();
    assert.equal(hiddenGames, 1);
    const button = { disabled: false };
    const status = { textContent: "" };
    assert.equal(liveGame.onChange(() => assert.fail("no views")), liveGame);
    assert.equal(liveGame.showStatus(status, () => "Playing"), liveGame);
    assert.equal(liveGame.enableWhilePlaying(button), liveGame);
    assert.equal(liveGame.send("pick", { number: 7 }), undefined);
    assert.equal(liveGame.predictedView(), null);
    assert.equal(liveGame.gameTime(), null);
    assert.equal(liveGame.socket, null);
    assert.deepEqual(
      [liveGame.started, liveGame.ended, liveGame.playing, liveGame.player, liveGame.duration],
      [false, false, false, null, null]
    );
    // There's nothing to play, and the notice says why.
    assert.equal(button.disabled, true);
    assert.equal(status.textContent, "");
    assert.equal(sockets.length, 0);
  });

  it("shows the waiting, playing and ended status", () => {
    session = { ...session, waitingStatus: "Waiting", endedStatus: "Over" };
    changePage();
    const status = { textContent: "" };
    liveGame.showStatus(status, (v) => `Playing ${v.n}`);
    // Nothing until the first view, which may show the game already started.
    assert.equal(status.textContent, "");
    sockets[0].view({ ...view(null), n: 1 });
    assert.equal(status.textContent, "Waiting");
    sockets[0].view({ ...view(4), n: 2 });
    assert.equal(status.textContent, "Playing 2");
    sockets[0].view({ ...view(4), n: 3 }, "finished");
    assert.equal(status.textContent, "Over");

    // With a predict callback, the status shows the predicted view.
    changePage();
    const predicted = { textContent: "" };
    liveGame.predict(() => {});
    liveGame.showStatus(predicted, (v) => (v.chosen ? "Chosen" : "Choose"));
    // Dallinger's predicted view: the newest view, with the page's messages.
    let chosen = false;
    sockets[1].predictedView = () => ({ ...view(4), chosen: chosen });
    sockets[1].view({ ...view(4), chosen: false });
    assert.equal(predicted.textContent, "Choose");
    chosen = true;
    liveGame.send("choose", {});
    assert.equal(predicted.textContent, "Chosen");

    // The page's own texts replace the control's.
    changePage();
    const own = { textContent: "" };
    liveGame.showStatus(own, () => "Playing", { waiting: "Waiting for your partner" });
    sockets[2].view(view(null));
    assert.equal(own.textContent, "Waiting for your partner");
    // A failed game's ending keeps the page's last view.
    sockets[2].fire("onEnded", "failed", null);
    assert.equal(own.textContent, "Over");

    // The ended text can depend on the final view.
    changePage();
    const deal = { textContent: "" };
    liveGame.showStatus(deal, () => "Playing", {
      ended: (v) => (v.deal ? "You made a deal." : "No deal."),
    });
    sockets[3].view({ ...view(4), deal: true }, "finished");
    assert.equal(deal.textContent, "You made a deal.");

    // And on Dallinger's reason, whether it came with the view or the ending.
    for (const end of ["view", "ending"]) {
      changePage();
      const why = { textContent: "" };
      liveGame.showStatus(why, () => "Playing", { ended: (v, reason) => reason });
      const socket = sockets[sockets.length - 1];
      if (end === "view") {
        socket.view(view(4), "players_left");
      } else {
        socket.fire("onEnded", "players_left", view(4));
      }
      assert.equal(why.textContent, "players_left");
    }

    // Without a playing callback, the status says nothing while the game is played.
    changePage();
    const quiet = { textContent: "" };
    liveGame.showStatus(quiet, null, { waiting: "Waiting" });
    sockets.at(-1).view(view(null));
    assert.equal(quiet.textContent, "Waiting");
    sockets.at(-1).view(view(4));
    assert.equal(quiet.textContent, "");
    sockets.at(-1).view(view(4), "finished");
    assert.equal(quiet.textContent, "Over");

    // A game that failed before the page had a view still ends, with the
    // session's ended text when the page's depends on a view.
    for (const ended of ["Game over", () => "Unused"]) {
      changePage();
      const failed = { textContent: "" };
      liveGame.showStatus(failed, () => "Playing", { ended: ended });
      sockets[sockets.length - 1].fire("onEnded", "failed", null);
      assert.equal(failed.textContent, typeof ended === "string" ? ended : "Over");
    }
  });

  it("gives onChange the predicted view, and again after each send", () => {
    changePage();
    const changes = [];
    const received = [];
    liveGame.onChange((v) => changes.push(v.chosen));
    liveGame.onReceive((v, details) => received.push([v.chosen, details]));
    liveGame.send("choose", {});
    // No view yet, so nothing has changed.
    assert.deepEqual(changes, []);
    liveGame.predict(() => {});
    let chosen = false;
    sockets[0].predictedView = () => ({ ...view(4), chosen: chosen });
    sockets[0].view({ ...view(4), chosen: false });
    chosen = true;
    liveGame.send("choose", {});
    assert.deepEqual(changes, [false, true]);
    // onReceive gets only the game's views, as they came.
    assert.deepEqual(plain(received), [[false, { ended: null }]]);
  });

  it("gives each player's label, and asks for a newcomer's at most once a second", async () => {
    mock.timers.enable({ apis: ["Date", "setTimeout"] });
    changePage();
    assert.deepEqual(
      plain(liveGame.players.map((p) => p.label)),
      ["You", "Pink koala"]
    );
    const changes = [];
    liveGame.onChange((v) => changes.push(liveGame.players.length));
    sockets[0].view(view(4));
    assert.deepEqual(fetchedPlayers, []);
    // The server doesn't know the newcomer yet, so the page asks again
    // a second later, even without another view, rather than with each view.
    sockets[0].view(view(4, [], null, null, 3));
    await new Promise((resolve) => setImmediate(resolve));
    sockets[0].view(view(4, [], null, null, 3));
    assert.equal(fetchedPlayers.length, 1);
    serverPlayers = [...session.players, { label: "Green otter", you: false }];
    mock.timers.tick(1000);
    assert.equal(fetchedPlayers.length, 2);
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(liveGame.players[2].label, "Green otter");
    // The page updates itself again with the newcomer's label.
    assert.deepEqual(changes, [2, 2, 2, 3]);
  });

  it("has no players without a game", () => {
    session = { ...session, liveGameId: null };
    changePage();
    assert.deepEqual(plain(liveGame.players), []);
  });

  it("gives onChange the view itself without a predict callback", () => {
    changePage();
    const seen = [];
    liveGame.onChange((v) => seen.push(v.n));
    sockets[0].view({ ...view(4), n: 1 });
    liveGame.send("choose", {});
    assert.deepEqual(seen, [1]);
  });

  it("passes on the final view, with ended up to date, and no view after it", () => {
    const seen = [];
    liveGame.onReceive((v, details) => seen.push([v.n, liveGame.ended, details]));
    sockets[0].view({ ...view(4), n: 1 });
    sockets[0].view({ ...view(4), n: 2 }, "finished");
    sockets[0].view({ ...view(4), n: 3 });
    sockets[0].fire("onEnded", "finished", { ...view(4), n: 2 });
    assert.deepEqual(plain(seen), [
      [1, false, { ended: null }],
      [2, true, { ended: "finished" }],
    ]);
    assert.equal(liveGame.ended, true);
    changePage();
    assert.equal(liveGame.ended, false);
  });

  it("passes the final view that comes with the ending to onReceive, before onEnded", () => {
    const seen = [];
    liveGame.onReceive((v, details) => seen.push(["view", v === null ? null : v.n, details]));
    liveGame.onEnded((reason, v) => seen.push(["ended", reason, v === null ? null : v.n]));
    sockets[0].fire("onEnded", "finished", { ...view(4), n: 5 });
    sockets[0].view({ ...view(4), n: 5 }, "finished");
    assert.deepEqual(plain(seen), [
      ["view", 5, null],
      ["ended", "finished", 5],
    ]);

    // A failed game's final view is null, so the page keeps its last view.
    changePage();
    seen.length = 0;
    liveGame.onReceive((v, details) => seen.push(["view", v.n, details]));
    liveGame.onEnded((reason, v) => seen.push(["ended", reason, v.n]));
    sockets[1].view({ ...view(4), n: 6 });
    sockets[1].fire("onEnded", "failed", null);
    assert.deepEqual(plain(seen), [
      ["view", 6, { ended: null }],
      ["view", 6, null],
      ["ended", "failed", 6],
    ]);
    assert.equal(liveGame.ended, true);
  });

  it("keeps controls disabled on a page that opens after the game has ended", () => {
    const pick = { disabled: false };
    liveGame.enableWhilePlaying(pick);
    sockets[0].fire("onEnded", "finished", view(4));
    const late = { disabled: false };
    liveGame.enableWhilePlaying(late);
    assert.deepEqual([pick.disabled, late.disabled], [true, true]);
    assert.equal(liveGame.started, false);

    // Nor on a page that played, then adds the callback after the end.
    changePage();
    liveGame.onChange(() => {});
    sockets[1].view(view(4));
    sockets[1].view(view(4), "finished");
    const afterTheEnd = { disabled: false };
    liveGame.enableWhilePlaying(afterTheEnd);
    assert.equal(afterTheEnd.disabled, true);
  });

  it("logs the error of a callback added while players are away", () => {
    mock.timers.enable({ apis: ["setTimeout", "Date"] });
    liveGame.onChange(() => {});
    sockets[0].view(view(4, ["2"]));
    mock.timers.tick(5000);
    liveGame.onPlayersAway(() => {
      throw new Error("a page's mistake");
    });
    assert.deepEqual(errors, ["a page's mistake"]);
  });

  it("reports players who have been away for five seconds, and shows the notice", () => {
    mock.timers.enable({ apis: ["setTimeout", "Date"] });
    const reports = [];
    liveGame.onPlayersAway((players) => reports.push(players));
    sockets[0].view(view(4, ["2"]));
    mock.timers.tick(4999);
    assert.deepEqual(reports, []);
    mock.timers.tick(1);
    sockets[0].view(view(4, ["2", "3"]));
    mock.timers.tick(5000);
    sockets[0].view(view(4, ["3"]));
    sockets[0].view(view(4, []));
    assert.deepEqual(plain(reports), [["2"], ["2", "3"], ["3"], []]);
    assert.deepEqual(plain(notices), [
      [AWAY_NOTICE, "Another player has left the game."],
      [AWAY_NOTICE, "Another player has left the game."],
      [AWAY_NOTICE, "Another player has left the game."],
      [AWAY_NOTICE, null],
    ]);
  });

  it("doesn't report a player who comes back within five seconds", () => {
    mock.timers.enable({ apis: ["setTimeout", "Date"] });
    const reports = [];
    liveGame.onPlayersAway((players) => reports.push(players));
    sockets[0].view(view(4, ["2"]));
    mock.timers.tick(3000);
    sockets[0].view(view(4, []));
    mock.timers.tick(5000);
    assert.deepEqual(reports, []);
    assert.deepEqual(notices, []);
  });

  it("tells a callback added later who is away at once", () => {
    mock.timers.enable({ apis: ["setTimeout", "Date"] });
    liveGame.onChange(() => {});
    sockets[0].view(view(4, ["2"]));
    mock.timers.tick(5000);
    const reports = [];
    assert.equal(liveGame.onPlayersAway((players) => reports.push(players)), liveGame);
    assert.deepEqual(plain(reports), [["2"]]);
  });

  it("reports no one away once the game ends, and stops when the page changes", () => {
    mock.timers.enable({ apis: ["setTimeout", "Date"] });
    const reports = [];
    liveGame.onPlayersAway((players) => reports.push(players));
    sockets[0].view(view(4, ["2"]));
    mock.timers.tick(5000);
    sockets[0].view(view(4, ["2"]), "finished");
    assert.deepEqual(plain(reports), [["2"], []]);

    changePage();
    liveGame.onPlayersAway((players) => reports.push(["next page", ...players]));
    sockets[1].view(view(4, ["2"]));
    mock.timers.tick(5000);
    sockets[1].view(view(4, ["2", "3"]));
    assert.deepEqual(plain(notices.at(-1)), [AWAY_NOTICE, "Another player has left the game."]);
    changePage();
    assert.equal(liveGame.started, false);
    mock.timers.tick(5000);
    assert.deepEqual(plain(reports), [["2"], [], ["next page", "2"]]);
    assert.deepEqual(plain(notices.at(-1)), [AWAY_NOTICE, null]);
  });

  it("predicts with the page's predict callback, leaving out PsyNet's own messages", () => {
    const seen = [];
    assert.equal(
      liveGame.predict((v, type, message, sentAt) => {
        seen.push([type, message, sentAt]);
        v.chosen = true;
      }),
      liveGame
    );
    const predict = sockets[0].options.predict;
    // sentAt on the game's clock, from the session time of the view's start.
    const shown = { chosen: false, ...view(2.5) };
    assert.equal(predict(shown, { type: "choose", message: { round: 1 } }, 12.5), undefined);
    assert.equal(shown.chosen, true);
    const before = { chosen: false, ...view(2.5) };
    assert.equal(predict(before, READY[1], 13), before);
    const early = { chosen: false, ...view(null) };
    predict(early, { type: "choose", message: { round: 1 } }, 1);
    assert.deepEqual(plain(seen), [
      ["choose", { round: 1 }, 10],
      ["choose", { round: 1 }, null],
    ]);

    sockets[0].predictedView = () => ({ chosen: true });
    assert.deepEqual(plain(liveGame.predictedView()), { chosen: true });

    changePage();
    liveGame.onChange(() => {});
    const unchanged = { chosen: false, ...view(null) };
    assert.equal(sockets[1].options.predict(unchanged, { type: "choose", message: {} }), unchanged);
  });

  it("interpolates with the page's interpolate callback", () => {
    assert.throws(() => liveGame.interpolatedView(), /interpolate's callback/);
    const interpolate = sockets[0].options.interpolate;
    const a = { x: 0 };
    const b = { x: 10 };
    assert.equal(interpolate(a, b, 0.5), b);
    const seen = [];
    assert.equal(
      liveGame.interpolate((from, to, fraction) => {
        seen.push(fraction);
        return { x: from.x + (to.x - from.x) * fraction };
      }),
      liveGame
    );
    assert.deepEqual(plain(interpolate(a, b, 0.25)), { x: 2.5 });
    assert.deepEqual(plain(seen), [0.25]);
    assert.deepEqual(plain(a), { x: 0 });

    sockets[0].interpolatedView = () => ({ x: 4 });
    assert.deepEqual(plain(liveGame.interpolatedView()), { x: 4 });

    changePage();
    liveGame.onChange(() => {});
    assert.equal(sockets[1].options.interpolate(a, b, 0.5), b);
    assert.throws(() => liveGame.interpolatedView(), /interpolate's callback/);
  });

  it("shows no notice when the control has no player_left_message", () => {
    mock.timers.enable({ apis: ["setTimeout", "Date"] });
    session = { ...session, playerLeftMessage: null };
    const reports = [];
    liveGame.onPlayersAway((players) => reports.push(players));
    sockets[0].view(view(4, ["2"]));
    mock.timers.tick(5000);
    assert.deepEqual(plain(reports), [["2"]]);
    assert.deepEqual(notices, []);
  });
});
