(function () {
  "use strict";

  const templateDataElement = document.getElementById("psynet-template-data");
  if (!templateDataElement) {
    console.error(
      "[psynet] Missing #psynet-template-data bootstrap element; skipping timeline initialization.",
    );
    return;
  }

  const psynetTemplateData = JSON.parse(templateDataElement.textContent);
  window.psynetTemplateData = psynetTemplateData;

  // `psynet.pageConfig` holds the page's configuration (`page_config`).
  // Legacy globals remain available through configurable accessors while
  // experiments migrate, allowing accesses to warn or fail with useful errors.
  const LEGACY_JS_VAR_GLOBAL_MODES = new Set(["warn", "error", "off"]);
  const RESERVED_JS_VAR_GLOBALS = new Set(["pageUuid", "liveGame"]);
  let legacyJsVarGlobalStates = new Map();
  let warnedLegacyJsVarGlobalCollisionKeys = new Set();
  let warnedLegacyJsVarGlobalLockedKeys = new Set();
  let warnedLegacyJsVarGlobalKeys = new Set();

  let getLegacyJsVarGlobalMode = function () {
    let mode = psynetTemplateData.flags?.legacyJsVarGlobals || "warn";
    if (!LEGACY_JS_VAR_GLOBAL_MODES.has(mode)) {
      throw new Error(`Unknown legacy js_vars global mode: ${mode}.`);
    }
    return mode;
  };

  let legacyJsVarGlobalError = function (key) {
    return new ReferenceError(
      `Legacy global js_vars access "${key}" is disabled. ` +
        `Use psynet.pageConfig[${JSON.stringify(key)}] instead.`,
    );
  };

  let warnLegacyJsVarGlobalAccess = function (key) {
    if (warnedLegacyJsVarGlobalKeys.has(key)) {
      return;
    }
    warnedLegacyJsVarGlobalKeys.add(key);
    console.warn(
      `Legacy global js_vars access "${key}" is deprecated. ` +
        `Use psynet.pageConfig[${JSON.stringify(key)}] instead.`,
    );
  };

  let clearLegacyJsVarGlobalProperty = function (key) {
    let descriptor = Object.getOwnPropertyDescriptor(window, key);
    if (!descriptor) {
      return true;
    }

    if (!descriptor.configurable) {
      if (!warnedLegacyJsVarGlobalLockedKeys.has(key)) {
        warnedLegacyJsVarGlobalLockedKeys.add(key);
        warnedLegacyJsVarGlobalCollisionKeys.add(key);
        console.warn(
          `PsyNet could not restore window.${key} because another script ` +
            "made it non-configurable. The legacy global will remain in place; " +
            `use psynet.pageConfig[${JSON.stringify(key)}] for page-scoped data.`,
        );
      }
      return false;
    }

    delete window[key];
    return true;
  };

  let uninstallLegacyJsVarGlobal = function (key) {
    let state = legacyJsVarGlobalStates.get(key);
    if (!state) {
      return;
    }
    legacyJsVarGlobalStates.delete(key);

    let currentDescriptor = Object.getOwnPropertyDescriptor(window, key);
    let stillInstalled =
      currentDescriptor &&
      currentDescriptor.get === state.get &&
      currentDescriptor.set === state.set;
    if (currentDescriptor && !stillInstalled) {
      // Another script redefined the property. Clear it so the foreign value
      // cannot leak across SPA page transitions. If the other script locked
      // the property, relinquish ownership rather than aborting navigation.
      if (!clearLegacyJsVarGlobalProperty(key)) {
        return;
      }
      console.warn(
        `PsyNet cleared a redefined window.${key} property while uninstalling ` +
          "the legacy js_vars accessor.",
      );
      return;
    }

    clearLegacyJsVarGlobalProperty(key);
  };

  let installLegacyJsVarGlobal = function (key, value) {
    let state = legacyJsVarGlobalStates.get(key);
    if (state) {
      let currentDescriptor = Object.getOwnPropertyDescriptor(window, key);
      let stillInstalled =
        currentDescriptor &&
        currentDescriptor.get === state.get &&
        currentDescriptor.set === state.set;
      if (stillInstalled) {
        state.value = value;
        return;
      }

      // The accessor was replaced or removed while we still tracked it. Drop
      // the stale map entry, clear any foreign redefine, and fall through to a
      // fresh install so `psynet.pageConfig` and the legacy mirror stay in sync.
      legacyJsVarGlobalStates.delete(key);
      if (currentDescriptor) {
        if (!clearLegacyJsVarGlobalProperty(key)) {
          return;
        }
        console.warn(
          `PsyNet cleared a redefined window.${key} property and reinstalled ` +
            "the legacy js_vars accessor.",
        );
      }
    }

    // Legacy compatibility must never shadow browser, framework, or third-party
    // state. Authors can always access the page value through `psynet.pageConfig`.
    if (key in window) {
      if (!warnedLegacyJsVarGlobalCollisionKeys.has(key)) {
        warnedLegacyJsVarGlobalCollisionKeys.add(key);
        console.warn(
          `PsyNet did not install the legacy js_vars accessor for "${key}" ` +
            `because window.${key} already exists. ` +
            `Use psynet.pageConfig[${JSON.stringify(key)}] instead.`,
        );
      }
      return;
    }
    warnedLegacyJsVarGlobalCollisionKeys.delete(key);

    state = {
      get: undefined,
      set: undefined,
      value,
    };
    state.get = function () {
      let mode = getLegacyJsVarGlobalMode();
      if (mode !== "warn") {
        throw legacyJsVarGlobalError(key);
      }
      warnLegacyJsVarGlobalAccess(key);
      return state.value;
    };
    state.set = function (nextValue) {
      let mode = getLegacyJsVarGlobalMode();
      if (mode !== "warn") {
        throw legacyJsVarGlobalError(key);
      }
      warnLegacyJsVarGlobalAccess(key);
      // Preserve the historical behavior: assigning the global changes its
      // mirrored value without mutating the canonical `psynet.pageConfig`.
      state.value = nextValue;
    };

    Object.defineProperty(window, key, {
      configurable: true,
      enumerable: true,
      get: state.get,
      set: state.set,
    });
    legacyJsVarGlobalStates.set(key, state);
  };

  let syncJsVars = function () {
    let jsVars = psynetTemplateData.pageConfig || {};
    let pageUuid = psynetTemplateData.pageState?.pageUuid;
    let mode = getLegacyJsVarGlobalMode();

    legacyJsVarGlobalStates.forEach((_, key) => {
      if (mode === "off" || !(key in jsVars)) {
        uninstallLegacyJsVarGlobal(key);
      }
    });

    if (pageUuid !== undefined) {
      // `window.pageUuid` remains an intentional framework lifecycle property,
      // rather than a deprecated author js_vars mirror.
      window.pageUuid = pageUuid;
    }

    if (mode !== "off") {
      Object.entries(jsVars).forEach(([key, value]) => {
        if (!RESERVED_JS_VAR_GLOBALS.has(key)) {
          installLegacyJsVarGlobal(key, value);
        }
      });
    }
  };

  syncJsVars();

  let beforeunloadFunction = function () {};

  function psynetNavigationResponseStart() {
    let entry = performance.getEntriesByType?.("navigation")?.[0];
    if (!performance.timeOrigin) return Date.now();
    return performance.timeOrigin + (entry?.responseStart || 0);
  }

  var psynet = (function () {
    /**
     * @namespace
     * @alias psynet
     */

    var psynet = {
      media: {},
      page: {
        ...(psynetTemplateData.page || {}),
        prompt: {},
        control: {},
      },
      utils: {},
      comments: [],
      pageConfig: psynetTemplateData.pageConfig || {},
      // PsyNet's own state for the page the server confirmed.
      pageState: { ...psynetTemplateData.pageState, submitting: false },
      submissionPageUuid: psynetTemplateData.pageState?.pageUuid,
      // When the current page left the server, in Date.now() milliseconds; the
      // first response byte on a full load, otherwise when /response answered.
      pageReceivedAt: psynetNavigationResponseStart(),
      // Identifies the shown page's #main-body for predicted trial pages.
      // Fragments carry it next to their HTML, full pages in the attributes.
      layoutKey: psynetTemplateData.page?.attributes?.layout_key ?? null,
    };
    psynet.SUBMISSION_HANDLED = Symbol("psynet.SUBMISSION_HANDLED");

    // Deprecated alias of psynet.pageConfig. It also still reads PsyNet's
    // own page state, with a warning, as both used to share it.
    let warnedPageStateKeys = new Set();
    let deprecatedVarAlias = function () {
      return new Proxy(psynet.pageConfig, {
        get(config, key, receiver) {
          let state = psynet.pageState;
          if (typeof key === "string" && !(key in config) && key in state) {
            if (!warnedPageStateKeys.has(key)) {
              warnedPageStateKeys.add(key);
              console.warn(
                `psynet.var.${key} is PsyNet's internal page state, which ` +
                  "may change without notice.",
              );
            }
            return state[key];
          }
          return Reflect.get(config, key, receiver);
        },
      });
    };
    Object.defineProperty(psynet, "var", {
      enumerable: true,
      get: deprecatedVarAlias,
    });

    // Named CSS colours (red, green, blue, ...) resolve to theme tokens so
    // trial progress, event captions, and the audio meter follow the
    // participant palette instead of the browser's primary colours.
    // Keep in sync with _PARTICIPANT_NAMED_COLORS in psynet/timeline.py.
    // "white" is omitted so it remains CSS white.
    psynet.theme = {
      namedColors: {
        red: "var(--psynet-danger)",
        green: "var(--psynet-success)",
        blue: "var(--psynet-accent)",
        orange: "var(--psynet-warning)",
        grey: "var(--psynet-text-muted)",
        gray: "var(--psynet-text-muted)",
        black: "var(--psynet-text)",
      },
      resolveColor: function (color) {
        if (color == null || color === "") {
          return color;
        }
        let mapped = this.namedColors[String(color).trim().toLowerCase()];
        return mapped || color;
      },
    };

    psynet.utils.shallowCopy = function (x) {
      return Object.assign({}, x);
    };

    psynet.utils.deepCopy = function (x) {
      return JSON.parse(JSON.stringify(x));
    };

    // check if it is a function
    psynet.utils.isFunction = function (functionToCheck) {
      return (
        functionToCheck !== null &&
        functionToCheck &&
        {}.toString.call(functionToCheck) === "[object Function]"
      );
    };

    // Checks which value in the haystack is closest to the needle
    psynet.utils.closest = function (needle, haystack) {
      var bestValue;
      var bestDist;
      var bestI;
      for (var i = 0; i < haystack.length; i++) {
        var proposal = haystack[i];
        var dist = Math.abs(proposal - needle);
        if (bestDist == undefined || dist < bestDist) {
          bestValue = proposal;
          bestDist = dist;
          bestI = i;
        }
      }
      return {
        value: bestValue,
        dist: bestDist,
        index: bestI,
      };
    };

    // check if it is a dictionary
    psynet.utils.isDict = function (dictToCheck) {
      return (
        typeof dictToCheck === "object" &&
        dictToCheck !== null &&
        !(dictToCheck instanceof Array) &&
        !(dictToCheck instanceof Date)
      );
    };

    // check if a key exists in an array
    psynet.utils.keyExistsInArray = function (key, arr) {
      return arr.indexOf(key) > -1;
    };

    // compute a mean; this is not build-in into Javascript XD
    psynet.utils.mean = function (numbers) {
      var total = 0,
        i;
      for (i = 0; i < numbers.length; i += 1) {
        total += numbers[i];
      }
      return total / numbers.length;
    };

    psynet.removeBeforeUnloadEventListener = function () {
      window.removeEventListener("beforeunload", beforeunloadFunction);
    };

    psynet.addBeforeUnloadEventListener = function () {
      psynet.removeBeforeUnloadEventListener();
      window.addEventListener("beforeunload", beforeunloadFunction);
    };

    // ---- Template data bootstrap / refresh ---------------------------------
    // In inplace mode we keep one persistent document and replace only the
    // timeline fragment. After each swap we must refresh the bootstrap payload
    // explicitly, because a browser reload is no longer doing that for us.
    psynet.refreshTemplateData = function () {
      const refreshedTemplateDataElement = document.getElementById(
        "psynet-template-data",
      );
      if (!refreshedTemplateDataElement) {
        throw new Error("Missing refreshed psynet template data.");
      }
      const refreshedTemplateData = JSON.parse(
        refreshedTemplateDataElement.textContent,
      );
      Object.keys(psynetTemplateData).forEach((key) => {
        delete psynetTemplateData[key];
      });
      Object.assign(psynetTemplateData, refreshedTemplateData);
      window.psynetTemplateData = psynetTemplateData;
      psynet.pageConfig = psynetTemplateData.pageConfig || {};
      psynet.pageState = { ...psynetTemplateData.pageState, submitting: false };
      psynet.submissionPageUuid = psynet.pageState.pageUuid;
      psynet.page = {
        ...(psynetTemplateData.page || {}),
        prompt: {},
        control: {},
        response: {
          retrieveResponse: undefined,
          stageResponse: null,
        },
      };
      syncJsVars();
      psynet.media.requests = psynetTemplateData.mediaRequests || {};
    };

    psynet.pageReady = false;

    // ---- Page readiness -----------------------------------------------------
    psynet.updatePageReadyMarker = function () {
      let mainBody = document.getElementById("main-body");
      if (!mainBody) {
        return;
      }
      mainBody.setAttribute(
        "data-page-ready",
        psynet.pageReady ? "true" : "false",
      );
    };

    psynet.setPageReady = function (isReady) {
      psynet.pageReady = isReady;
      if (isReady) psynet.pageFailureShown = false;
      psynet.updatePageReadyMarker();
      if (isReady) {
        window.dispatchEvent(new CustomEvent("timelinePageReady"));
      }
    };

    psynet.runWhenDocumentReady = function (callback) {
      if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", callback, { once: true });
        return;
      }
      callback();
    };

    psynet.getJsSynthState = function () {
      if (!psynet.page.prompt.jsSynth) {
        psynet.page.prompt.jsSynth = {
          defaultParams: undefined,
          loadedInstruments: {},
          activeNodes: undefined,
        };
      }
      return psynet.page.prompt.jsSynth;
    };

    psynet.page.response = {
      retrieveResponse: undefined,
      stageResponse: null,
    };

    // ---- Response handler registration -------------------------------------
    psynet.setRetrieveResponseHandler = function (handler) {
      psynet.page.response.retrieveResponse = handler;
    };

    psynet.getRetrieveResponseHandler = function () {
      return psynet.page.response.retrieveResponse;
    };

    psynet.clearRetrieveResponseHandler = function () {
      psynet.page.response.retrieveResponse = undefined;
    };

    psynet.setStageResponseHandler = function (handler) {
      psynet.page.response.stageResponse = handler;
      psynet.stageResponse = handler;
    };

    psynet.getStageResponseHandler = function () {
      return psynet.page.response.stageResponse || psynet.stageResponse;
    };

    psynet.clearStageResponseHandler = function () {
      psynet.page.response.stageResponse = null;
      psynet.stageResponse = null;
    };

    Object.defineProperty(window, "retrieveResponse", {
      configurable: true,
      get() {
        return psynet.getRetrieveResponseHandler();
      },
      set(handler) {
        psynet.setRetrieveResponseHandler(handler);
      },
    });

    Object.defineProperty(window, "DEFAULT_PARAMS", {
      configurable: true,
      get() {
        return psynet.getJsSynthState().defaultParams;
      },
      set(value) {
        psynet.getJsSynthState().defaultParams = value;
      },
    });

    Object.defineProperty(window, "LOADED_INSTRUMENTS", {
      configurable: true,
      get() {
        return psynet.getJsSynthState().loadedInstruments;
      },
      set(value) {
        psynet.getJsSynthState().loadedInstruments = value;
      },
    });

    Object.defineProperty(window, "ACTIVE_NODES", {
      configurable: true,
      get() {
        return psynet.getJsSynthState().activeNodes;
      },
      set(value) {
        psynet.getJsSynthState().activeNodes = value;
      },
    });

    // ---- Page-scoped listeners / resources ---------------------------------
    psynet.pageEventListeners = [];
    psynet.pageCleanupCallbacks = [];

    psynet.addPageEventListener = function (
      target,
      eventName,
      handler,
      options,
    ) {
      target.addEventListener(eventName, handler, options);
      psynet.pageEventListeners.push({
        target: target,
        eventName: eventName,
        handler: handler,
        options: options,
      });
    };

    psynet.addPageCleanupCallback = function (callback) {
      psynet.pageCleanupCallbacks.push(callback);
    };

    psynet.runPageCleanupCallbacks = function () {
      psynet.pageCleanupCallbacks.forEach(function (callback) {
        try {
          callback();
        } catch (error) {
          psynet.log.warn(
            "Page cleanup callback failed: " +
              (error && error.message ? error.message : String(error)),
          );
        }
      });
      psynet.pageCleanupCallbacks = [];
    };

    psynet.clearPageEventListeners = function () {
      psynet.pageEventListeners.forEach(function (listener) {
        listener.target.removeEventListener(
          listener.eventName,
          listener.handler,
          listener.options,
        );
      });
      psynet.pageEventListeners = [];
    };

    psynet.resetPageState = function () {
      psynet.waiting.stop();
      psynet.runPageCleanupCallbacks();
      psynet.clearPageEventListeners();
      psynet.comments = [];
      psynet.page = {
        prompt: {},
        control: {},
        response: {
          retrieveResponse: undefined,
          stageResponse: null,
        },
      };
      psynet.setPageReady(false);
      psynet.pageLoaded = false;
      psynet.pageModuleUpdates = [];
      psynet.clearSubmissionControlState();
      psynet.media.audioRequired = false;
      psynet.media.otherAudioContexts = [];
      // A sound dialog left open by the previous page belongs to it.
      psynet.media.cancelAudioPrompt();
      psynet.clearStageResponseHandler();
      psynet.response.staged = {
        rawAnswer: null,
        metadata: {},
        blobs: {},
      };
      psynet.clearRetrieveResponseHandler();
    };

    psynet.executeInlineScript = function (code) {
      let script = document.createElement("script");
      script.textContent = code;
      document.body.appendChild(script);
      script.remove();
    };

    psynet.loadedDocumentScripts = new Set();

    psynet.rememberLoadedDocumentScripts = function () {
      document
        .querySelectorAll(
          'script[src]:not([type="text/psynet-script"]):not([data-psynet-load-failed])',
        )
        .forEach((script) => {
          psynet.loadedDocumentScripts.add(
            new URL(script.src, window.location.href).href,
          );
        });
    };

    psynet.executeExternalScript = function (src) {
      let normalizedSrc = new URL(src, window.location.href).href;

      if (psynet.loadedDocumentScripts.has(normalizedSrc)) {
        return Promise.resolve();
      }

      return new Promise((resolve, reject) => {
        let script = document.createElement("script");
        script.src = normalizedSrc;
        script.async = false;
        script.onload = () => {
          psynet.loadedDocumentScripts.add(normalizedSrc);
          script.remove();
          resolve();
        };
        script.onerror = () => {
          script.remove();
          reject(new Error("Could not load script " + normalizedSrc + "."));
        };
        document.head.appendChild(script);
      });
    };

    // Dependencies load once per document. Page code and page modules share
    // one activation/cleanup lifecycle and run for every hosting page.
    psynet.activeJSPageBehaviors = [];
    psynet.pageModuleGeneration = 0;
    // A sound stops its events (looping, audioFinished) once this changes.
    psynet.soundScope = {};
    psynet.AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;

    psynet.loadJSDependencies = async function () {
      psynet.rememberLoadedDocumentScripts();
      for (let src of psynetTemplateData.jsDependencies || []) {
        await psynet.executeExternalScript(src);
      }
    };

    psynet.getPageActivationContext = function () {
      let root = document.getElementById("main-body");
      if (!root) {
        throw new Error("Cannot activate page JavaScript without #main-body.");
      }
      return {
        root,
        trial: psynet.trial,
        config: psynet.pageConfig,
        // Deprecated name of config.
        vars: psynet.var,
        page: psynet.page,
        psynet,
      };
    };

    psynet.validatePageCleanup = function (cleanup, source) {
      if (cleanup !== undefined && typeof cleanup !== "function") {
        throw new Error(
          `${source} returned a cleanup value that is not a function.`,
        );
      }
    };

    psynet.activatePageJavascript = async function () {
      let activated = [];
      psynet.pageModuleUpdates = [];
      let context = psynet.getPageActivationContext();
      try {
        for (let src of psynetTemplateData.legacyJsLinks || []) {
          // Legacy js_links force a full reload, so a clean document load uses
          // the same once-per-document loader as js_dependencies.
          await psynet.executeExternalScript(src);
        }
        for (let code of psynetTemplateData.legacyScripts || []) {
          // Classic global script semantics for deprecated ``scripts``.
          psynet.executeInlineScript(code);
        }
        for (let [index, code] of (
          psynetTemplateData.jsPageCode || []
        ).entries()) {
          let activate = new psynet.AsyncFunction(
            "root",
            "trial",
            "vars",
            "page",
            "psynet",
            "config",
            `"use strict";\n${code}`,
          );
          let cleanup = await activate(
            context.root,
            context.trial,
            context.vars,
            context.page,
            context.psynet,
            context.config,
          );
          let source = `js_page_code[${index}]`;
          psynet.validatePageCleanup(cleanup, source);
          activated.push({ source, cleanup });
        }
        for (let src of psynetTemplateData.jsPageModules || []) {
          let normalizedSrc = new URL(src, window.location.href).href;
          let module = await import(normalizedSrc);
          if (typeof module.activate !== "function") {
            throw new Error(
              `JS page module ${normalizedSrc} must export activate(context).`,
            );
          }
          let cleanup = await module.activate(context);
          let update;
          let unknown = [];
          // Only a plain object is a result; a DOM node, say, would otherwise
          // pass as one without a cleanup.
          if (
            cleanup !== null &&
            typeof cleanup === "object" &&
            Object.getPrototypeOf(cleanup) === Object.prototype
          ) {
            unknown = Object.keys(cleanup).filter(
              (key) => !["cleanup", "update"].includes(key),
            );
            ({ cleanup, update } = cleanup);
          }
          psynet.validatePageCleanup(cleanup, `JS page module ${normalizedSrc}`);
          activated.push({ source: normalizedSrc, cleanup });
          if (unknown.length) {
            throw new Error(
              `JS page module ${normalizedSrc} returned unknown keys ` +
                `${unknown.join(", ")}; expected only cleanup and update.`,
            );
          }
          if (update !== undefined) {
            if (typeof update !== "function") {
              throw new Error(
                `JS page module ${normalizedSrc} returned an update that is not a function.`,
              );
            }
            psynet.pageModuleUpdates.push(update);
          }
        }
        if (
          psynetTemplateData.page?.attributes?.shows_trials_itself &&
          !psynet.pageModuleUpdates.length
        ) {
          throw new Error(
            "A JSPage's module must return {update}, which receives the page's contents and the response handle to answer with.",
          );
        }
      } catch (error) {
        psynet.pageModuleUpdates = [];
        await psynet.deactivatePageJavascript(activated);
        throw error;
      }
      psynet.activeJSPageBehaviors = activated;
    };

    // ---- Answers from page modules -----------------------------------------
    // A page module's update() shows one trial and answers it through a
    // response handle. Answers go to /response in the background, one at a
    // time and in order. Pages of a trial maker that prepares its trials in
    // advance list the next trials' pages in ``upcoming_pages``, so answering
    // shows the next trial at once. A reply with the page shown after the
    // oldest queued answer is adopted without rebuilding the page; any other reply
    // drops the remaining answers and loads as usual. A rejected answer
    // shows its trial again.
    psynet.resetAnswers = function () {
      // ``handle`` belongs to the trial on screen until it is answered.
      // ``sending`` settles once the queue is sent or sending stops, as
      // ``sendQueuedAnswers`` describes.
      // ``showAgain`` is set when an answer is turned down or couldn't be
      // sent yet, as opposed to the page failing or moving on.
      psynet.answers = {
        queue: [],
        handle: null,
        sending: null,
        showAgain: false,
      };
    };
    psynet.resetAnswers();

    // Leaving would lose the answers not yet saved, so the browser asks
    // first, as it does while recordings upload. psynet.allowUnload() lets
    // only the next unload through, in case that navigation doesn't leave.
    let answersMayBeLost = true;
    window.addEventListener("beforeunload", (event) => {
      if (!answersMayBeLost) {
        answersMayBeLost = true;
        return;
      }
      if (psynet.answers.queue.length) {
        event.preventDefault();
        event.returnValue = "";
      }
    });

    // The pages after the last page the server confirmed, as
    // ``{page_uuid, contents}`` for page modules or ``{page_uuid, html,
    // contents}`` for pages swapped in whole. Every approved reply replaces them.
    psynet.upcomingPages = psynetTemplateData.upcomingPages ?? [];
    // The page that Back shows, as ``{page_uuid, html}``, if it can go back.
    psynet.previousPage = psynetTemplateData.previousPage ?? null;

    // Contents from the last confirmed page onwards, up to the first page that
    // is swapped in whole rather than shown by the page modules.
    psynet.predictedContents = function () {
      let pages = psynet.upcomingPages;
      let end = pages.findIndex((page) => page.html !== undefined);
      return [
        psynet.page.contents,
        ...(end < 0 ? pages : pages.slice(0, end)).map((page) => page.contents),
      ];
    };

    // Show the trial ``offset`` trials after the last confirmed page.
    // Each call's signal is aborted once a newer update() starts or the page
    // is left, so that an update() still awaiting something can step aside.
    psynet.updatePageModules = async function (offset) {
      let [contents, ...upcomingContents] = psynet.predictedContents().slice(offset);
      let response = psynet.createResponseHandle();
      psynet.answers.handle = response;
      if (psynet.updateController) {
        // Not on the page's first update(), as sounds started with the page
        // belong to its first trial.
        psynet.updateController.abort();
        psynet.soundScope = {};
      }
      let controller = new AbortController();
      psynet.updateController = controller;
      let signal = controller.signal;
      let generation = psynet.pageModuleGeneration;
      for (let update of psynet.pageModuleUpdates) {
        // An earlier update() may have answered, or moved to another page.
        if (
          psynet.pageModuleGeneration !== generation ||
          psynet.answers.handle !== response
        ) {
          break;
        }
        try {
          await update({ contents, upcomingContents, response, signal });
        } catch (error) {
          // For example a fetch given the signal.
          if (signal.aborted && error?.name === "AbortError") return;
          throw error;
        }
      }
    };

    // Show a trial without waiting for update() to finish: it may await
    // something until its signal is aborted, which happens only once the page
    // changes, so waiting would hold up the page changes queued behind it.
    // An update() that fails, for example as a sound couldn't load, leaves
    // nothing to answer, so the participant is asked to reload; one that a
    // newer trial or page replaced while it waited is ignored.
    psynet.showPageModuleTrial = function (offset) {
      let generation = psynet.pageModuleGeneration;
      let shown = psynet.updatePageModules(offset);
      let controller = psynet.updateController;
      shown.catch((error) => {
        if (controller?.signal.aborted || psynet.pageModuleGeneration !== generation) {
          return;
        }
        psynet.handleTimelineTransitionFailure(error);
      });
    };

    // What a page module's update() receives as ``response``.
    // Times are performance.now() timestamps, such as an event's timeStamp
    // or a requestAnimationFrame time, so reaction times can be measured from
    // the frame that shows a stimulus to the key press.
    psynet.createResponseHandle = function () {
      let shownAt = performance.now();
      let clockStart = null;
      let marks = {};
      let elapsed = (at) => (at - (clockStart ?? shownAt)) / 1000;
      let handle = {
        // time_taken then runs from this call rather than from update().
        startClock(at = performance.now()) {
          clockStart = at;
        },
        // Records how long after the clock started a step of the trial
        // happened, such as a first choice before a confidence rating.
        mark(name, { at = performance.now() } = {}) {
          marks[name] = elapsed(at);
        },
        answer(value, { at = performance.now() } = {}) {
          let answers = psynet.answers;
          if (answers.handle !== handle) {
            psynet.log.info("Ignored an answer to a trial that is no longer shown.");
            return false;
          }
          answers.handle = null;
          let metadata = {
            time_taken: elapsed(at),
            marks: { ...marks },
            // Comments made since the last answer, as later trials share the page.
            comments: psynet.comments.splice(0),
            // The events of this trial only, as later trials share the page.
            event_log: psynet.trial.eventLog.splice(0),
          };
          // As psynet.nextPage would, for example after a JSPage with media,
          // whose next pages the server sends rendered.
          if (
            psynet.nextRenderedPage() &&
            !psynet.pageState.asynchronousUploadSources?.length
          ) {
            psynet.answerWithRenderedPage(value, metadata);
            return true;
          }
          // showNextPredictedTrial sets nextPageUuid if it shows a trial next.
          // Recordings are only this page's while it shows nothing in advance.
          answers.queue.push({
            value,
            metadata,
            nextPageUuid: undefined,
            withRecordings: !answers.queue.length && !psynet.upcomingPages.length,
          });
          // After the caller's own code, which may still tidy up this trial.
          queueMicrotask(psynet.showNextPredictedTrial);
          psynet.sendAnswers();
          return true;
        },
      };
      return handle;
    };

    // Once the shown trial is answered, show the next one if it is known.
    psynet.showNextPredictedTrial = function () {
      let offset = psynet.answers.queue.length;
      if (
        // Not while an answer that couldn't be sent waits to be shown again.
        !psynet.answers.showAgain &&
        !psynet.pageFailureShown &&
        psynet.answers.handle === null &&
        offset < psynet.predictedContents().length
      ) {
        // The page shown after the last answer, which its reply should be.
        // Set here rather than on answering, as that trial may only become
        // known from a later reply.
        if (offset > 0) {
          let next = psynet.upcomingPages[offset - 1];
          let entry = psynet.answers.queue[offset - 1];
          entry.nextPageUuid = next?.page_uuid;
          entry.nextContents = JSON.stringify(next?.contents);
        }
        psynet.showPageModuleTrial(offset);
      }
    };

    psynet.sendAnswers = async function () {
      let answers = psynet.answers;
      if (answers.sending) return;
      let result = {};
      answers.sending = queueSubmission(async () => {
        let result = await sendQueuedAnswers(answers);
        let retry = result.retry;
        if (retry) {
          // Show the rejected trial again, with the comments made on it. The
          // server's page is that trial, so a rendered page is replaced by
          // loading it. Within the queue, so that nothing queued after the
          // answer, such as Back, goes ahead.
          psynet.comments.unshift(...(retry.metadata.comments ?? []));
          psynet.resetAnswers();
          if (retry.pageUuid === undefined) {
            psynet.showPageModuleTrial(0);
          } else {
            await psynet.loadNextTimelinePageWithReload();
          }
        }
        return result;
      });
      try {
        result = await answers.sending;
      } finally {
        answers.sending = null;
      }
      if (result.sent && psynet.answers === answers && answers.queue.length) {
        // Queued while the last reply was being handled.
        psynet.sendAnswers();
      }
    };

    // Settle to ``{sent: true}`` once the queue is sent or replaced, to
    // ``{retry: entry}`` for an answer turned down or not sent yet, which is
    // shown again, or to ``{}`` if sending stopped, for example as the page
    // failed.
    let sendQueuedAnswers = async function (answers) {
      while (psynet.answers === answers && answers.queue.length) {
        let entry = answers.queue[0];
        answers.showAgain = false;
        let accepted = await psynet.nextPage(
          entry.value,
          entry.metadata,
          undefined,
          undefined,
          {
            background: true,
            pageUuid: entry.pageUuid,
            withRecordings: entry.withRecordings,
            back: entry.back,
          },
        );
        if (!accepted) {
          let showAgain =
            answers.showAgain &&
            psynet.answers === answers &&
            answers.queue[0] === entry;
          return showAgain ? { retry: entry } : {};
        }
      }
      return { sent: true };
    };

    // Whether the reply shows the page expected after the oldest queued
    // answer: the page shown after it, with the contents shown for it, or,
    // if nothing was shown after it, any page but a hold.
    psynet.isExpectedReply = function (response) {
      let entry = psynet.answers.queue[0];
      let page = response.page;
      if (entry === undefined || page?.attributes?.timeline_hold) {
        return false;
      }
      return (
        entry.nextPageUuid === undefined ||
        (page.attributes?.page_uuid === entry.nextPageUuid &&
          JSON.stringify(page.contents) === entry.nextContents)
      );
    };

    // Warn if the reply is the page shown after the oldest queued answer, but
    // with other contents than were shown for it.
    psynet.warnIfContentsChanged = function (response) {
      let entry = psynet.answers.queue[0];
      if (
        entry?.nextPageUuid !== undefined &&
        response.page?.attributes?.page_uuid === entry.nextPageUuid &&
        !response.page?.attributes?.timeline_hold &&
        JSON.stringify(response.page?.contents) !== entry.nextContents
      ) {
        psynet.log.warn(
          "The page shown in advance no longer matches the server's, so PsyNet " +
            "loaded the server's. Its contents may depend on an earlier answer; " +
            "build them from the trial's definition instead.",
        );
      }
    };

    // Return the reply's fragment if the JSPage on screen shows it through
    // update(), which needs the reply to be the expected page and a JSPage
    // with the same layout.
    psynet.keptPageFragment = function (response) {
      let layoutKey = response.timeline_fragment?.layout_key;
      if (
        !psynet.page?.attributes?.shows_trials_itself ||
        !response.page?.attributes?.shows_trials_itself ||
        !psynet.isExpectedReply(response)
      ) {
        return null;
      }
      if (!layoutKey || layoutKey !== psynet.layoutKey) {
        if (psynet.answers.queue[0].nextPageUuid !== undefined) {
          psynet.log.warn(
            "The next trial's page has different HTML from this one, so PsyNet " +
              "couldn't show it in advance. Put what changes between trials in " +
              "the page's contents.",
          );
        }
        return null;
      }
      return psynet.prepareTimelineFragment(response.timeline_fragment);
    };

    // Swap in everything but #main-body, whose trial the JSPage module shows.
    psynet.keepPage = function (fragment) {
      psynet.answers.queue.shift();
      fragment.replacements = fragment.replacements.filter(
        ({ currentElement }) => currentElement.id !== "main-body",
      );
      psynet.commitTimelineFragment(fragment);
      let { prompt, control, response } = psynet.page;
      psynet.refreshTemplateData();
      Object.assign(psynet.page, { prompt, control, response });
      psynet.ensureArrivalUpdates(psynet.page.attributes?.arrival_updates);
      psynet.waiting.start(psynet.page.attributes?.waiting);
      psynet.initEarlyExitButton();
      initModal("comment-modal", "comment-button");
      psynet.pageLoadTime = new Date();
      if (psynetTemplateData.flags.lucidRecruitment) {
        psynet.addBeforeUnloadEventListener();
      }
      psynet.media.prefetch(psynet.page.attributes?.upcoming_media);
      psynet.showNextPredictedTrial();
    };

    // Pages without page modules are shown in advance differently: the
    // server sends the rendered pages of the next trials, each with the page
    // UUID it will have. Answering shows the next one as if the server had
    // sent it, while the answer is sent in the background with the UUID of
    // the page it was given on. A reply with the page already shown is
    // adopted without touching the page.
    psynet.nextRenderedPage = function () {
      let page = psynet.upcomingPages[psynet.answers.queue.length];
      return page?.html === undefined ? null : page;
    };

    psynet.answerWithRenderedPage = async function (rawAnswer, metadata) {
      let page = psynet.nextRenderedPage();
      psynet.pageState.submitting = true;
      psynet.answers.queue.push({
        value: rawAnswer,
        metadata: {
          time_taken: (new Date() - psynet.pageLoadTime) / 1000,
          event_log: psynet.trial.eventLog.splice(0),
          comments: psynet.comments.splice(0),
          ...metadata,
        },
        pageUuid: psynet.submissionPageUuid,
        nextPageUuid: page.page_uuid,
        nextContents: JSON.stringify(page.contents),
        nextLayoutKey: page.layout_key,
      });
      await psynet.swapInPage(page);
      return true;
    };

    // Return a function that runs the tasks passed to it one at a time, in
    // order. With nothing ahead, a task starts at once, so that its checks
    // run before the caller goes on: an answer refused before it is sent is
    // shown again rather than the next trial.
    let serialQueue = function () {
      let tail = Promise.resolve();
      let pending = 0;
      let enqueue = function (task) {
        let start = pending ? tail.then(task) : (async () => task())();
        pending += 1;
        let run = start.finally(() => (pending -= 1));
        // The caller handles a failure; later tasks go ahead regardless.
        tail = run.catch(() => {});
        return run;
      };
      enqueue.pending = () => pending;
      return enqueue;
    };

    // Pages are changed one at a time, in the order asked for, so a reply's
    // page or prefetch waits for a page being swapped in.
    psynet.changePage = serialQueue();

    // Swap in a page rendered in advance and send the queued answers.
    psynet.swapInPage = async function (page) {
      let swap = psynet.changePage(() => psynet.showTimelineFragment(page));
      // Sent at once rather than after the page is ready, which may wait for
      // its media.
      psynet.sendAnswers();
      try {
        await swap;
      } catch (error) {
        await psynet.handleTimelineTransitionFailure(error);
      }
    };

    // Return true if the reply shows the page swapped in after its answer, as
    // it was rendered then.
    psynet.adoptRenderedReply = function (response) {
      let entry = psynet.answers.queue[0];
      if (entry?.pageUuid === undefined || !psynet.isExpectedReply(response)) {
        return false;
      }
      if (entry.nextLayoutKey !== response.timeline_fragment?.layout_key) {
        psynet.log.warn(
          "The page shown in advance no longer matches the server's, so PsyNet " +
            "loaded the server's. Its HTML may depend on an earlier answer; " +
            "pass render_in_advance=False to such a page.",
        );
        return false;
      }
      psynet.answers.queue.shift();
      if (psynetTemplateData.flags.lucidRecruitment) {
        psynet.addBeforeUnloadEventListener();
      }
      // The page being swapped in may still need files that the next pages
      // don't, so they are only dropped once it has loaded them.
      let upcomingMedia = response.page.attributes?.upcoming_media;
      psynet.changePage(() => psynet.media.prefetch(upcomingMedia));
      return true;
    };

    psynet.deactivatePageJavascript = async function (
      activations = psynet.activeJSPageBehaviors,
    ) {
      psynet.pageModuleGeneration += 1;
      psynet.updateController?.abort();
      psynet.updateController = null;
      if (activations === psynet.activeJSPageBehaviors) {
        psynet.activeJSPageBehaviors = [];
      }
      for (let activation of [...activations].reverse()) {
        if (!activation.cleanup) continue;
        try {
          await activation.cleanup();
        } catch (error) {
          psynet.log.warn(
            `Cleanup failed for ${activation.source}: ` +
              (error && error.message ? error.message : String(error)),
          );
        }
      }
    };

    // Shared by full-page and in-place activation. The guarded loader skips
    // js_dependencies already present as blocking head scripts, then replays
    // inert embedded scripts (in-place pages) before page code and modules.
    psynet.activateManagedPageJavascript = async function () {
      await psynet.loadJSDependencies();
      await psynet.executeScriptSequence(psynet.getEmbeddedScripts());
      await psynet.activatePageJavascript();
    };

    psynet.executeScriptSequence = async function (scriptElements) {
      let inlineBuffer = [];

      let flushInlineBuffer = async function () {
        if (inlineBuffer.length === 0) {
          return;
        }
        // Keep grouped inline scripts in a page-local scope. This prevents
        // var/function declarations from one SPA fragment leaking into later
        // fragments while preserving parser order within each inline group.
        psynet.executeInlineScript(
          "(function(){\n" + inlineBuffer.join("\n") + "\n})();",
        );
        inlineBuffer = [];
      };

      for (let script of scriptElements) {
        if (script.type === "application/json") {
          continue;
        }
        // Preserve HTML parser ordering: inline scripts before a linked script
        // run first, then the linked script, then subsequent inline scripts.
        if (script.src) {
          await flushInlineBuffer();
          await psynet.executeExternalScript(script.src);
        } else if (script.textContent.trim() !== "") {
          inlineBuffer.push(script.textContent);
        }
      }

      await flushInlineBuffer();
    };

    // Framework templates and supported page markup may still contain internal
    // scripts. In-place rendering makes them inert; replay them in DOM order
    // after js_dependencies load, skipping duplicate linked libraries.
    psynet.getEmbeddedScripts = function () {
      let mainBody = document.getElementById("main-body");
      if (!mainBody) {
        return [];
      }

      return Array.from(
        mainBody.querySelectorAll('script[type="text/psynet-script"]'),
      );
    };

    psynet.getElementById = function (root, id) {
      if (typeof root.getElementById === "function") {
        return root.getElementById(id);
      }
      return root.querySelector("#" + id);
    };

    psynet.getFragmentAssetScope = function (root = document) {
      return (
        psynet.getElementById(root, "psynet-fragment-assets") ||
        root
      );
    };

    psynet.getPageCssLinks = function (root = document) {
      let scope = psynet.getFragmentAssetScope(root);
      let cssTemplate = psynet.getElementById(scope, "psynet-page-css-links");
      let searchRoot = scope.id === "psynet-fragment-assets" ? scope : cssTemplate;
      if (!searchRoot) {
        return [];
      }
      if (searchRoot.content) {
        return Array.from(
          searchRoot.content.querySelectorAll("link[rel='stylesheet']"),
        );
      }
      return Array.from(searchRoot.querySelectorAll("link[rel='stylesheet']"));
    };

    psynet.getPageStyles = function (root = document) {
      let scope = psynet.getFragmentAssetScope(root);
      let cssTemplate = psynet.getElementById(scope, "psynet-page-css");
      let searchRoot = scope.id === "psynet-fragment-assets" ? scope : cssTemplate;
      if (!searchRoot) {
        return [];
      }
      if (searchRoot.content) {
        return Array.from(searchRoot.content.querySelectorAll("style"));
      }
      return Array.from(searchRoot.querySelectorAll("style"));
    };

    psynet.removePageStylesheetLinks = function () {
      document
        .querySelectorAll("link[data-psynet-fragment-stylesheet]")
        .forEach((link) => link.remove());
    };

    psynet.ensureStylesheetLinks = function (root = document) {
      psynet.removePageStylesheetLinks();

      for (let link of psynet.getPageCssLinks(root)) {
        let href = new URL(link.href, window.location.href).href;
        let alreadyPresent = Array.from(
          document.head.querySelectorAll("link[rel='stylesheet']"),
        ).some((existingLink) => existingLink.href === href);
        if (!alreadyPresent) {
          let newLink = link.cloneNode(false);
          newLink.rel = "stylesheet";
          newLink.href = href;
          newLink.setAttribute("data-psynet-fragment-stylesheet", "true");
          document.head.appendChild(newLink);
        }
      }
    };

    psynet.applyInlinePageStyles = function (root = document) {
      document
        .querySelectorAll("style[data-psynet-fragment-style]")
        .forEach((style) => style.remove());

      // Inline page CSS is page-scoped in SPA mode, so it must be replaced
      // rather than accumulated across fragment swaps.
      for (let style of psynet.getPageStyles(root)) {
        let newStyle = document.createElement("style");
        newStyle.setAttribute("data-psynet-fragment-style", "true");
        newStyle.textContent = style.textContent;
        document.head.appendChild(newStyle);
      }
    };

    psynet.preloadStylesheetLinks = async function (links) {
      let uniqueHrefs = Array.from(
        new Set(
          links.map((link) => new URL(link.href, window.location.href).href),
        ),
      );

      await Promise.all(
        uniqueHrefs.map(
          (href) =>
            new Promise((resolve, reject) => {
              let alreadyLoaded = Array.from(
                document.head.querySelectorAll("link[rel='stylesheet']"),
              ).some((existingLink) => existingLink.href === href);
              if (alreadyLoaded) {
                resolve();
                return;
              }

              let preload = document.createElement("link");
              preload.rel = "preload";
              preload.as = "style";
              preload.href = href;
              preload.setAttribute(
                "data-psynet-fragment-stylesheet-preload",
                "true",
              );
              preload.onload = () => {
                preload.remove();
                resolve();
              };
              preload.onerror = () => {
                preload.remove();
                reject(new Error("Could not preload stylesheet " + href + "."));
              };
              document.head.appendChild(preload);
            }),
        ),
      );
    };

    // ---- Timeline fragment transitions -------------------------------------
    psynet.setTimelineTransitionBusy = function (isBusy) {
      document.body.classList.toggle("timeline-transition-pending", isBusy);
      let mainBody = document.getElementById("main-body");
      if (mainBody) {
        mainBody.setAttribute("aria-busy", isBusy ? "true" : "false");
      }
    };

    psynet.timelineHold = null;
    psynet.arrivalUpdates = null;

    // The server sends the message again on every check. Unless its words have
    // changed, only its countdown is replaced, so that screen readers don't
    // read it out again and a long message keeps its scroll position.
    psynet.updateTimelineHoldMessage = function (message) {
      let indicator = document.getElementById("psynet-timeline-hold-indicator");
      let messageElement = indicator?.querySelector(
        ".psynet-timeline-hold-message",
      );
      if (!messageElement) return;
      let next = document.createElement("template");
      next.innerHTML = message || "";
      let countdowns = (root) =>
        Array.from(
          root.querySelectorAll(
            ".psynet-timeline-hold-countdown[data-release-in-ms]",
          ),
        );
      let words = next.content.cloneNode(true);
      countdowns(words).forEach((element) => {
        element.dataset.releaseInMs = "";
        element.replaceChildren();
        // The starting value, which only screen readers get.
        let spoken = element.nextElementSibling;
        if (spoken?.matches(".visually-hidden")) spoken.replaceChildren();
      });
      let holder = document.createElement("div");
      holder.append(words);
      let current = countdowns(messageElement);
      let replacements = countdowns(next.content);
      if (
        messageElement.shownWords === holder.innerHTML &&
        current.length === replacements.length
      ) {
        current.forEach((element, i) => element.replaceWith(replacements[i]));
      } else {
        messageElement.shownWords = holder.innerHTML;
        messageElement.replaceChildren(next.content);
        indicator.scrollTop = 0;
      }
      psynet.tickTimelineHoldCountdowns();
    };

    // Countdown spans carry a duration from the server, so they are timed
    // against the browser's clock from when they first appear.
    psynet.tickTimelineHoldCountdowns = function () {
      let now = Date.now();
      document
        .querySelectorAll(".psynet-timeline-hold-countdown")
        .forEach((element) => {
          if (element.dataset.releaseInMs === undefined) {
            return;
          }
          if (!element.dataset.releaseAt) {
            element.dataset.releaseAt = String(
              now + Number(element.dataset.releaseInMs || 0),
            );
          }
          let seconds = Math.max(
            0,
            Math.ceil((Number(element.dataset.releaseAt) - now) / 1000),
          );
          if (element.textContent !== String(seconds)) {
            element.textContent = String(seconds);
          }
          // Check straight away at the release time rather than at the next
          // safety poll; the short margin lets the server's clock catch up.
          let releaseAt = Number(element.dataset.releaseAt);
          if (!element.dataset.checked && now >= releaseAt + 300) {
            element.dataset.checked = "true";
            psynet.resumeTimelineHold("countdown");
          }
        });
    };
    setInterval(psynet.tickTimelineHoldCountdowns, 250);

    // A barrier sends a new release time, or null when it no longer knows one.
    psynet.setTimelineHoldCountdowns = function (releaseInMs) {
      document
        .querySelectorAll(".psynet-timeline-hold-countdown")
        .forEach((element) => {
          delete element.dataset.releaseAt;
          delete element.dataset.checked;
          if (releaseInMs === null || releaseInMs <= 0) {
            delete element.dataset.releaseInMs;
            element.textContent = releaseInMs === null ? "…" : "0";
          } else {
            element.dataset.releaseInMs = String(releaseInMs);
          }
        });
      psynet.tickTimelineHoldCountdowns();
    };

    // Background tabs slow their timers down, so check for a release as soon
    // as the tab is shown again rather than at the next poll.
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState !== "visible") {
        return;
      }
      psynet.resumeTimelineHold("visibility change");
      if (psynet.waiting.config && !psynet.waiting.released) {
        psynet.waiting.poll();
      }
    });

    /**
     * Barrier waiting pages (explicit ``waiting_logic``).
     *
     * While a page of a barrier's ``waiting_logic`` is open, the browser asks
     * the server about every 2 seconds whether the barrier has released the
     * participant. On release, ``psynetWaitingRelease`` is dispatched on
     * ``window`` and the page ends after the barrier's ``release_grace``,
     * unless it is submitted first. Meanwhile the header counts down to the
     * end, unless a listener cancels the event. Pages that a release may not end (with
     * ``release_grace=None``) run to their end. A page that the
     * release could end but the server no longer shows, for example because
     * another tab moved on, reloads the timeline.
     * ``psynetWaitingStatus`` carries ``releaseInMs`` for countdowns.
     */
    psynet.waiting = {
      config: null,
      released: false,
      pollingConfig: null,
      pollTimer: null,
      graceTimer: null,
      noticeTimer: null,
      pollIntervalMs: 2000,

      start(config) {
        psynet.waiting.stop();
        if (!config) return;
        psynet.waiting.config = config;
        psynet.waiting.poll();
      },

      stop() {
        clearTimeout(psynet.waiting.pollTimer);
        clearTimeout(psynet.waiting.graceTimer);
        clearInterval(psynet.waiting.noticeTimer);
        if (psynet.waiting.released) {
          psynet.waiting.released = false;
          psynet.hideArrivalNotice();
        }
        psynet.waiting.config = null;
        psynet.waiting.pollingConfig = null;
      },

      async poll() {
        let config = psynet.waiting.config;
        if (!config || psynet.waiting.pollingConfig === config) return;
        psynet.waiting.pollingConfig = config;
        clearTimeout(psynet.waiting.pollTimer);
        let params = new URLSearchParams({
          uniqueId: psynet.uniqueId,
          barrierId: config.barrier_id,
        });
        let status = null;
        try {
          let response = await fetch(`/timeline/waiting_status?${params}`, {
            cache: "no-store",
          });
          if (response.ok) status = await response.json();
        } catch (error) {
          psynet.log.warn("Waiting status check failed.", error);
        }
        if (psynet.waiting.pollingConfig === config) {
          psynet.waiting.pollingConfig = null;
        }
        if (psynet.waiting.config !== config) return;
        if (status) {
          window.dispatchEvent(
            new CustomEvent("psynetWaitingStatus", {
              detail: { releaseInMs: status.release_in_ms },
            }),
          );
          if (status.released && status.ends_page) {
            psynet.waiting.onRelease();
            return;
          }
          if (status.released && config.release_grace_ms === null) {
            psynet.waiting.stop();
            return;
          }
          if (
            status.released &&
            !psynet.pageState.submitting &&
            !psynet.answers.sending
          ) {
            // The release could have ended this page, so the participant has
            // moved past it, for example in another tab.
            psynet.waiting.stop();
            await psynet.loadNextTimelinePageWithReload();
            return;
          }
        }
        psynet.waiting.pollTimer = setTimeout(
          psynet.waiting.poll,
          psynet.waiting.pollIntervalMs,
        );
      },

      onRelease() {
        let config = psynet.waiting.config;
        if (config.release_grace_ms === null) {
          psynet.waiting.stop();
          return;
        }
        psynet.waiting.released = true;
        let showNotice = window.dispatchEvent(
          new CustomEvent("psynetWaitingRelease", {
            cancelable: true,
            detail: { graceMs: config.release_grace_ms },
          }),
        );
        let endsAt = Date.now() + config.release_grace_ms;
        if (!showNotice) {
          psynet.hideArrivalNotice();
        } else if (config.release_notice && config.release_grace_ms > 0) {
          psynet.waiting.showReleaseNotice(config.release_notice, endsAt);
        }
        psynet.waiting.graceTimer = setTimeout(
          psynet.waiting.interrupt,
          config.release_grace_ms,
        );
      },

      // Counts down in the header's status line, which arrival notices then
      // leave alone until the page ends.
      showReleaseNotice(template, endsAt) {
        let shownSeconds = null;
        let render = () => {
          if (!psynet.waiting.released) {
            clearInterval(psynet.waiting.noticeTimer);
            return;
          }
          let seconds = Math.max(1, Math.ceil((endsAt - Date.now()) / 1000));
          // The notice is an aria-live region, so only rewrite it when it changes.
          if (seconds === shownSeconds) return;
          shownSeconds = seconds;
          psynet.showArrivalNotice(template.replace("{SECONDS}", seconds), {
            release: true,
          });
        };
        clearInterval(psynet.waiting.noticeTimer);
        render();
        psynet.waiting.noticeTimer = setInterval(render, 250);
      },

      interrupt() {
        if (!psynet.waiting.config || psynet.timelineHold) return;
        if (
          psynet.pageState.submitting ||
          psynet.answers.sending ||
          !psynet.pageReady
        ) {
          // A submission in flight, including a JSPage's answer sent in the
          // background, may still be rejected, for example by validation;
          // try again once it has settled and the page is ready.
          psynet.waiting.graceTimer = setTimeout(psynet.waiting.interrupt, 500);
          return;
        }
        psynet.sendSubmission(null, { interrupted: true }, {}, undefined, {
          interrupted: true,
        });
      },
    };

    psynet.hideArrivalNotice = function () {
      document.getElementById("psynet-arrival-notice")?.remove();
    };

    psynet.arrivalNoticeSuppressors = 0;

    /**
     * Hide the group arrival notice while a page shows the same information,
     * for example live ticks. Notices that the participant was removed from
     * their group still show. Returns a function that ends the suppression.
     */
    psynet.suppressArrivalNotice = function () {
      psynet.arrivalNoticeSuppressors += 1;
      if (!document.getElementById("psynet-arrival-notice")?.dataset.removed) {
        psynet.hideArrivalNotice();
      }
      let released = false;
      return function () {
        if (released) return;
        released = true;
        psynet.arrivalNoticeSuppressors -= 1;
      };
    };

    psynet.showArrivalNotice = function (
      message,
      { release = false, removed = false } = {},
    ) {
      if (
        !message ||
        (psynet.arrivalNoticeSuppressors > 0 && !release && !removed) ||
        document.body.classList.contains("timeline-held")
      ) {
        return;
      }
      if (psynet.waiting?.released && !release) {
        return;
      }
      let notice = document.getElementById("psynet-arrival-notice");
      if (!notice) {
        notice = document.createElement("div");
        notice.id = "psynet-arrival-notice";
        notice.setAttribute("role", "status");
        notice.setAttribute("aria-live", "polite");
        document.getElementById("timeline-header")?.appendChild(notice);
      }
      notice.textContent = message;
      notice.title = message;
      if (removed) {
        notice.dataset.removed = "true";
      } else {
        delete notice.dataset.removed;
      }
    };

    psynet.applyArrivalNotice = function (notice, { removed = false } = {}) {
      if (psynet.waiting?.released) {
        return;
      }
      if (notice) {
        psynet.showArrivalNotice(notice, { removed });
      } else {
        psynet.hideArrivalNotice();
      }
    };

    psynet.handleArrivalUpdateMessage = function (message) {
      if (message?.type !== "timeline_hold_wake") {
        return;
      }
      (message.targets || []).forEach((target) => {
        if (target.reason === "participant_failed") {
          psynet.moveOnAfterFailure(target.page_uuid);
          return;
        }
        if (
          target.hold_message &&
          psynet.timelineHold &&
          !psynet.timelineHold.hold.silent
        ) {
          psynet.updateTimelineHoldMessage(target.hold_message);
        }
        if (Object.prototype.hasOwnProperty.call(target, "release_in_ms")) {
          psynet.setTimelineHoldCountdowns(target.release_in_ms);
        }
        if (target.refresh) {
          psynet.requestArrivalRefresh();
        } else if (Object.prototype.hasOwnProperty.call(target, "notice")) {
          psynet.applyArrivalNotice(target.notice, { removed: target.removed });
        }
      });
    };

    // The participant was failed from another request, such as the dashboard,
    // while on the page ``pageUuid``: the server now shows the failure page.
    // Held pages are moved on by their hold wake. A pending submission is
    // left to its reply: the server answers a failed participant with the
    // failure page or a stale-page reload, and a failed request reloads.
    // A page shown in advance has its own UUID, so a failure on an earlier
    // page is left to the reply to the answers still being sent. Trials shown
    // in advance on the same page keep its UUID, so the reload drops their
    // unsent answers.
    psynet.moveOnAfterFailure = function (pageUuid) {
      if (
        !pageUuid ||
        pageUuid !== window.pageUuid ||
        psynet.timelineHold
      ) {
        return false;
      }
      if (psynet.pageState.submitting) {
        return false;
      }
      psynet.log.info("Participant failed; loading the next page.");
      psynet.pageState.submitting = true;
      psynet.waiting.stop();
      psynet.stopArrivalUpdates();
      Promise.resolve(psynet.loadNextTimelinePageWithReload()).catch((error) => {
        // The next submit or reload shows the failure page instead.
        psynet.log.warn("Could not load the failure page: " + error);
        psynet.pageState.submitting = false;
      });
      return true;
    };

    // Shows the notice and ready seats of an arrival snapshot. Responses can
    // come back out of order; a later request has seen every arrival an
    // earlier one saw, so older responses are dropped.
    psynet.applyArrivalSnapshot = function (data, request) {
      if (request < (psynet.arrivalSnapshot?.request ?? 0)) return;
      psynet.arrivalSnapshot = { request, pageUuid: window.pageUuid, groups: {} };
      psynet.applyArrivalNotice(data.notice, { removed: data.removed });
      (data.group_ready || []).forEach((ready) => {
        psynet.arrivalSnapshot.groups[ready.group_id] = {
          seats: ready.seats,
          ranOutOfTime: ready.ran_out_of_time || [],
        };
        window.dispatchEvent(
          new CustomEvent("psynetGroupReady", {
            detail: {
              groupId: ready.group_id,
              seats: ready.seats,
              ranOutOfTime: ready.ran_out_of_time || [],
              members: ready.members,
            },
          }),
        );
      });
    };

    // The seats of the members waiting in a group, and of those among them
    // who ran out of time, from this page's latest snapshot.
    psynet.readySeatsFor = function (groupId) {
      const empty = { seats: [], ranOutOfTime: [] };
      const snapshot = psynet.arrivalSnapshot;
      if (snapshot?.pageUuid !== window.pageUuid) return empty;
      return snapshot.groups[groupId] || empty;
    };

    psynet.stopArrivalUpdates = function () {
      if (!psynet.arrivalUpdates) return;
      if (psynet.arrivalUpdates.connection) {
        psynet.arrivalUpdates.connection.close();
      }
      psynet.arrivalUpdates = null;
    };

    psynet.fetchArrivalNotice = function () {
      if (psynet.uniqueId === undefined || typeof $ === "undefined") {
        return;
      }
      psynet.arrivalRequests = (psynet.arrivalRequests || 0) + 1;
      const request = psynet.arrivalRequests;
      const pageUuid = window.pageUuid;
      $.ajax({
        url: "/timeline/arrival_notice",
        cache: false,
        data: { uniqueId: psynet.uniqueId },
      }).done(function (data) {
        // Waiting screens get arrival updates on their own channel.
        if (!psynet.arrivalUpdates && !psynet.timelineHold) {
          return;
        }
        // The answer describes the page that asked for it.
        if (pageUuid !== window.pageUuid) {
          return;
        }
        if (psynet.moveOnAfterFailure(data?.failed_on_page)) {
          return;
        }
        psynet.applyArrivalSnapshot(data || {}, request);
      });
    };

    // Every arrival, join or departure in the group asks each member to
    // fetch again, so requests close together share one fetch.
    psynet.requestArrivalRefresh = function () {
      if (psynet.arrivalRefreshTimer) return;
      psynet.arrivalRefreshTimer = setTimeout(function () {
        psynet.arrivalRefreshTimer = null;
        psynet.fetchArrivalNotice();
      }, 150);
    };

    psynet.ensureArrivalUpdates = function (config) {
      if (!config?.channel || psynet.timelineHold) {
        psynet.stopArrivalUpdates();
        psynet.hideArrivalNotice();
        return;
      }
      if (psynet.arrivalUpdates?.channel === config.channel) {
        psynet.applyArrivalNotice(config.notice, { removed: config.removed });
        psynet.fetchArrivalNotice();
        return;
      }
      psynet.stopArrivalUpdates();
      psynet.arrivalUpdates = {
        channel: config.channel,
        connection: PsyNetWebSocketChannel.connect({
          channel: config.channel,
          confirmListening: true,
          onDirect: psynet.handleArrivalUpdateMessage,
          onOpen: psynet.fetchArrivalNotice,
        }),
      };
      psynet.applyArrivalNotice(config.notice, { removed: config.removed });
    };

    psynet.updatePageForTimelineHold = function (page) {
      psynet.submissionPageUuid = page.attributes.page_uuid;
    };

    // CSS can't measure the strip behind the waiting message, tell whether the
    // message has to scroll, or read the page's background colour.
    psynet.timelineHoldStripObserver = null;

    psynet.fitTimelineHoldStrip = function (indicator) {
      let region = indicator.parentElement;
      if (!region) return;
      let height = region.offsetHeight;
      let previousHeight = indicator.stripHeight ?? 0;
      indicator.stripHeight = height;
      document.documentElement.style.setProperty(
        "--psynet-hold-strip-height",
        height + "px",
      );
      // A longer message shouldn't cover the control being used, but one the
      // participant has scrolled away from stays where it is.
      let focused = document.activeElement;
      if (
        height > previousHeight &&
        focused?.closest("#main-body") &&
        !focused.closest("[inert]")
      ) {
        let bottom = focused.getBoundingClientRect().bottom;
        if (
          bottom > window.innerHeight - height &&
          bottom <= window.innerHeight - previousHeight
        ) {
          focused.scrollIntoView({ block: "nearest" });
        }
      }
      // Browsers differ in whether a scrollable element can be focused, which
      // scrolling it from the keyboard needs.
      if (indicator.scrollHeight > indicator.clientHeight + 1) {
        indicator.tabIndex = 0;
      } else {
        indicator.removeAttribute("tabindex");
      }
      region.style.removeProperty("--psynet-hold-strip-bg");
      let pageColor = getComputedStyle(document.body).backgroundColor;
      if (pageColor === "rgba(0, 0, 0, 0)") {
        pageColor = getComputedStyle(document.documentElement).backgroundColor;
      }
      if (!getComputedStyle(region).backgroundImage.includes(pageColor)) {
        region.style.setProperty("--psynet-hold-strip-bg", pageColor);
      }
    };

    psynet.watchTimelineHoldStrip = function (indicator) {
      psynet.timelineHoldStripObserver?.disconnect();
      psynet.timelineHoldStripObserver = null;
      if (!indicator || typeof ResizeObserver === "undefined") return;
      psynet.fitTimelineHoldStrip(indicator);
      let observer = new ResizeObserver(() =>
        psynet.fitTimelineHoldStrip(indicator),
      );
      observer.observe(indicator.parentElement);
      observer.observe(
        indicator.querySelector(".psynet-timeline-hold-message"),
      );
      psynet.timelineHoldStripObserver = observer;
    };

    psynet.showTimelineHoldIndicator = function (message) {
      let indicator = document.getElementById(
        "psynet-timeline-hold-indicator",
      );
      // A server-rendered indicator (no dynamic flag) means this document is
      // already the neutral fallback. A dynamic chip, including one reused
      // across hold-to-hold hops, still covers a preserved participant page.
      let preservesVisiblePage =
        !indicator || indicator.dataset.timelineHoldDynamic === "true";
      if (!indicator) {
        indicator = document.createElement("div");
        indicator.id = "psynet-timeline-hold-indicator";
        indicator.setAttribute("role", "status");
        indicator.setAttribute("aria-live", "polite");
        indicator.dataset.timelineHoldDynamic = "true";

        let spinner = document.createElement("span");
        spinner.className = "spinner-border spinner-border-sm";
        spinner.setAttribute("aria-hidden", "true");
        indicator.appendChild(spinner);

        let messageElement = document.createElement("span");
        messageElement.className = "psynet-timeline-hold-message";
        indicator.appendChild(messageElement);
        document.getElementById("timeline-hold-region").appendChild(indicator);
      }
      psynet.updateTimelineHoldMessage(message);
      psynet.watchTimelineHoldStrip(indicator);
      if (message) {
        // The hold's own status replaces what the wait page before it said,
        // and a wait page after it is a new wait.
        psynet.clearWaitAnnouncement();
        psynet.announcedWaitMessage = "";
      }
      psynet.hideArrivalNotice();
      document.body.classList.add("timeline-held");
      let mainBody = document.getElementById("main-body");
      if (mainBody) {
        mainBody.inert = preservesVisiblePage;
        mainBody.setAttribute("aria-busy", "true");
      }
      let commentButton = document.getElementById("comment-button");
      if (commentButton) {
        if (indicator.dataset.commentButtonWasDisabled === undefined) {
          indicator.dataset.commentButtonWasDisabled = String(
            commentButton.disabled,
          );
        }
        commentButton.disabled = true;
      }
    };

    psynet.scheduleTimelineHoldCheck = function (controller) {
      if (controller.stopped) return;
      clearTimeout(controller.safetyTimer);
      let jitterMs = Math.random() * 1000;
      controller.safetyTimer = setTimeout(
        () => psynet.resumeTimelineHold("safety poll"),
        controller.hold.safety_poll_ms + jitterMs,
      );
    };

    psynet.scheduleTimelineHoldTimeout = function (controller) {
      clearTimeout(controller.timeoutTimer);
      if (controller.hold.timeout_ms === null) return;
      controller.timeoutTimer = setTimeout(
        () => psynet.resumeTimelineHold("hold timeout"),
        controller.hold.timeout_ms,
      );
    };

    psynet.timelineHoldResumeTimeoutMs = 30000;

    psynet.resumeTimelineHold = async function (reason) {
      let controller = psynet.timelineHold;
      if (!controller || controller.stopped) {
        return false;
      }
      if (controller.resumeInFlight) {
        controller.resumeRequested = true;
        return false;
      }
      if (!psynet.pageReady) {
        controller.resumeRequested = true;
        psynet.scheduleTimelineHoldCheck(controller);
        return false;
      }
      if (psynet.pageState.submitting) {
        controller.resumeRequested = true;
        psynet.scheduleTimelineHoldCheck(controller);
        return false;
      }

      psynet.log.info("Checking timeline hold after " + reason + ".");
      controller.resumeInFlight = true;
      controller.resumeRequested = false;
      clearTimeout(controller.safetyTimer);
      try {
        return await psynet.sendSubmission(null, {}, {}, undefined, {
          timelineHoldResume: true,
        });
      } finally {
        if (psynet.timelineHold === controller) {
          controller.resumeInFlight = false;
          if (controller.resumeRequested) {
            controller.resumeRequested = false;
            setTimeout(
              () => psynet.resumeTimelineHold("queued hold wake"),
              0,
            );
          } else {
            psynet.scheduleTimelineHoldCheck(controller);
          }
        }
      }
    };

    psynet.stopTimelineHold = function () {
      let controller = psynet.timelineHold;
      if (!controller) return;

      controller.stopped = true;
      clearTimeout(controller.safetyTimer);
      clearTimeout(controller.timeoutTimer);
      clearTimeout(controller.busyRetryTimer);
      controller.busyRetryTimer = null;
      if (controller.connection) {
        controller.connection.close();
      }

      psynet.hideTimelineHoldIndicator();
      psynet.timelineHold = null;
      window.dispatchEvent(
        new CustomEvent("timelineHoldEnded", {
          detail: {holdId: controller.hold.hold_id},
        }),
      );
    };

    psynet.hideTimelineHoldIndicator = function () {
      psynet.watchTimelineHoldStrip(null);
      let indicator = document.getElementById(
        "psynet-timeline-hold-indicator",
      );
      if (indicator?.dataset.timelineHoldDynamic === "true") {
        indicator.remove();
      }
      document.body.classList.remove("timeline-held");
      let mainBody = document.getElementById("main-body");
      if (mainBody) {
        mainBody.inert = false;
        mainBody.setAttribute("aria-busy", "false");
      }
      let commentButton = document.getElementById("comment-button");
      if (
        commentButton &&
        indicator?.dataset.commentButtonWasDisabled !== undefined
      ) {
        commentButton.disabled =
          indicator.dataset.commentButtonWasDisabled === "true";
      }
    };

    psynet._connectTimelineHoldSocket = function (controller) {
      controller.connection = PsyNetWebSocketChannel.connect({
        channel: controller.hold.channel,
        confirmListening: true,
        onOpen() {
          if (!controller.stopped) {
            // Catches up on arrivals between rendering and subscribing, for
            // waiting screens that show who is ready.
            if (controller.hold.replaces_page) {
              psynet.fetchArrivalNotice();
            }
            psynet.resumeTimelineHold("websocket connection");
          }
        },
        onDirect(message) {
          if (controller.stopped || message?.type !== "timeline_hold_wake") {
            return;
          }
          psynet.handleArrivalUpdateMessage(message);
          let matchingTarget = (message.targets || []).find(
            (target) => target.wake_token === controller.hold.wake_token,
          );
          if (matchingTarget) {
            window.dispatchEvent(
              new CustomEvent("timelineHoldWakeReceived", {
                detail: {
                  holdId: controller.hold.hold_id,
                  reason: matchingTarget.reason,
                },
              }),
            );
            psynet.resumeTimelineHold("server notification");
          } else if (
            controller.resumeInFlight &&
            (message.targets || []).some((target) => target.wake_token)
          ) {
            // An in-flight resume can consume a later hold whose release is
            // published before its response delivers the new wake token.
            controller.resumeRequested = true;
          }
        },
      });
    };

    psynet.beginTimelineHold = function (hold) {
      psynet.stopArrivalUpdates();
      psynet.waiting.stop();
      let active = psynet.timelineHold;
      if (active && !active.stopped) {
        let previous = active.hold;
        let sameChannel = previous.channel === hold.channel;
        active.hold = hold;
        if (active.busyRetryTimer != null) {
          clearTimeout(active.busyRetryTimer);
          active.busyRetryTimer = null;
        }
        active.busyRetryUsed = false;
        psynet.showTimelineHoldIndicator(hold.message);
        psynet.scheduleTimelineHoldCheck(active);
        psynet.scheduleTimelineHoldTimeout(active);
        if (!sameChannel) {
          if (active.connection) {
            active.connection.close();
          }
          psynet._connectTimelineHoldSocket(active);
        }
        // A later hold reuses the overlay, so there is no Ended/Started pair.
        if (previous.wake_token !== hold.wake_token) {
          window.dispatchEvent(
            new CustomEvent("timelineHoldChanged", {
              detail: {holdId: hold.hold_id, previousHoldId: previous.hold_id},
            }),
          );
        }
        return;
      }

      psynet.stopTimelineHold();
      psynet.showTimelineHoldIndicator(hold.message);
      let controller = {
        connection: null,
        hold: hold,
        resumeInFlight: false,
        resumeRequested: false,
        busyRetryUsed: false,
        busyRetryTimer: null,
        safetyTimer: null,
        stopped: false,
        timeoutTimer: null,
      };
      psynet.timelineHold = controller;
      psynet.scheduleTimelineHoldCheck(controller);
      psynet.scheduleTimelineHoldTimeout(controller);
      psynet._connectTimelineHoldSocket(controller);
      window.dispatchEvent(
        new CustomEvent("timelineHoldStarted", {
          detail: {holdId: hold.hold_id},
        }),
      );
    };

    // The text a screen reader would read: line breaks separate words, images
    // give their alternative text, and hidden content is left out.
    psynet.getSpokenText = function (element) {
      let read = (node) => {
        if (node.nodeType === Node.TEXT_NODE) return node.data;
        if (node.nodeType !== Node.ELEMENT_NODE) return "";
        let style = getComputedStyle(node);
        if (
          node.getAttribute("aria-hidden") === "true" ||
          style.display === "none" ||
          style.visibility === "hidden"
        ) {
          return "";
        }
        if (node.tagName === "BR") return " ";
        if (node.tagName === "IMG") return " " + node.alt + " ";
        let text = Array.from(node.childNodes, read).join("");
        return style.display === "inline" ? text : " " + text + " ";
      };
      return read(element).replace(/\s+/g, " ").trim();
    };

    psynet.announcedWaitMessage = "";
    psynet.waitAnnouncementTimer = null;

    psynet.clearWaitAnnouncement = function () {
      clearTimeout(psynet.waitAnnouncementTimer);
      let announcement = document.getElementById("psynet-wait-announcement");
      if (announcement) announcement.textContent = "";
    };

    // The announcement lives outside the timeline fragment, so a run of wait
    // pages with the same message is read out once rather than every time. It
    // is cleared once read, so that someone browsing the page meets the
    // message only in the card.
    psynet.announceWaitPage = function () {
      let waitPage = document.getElementById("wait-page");
      let message = waitPage ? psynet.getSpokenText(waitPage) : "";
      if (message === psynet.announcedWaitMessage) return;
      psynet.announcedWaitMessage = message;
      psynet.clearWaitAnnouncement();
      let announcement = document.getElementById("psynet-wait-announcement");
      if (announcement && message) {
        announcement.textContent = message;
        psynet.waitAnnouncementTimer = setTimeout(
          psynet.clearWaitAnnouncement,
          5000,
        );
      }
    };

    psynet.finalizePageReady = async function () {
      const generation = psynet.pageModuleGeneration;
      await new Promise((resolve) => setTimeout(resolve, 0));
      psynet.announceWaitPage();
      psynet.setPageReady(true);
      await psynet.trial.registerEvent("pageReady");
      let hold = psynet.page.attributes?.timeline_hold;
      if (hold) {
        psynet.beginTimelineHold(hold);
      }
      psynet.ensureArrivalUpdates(psynet.page.attributes?.arrival_updates);
      psynet.waiting.start(psynet.page.attributes?.waiting);
      // An in-place page stays dimmed until here, not while update() awaits.
      psynet.setTimelineTransitionBusy(false);
      // Page modules show the trial only once it can be answered.
      // Stop once the participant has moved on to another page, whose own
      // finalizePageReady shows its trial.
      if (psynet.pageModuleGeneration !== generation) return;
      if (psynet.pageModuleUpdates?.length) {
        psynet.showPageModuleTrial(0);
      }
    };

    psynet.prepareTimelineFragment = function (payload) {
      if (!payload || typeof payload.html !== "string" || payload.html === "") {
        throw new Error("Missing timeline fragment HTML payload.");
      }

      let template = document.createElement("template");
      template.innerHTML = payload.html.trim();

      // Footer and the Leave modal are optional (hidden/empty pages omit
      // them). The hold overlay stays required so inplace swaps keep a
      // stable host for wait/barrier UI.
      let requiredIds = [
        "timeline-header",
        "timeline-hold-region",
        "main-body",
        "psynet-template-data",
      ];

      let replacements = requiredIds.map((id) => {
        let nextElement = template.content.querySelector("#" + id);
        let currentElement = document.getElementById(id);
        if (!nextElement || !currentElement) {
          throw new Error(
            "Failed to apply timeline fragment payload: missing element #" + id + ".",
          );
        }
        return { currentElement, nextElement };
      });

      // The footer is optional and can differ between pages: show_footer =
      // false omits it, and so does a footer that would have nothing in it.
      // Insert, remove, or replace it rather than demanding that it exists.
      // The media-download bar is reconciled after the footer swap: it is
      // nested in the footer on some pages and a sibling on others, so it
      // cannot share this insert/remove/replace loop.
      let optionalIds = ["footer", "early-exit-modal"];
      let optionalChanges = optionalIds.map((id) => ({
        id,
        nextElement: template.content.querySelector("#" + id),
        currentElement: document.getElementById(id),
      }));

      return {
        payload,
        template,
        replacements,
        optionalChanges,
        stylesheetLinks: psynet.getPageCssLinks(template.content),
      };
    };

    psynet.reconcileMediaDownloadBar = function (template, root) {
      // After the footer has been swapped, a nested next bar is already in
      // the document (it travelled with the footer) and a standalone next bar
      // is still in the template. Mixed pages (Lucid screening without a
      // terminate button, then a later page with one) used to skip the bar
      // entirely and leave either two rails or none.
      const nextStandalone = template.content.querySelector(
        "#media-download-progress-bar",
      );
      const liveBars = Array.from(
        document.querySelectorAll("#media-download-progress-bar"),
      );
      if (nextStandalone !== null) {
        liveBars.forEach((bar) => {
          if (bar !== nextStandalone) bar.remove();
        });
        if (root !== null && nextStandalone.parentNode !== root) {
          root.appendChild(nextStandalone);
        }
      } else {
        liveBars.forEach((bar) => {
          if (bar.closest("#footer") === null) bar.remove();
        });
      }
    };

    psynet.preloadTimelineFragmentAssets = async function (fragment) {
      await psynet.preloadStylesheetLinks(fragment.stylesheetLinks);
    };

    psynet.commitTimelineFragment = function (fragment) {
      psynet.ensureStylesheetLinks(fragment.template.content);
      psynet.applyInlinePageStyles(fragment.template.content);

      let shownProgress = document.getElementById("timeline-progress-bar")?.style.width;
      fragment.replacements.forEach(({ currentElement, nextElement }) => {
        currentElement.replaceWith(nextElement);
      });
      // Slide the new progress bar from the old width rather than jump.
      let progressBar = document.getElementById("timeline-progress-bar");
      if (
        progressBar &&
        shownProgress &&
        shownProgress !== progressBar.style.width &&
        !window.matchMedia("(prefers-reduced-motion: reduce)").matches
      ) {
        progressBar.animate(
          [{ width: shownProgress }, { width: progressBar.style.width }],
          { duration: 600, easing: "ease" },
        );
      }

      let root = document.getElementById("timeline-root");
      (fragment.optionalChanges || []).forEach(({ currentElement, nextElement }) => {
        if (currentElement !== null && nextElement !== null) {
          currentElement.replaceWith(nextElement);
        } else if (currentElement !== null) {
          currentElement.remove();
        } else if (nextElement !== null && root !== null) {
          root.appendChild(nextElement);
        }
      });
      psynet.reconcileMediaDownloadBar(fragment.template, root);

      if (fragment.payload.page_uuid !== undefined) {
        window.pageUuid = fragment.payload.page_uuid;
      }
      psynet.layoutKey = fragment.payload.layout_key ?? null;
    };

    psynet.deactivateTimelineFragmentLifecycle = async function () {
      if (psynet.trial) {
        await psynet.trial.stop({ force: true });
      }
      await psynet.deactivatePageJavascript();
      await psynet.cleanupPageResources();
      psynet.clearLucidTermination();
      psynet.resetPageState();
    };

    psynet.activateTimelineFragmentLifecycle = async function () {
      // Architecture: docs/developer/page_lifecycle.rst
      // A full page reload used to clear old handlers, globals, and transient
      // page state automatically. In inplace mode we must recreate that
      // lifecycle explicitly before we can mark the new page as ready.
      psynet.refreshTemplateData();
      await psynet.releaseUnusedRecordingStreams();
      await psynet.rebuildTrial();
      await psynet.activateManagedPageJavascript();
      psynet.trialProgress = createTrialProgress();
      psynet.initLucidTermination();
      psynet.initEarlyExitButton();
      await psynet.initPage();
      await psynet.finalizePageReady();
      psynet.log.info("Timeline fragment activation complete.");
    };

    psynet.loadNextTimelinePageFromResponse = async function (payload) {
      psynet.log.info("Applying next timeline fragment directly from /response.");
      psynet.setTimelineTransitionBusy(true);
      // Failure presentation belongs to the response boundary, which catches
      // errors from this function and invokes handleTimelineTransitionFailure
      // exactly once.
      await psynet.showTimelineFragment(payload);
    };

    // Replace the page with a fragment, from a reply or rendered in advance.
    psynet.showTimelineFragment = async function (payload) {
      psynet.setPageReady(false);
      await psynet.deactivateTimelineFragmentLifecycle();
      let fragment = psynet.prepareTimelineFragment(payload);
      await psynet.preloadTimelineFragmentAssets(fragment);
      psynet.commitTimelineFragment(fragment);
      try {
        await psynet.activateTimelineFragmentLifecycle();
      } catch (error) {
        // The new DOM is already committed. Unwind any trial, managed scripts,
        // legacy cleanup callbacks, and media initialized before activation
        // failed; the response boundary will present the refresh message.
        try {
          await psynet.deactivateTimelineFragmentLifecycle();
        } catch (cleanupError) {
          psynet.log.warn(
            "Failed to clean up an incomplete page activation: " +
              (cleanupError && cleanupError.message
                ? cleanupError.message
                : String(cleanupError)),
          );
        }
        throw error;
      }
    };

    psynet.handleTimelineTransitionFailure = async function (error, message) {
      psynet.stopTimelineHold();
      psynet.setPageReady(false);
      // The participant is told to reload; nextPage must not then tell them
      // to wait for the page to load (for example after an automatic submit).
      psynet.pageFailureShown = true;
      psynet.pageState.submitting = false;
      // Answers not yet sent are lost on reload, which needn't be confirmed.
      psynet.resetAnswers();
      psynet.setTimelineTransitionBusy(false);
      psynet.response.disable();
      psynet.submit.disable();
      psynet.log.error(error.stack || String(error));
      await psynet.alert(
        message ||
          "The next timeline page could not be loaded. Please refresh the page and try again.",
      );
    };

    psynet.waitForEventListener = async function (target, type) {
      await new Promise((resolve) => {
        target.addEventListener(type, () => resolve(), { once: true });
      });
    };

    class PsyNetError extends Error {
      constructor(message) {
        super(message);
        this.name = "PsyNetError"; // (2)
      }
    }

    psynet.log = {};

    psynet.log.max = 100;
    psynet.log.counter = 0;

    psynet.log.generic = function (msg, level) {
      if (
        level !== "error" &&
        level !== "warning" &&
        level !== "info" &&
        level !== "debug"
      ) {
        throw new Error("Invalid log level: " + level);
      }

      let time = new Date();
      console.log(
        "LOG (" +
          level.toUpperCase() +
          ") at " +
          time.toLocaleTimeString() +
          ": " +
          msg,
      );

      if (level != "debug" && psynet.log.counter < psynet.log.max) {
        psynet.log.counter += 1;
        const route = "/log/" + level + "/" + psynetTemplateData.uniqueId;

        dallinger.post(route, { message: msg });
      }
    };

    psynet.log.error = function (msg) {
      var msgWithBrowserInfo =
        msg + "\n    " + "Platform: " + platform.toString();
      psynet.log.generic(msgWithBrowserInfo, "error");
    };

    psynet.log.warning = function (msg) {
      psynet.log.generic(msg, "warning");
    };

    psynet.log.warn = psynet.log.warning;

    psynet.log.info = function (msg) {
      psynet.log.generic(msg, "info");
    };

    psynet.log.debug = function (msg) {
      psynet.log.generic(msg, "debug");
    };

    let Trial = function () {
      let trial = {
        state: null,
        events: {},
        timers: [],
        intervals: [],
        eventLog: [],
        inProgress: false,
        stopping: false,
        stopped: false,
      };

      trial.reset = function () {
        trial.state = null;
        trial.inProgress = false;
        trial.stopped = false;
        trial.startTime = null;
        Object.values(trial.events).forEach((e) => e.reset());
      };

      let Event = function (id, spec) {
        let event = {
          id: id,
          toBeTriggered: [],
          triggerCondition: spec.trigger_condition,
          delay: spec.delay,
          once: spec.once,
          handlers: [],
          happened: false,
          message: spec.message,
          messageColor: spec.message_color,
          js: spec.js,
        };
        event.isTriggeredBy = spec.is_triggered_by.map((t) => {
          let trigger = {
            delay: t.delay,
            triggeringEvent: t.triggering_event,
            fired: false,
            triggeredEvent: event,
          };
          trigger.fire = function (info) {
            trigger.fired = true;
            trigger.triggeredEvent.checkTriggers(info);
          };
          return trigger;
        });

        event.checkTriggers = function (info) {
          if ((trial.stopping || trial.stopped) && id !== "trialStopped") {
            return;
          }
          let allTriggersFired = event.isTriggeredBy.every(
            (trigger) => trigger.fired,
          );
          if (
            (event.triggerCondition == "any" || allTriggersFired) &&
            !(event.once && event.happened)
          ) {
            trial.setTimer(
              () => trial.registerEvent(id, { info: info }),
              event.delay * 1000,
            );
          }
        };

        event.propagateTriggers = function () {
          event.isTriggeredBy.forEach((trigger) => {
            let triggeringEvent = trial.events[trigger.triggeringEvent];
            if (!triggeringEvent) {
              triggeringEvent = genericEvent(trigger.triggeringEvent);
              trial.events[trigger.triggeringEvent] = triggeringEvent;
            }

            triggeringEvent.toBeTriggered.push(trigger);
          });
        };

        event.resetTriggers = function () {
          event.isTriggeredBy.forEach((trigger) => {
            trigger.fired = false;
          });
        };

        event.reset = function () {
          event.happened = false;
          event.resetTriggers();
        };

        event.showMessage = function () {
          if (event.message !== null) {
            psynet.trialProgress.setText(event.message, event.messageColor);
          }
        };

        event.runJS = function (info) {
          if (event.js !== null) {
            Function("info", unescape(event.js))(info);
          }
        };

        event.runHandlers = async function (info) {
          let handlers = event.handlers;

          // Sort in order of decreasing priority
          handlers.sort((a, b) => -(a.priority - b.priority));

          for (const handler of handlers) {
            trial.pendingEventHandlers.add(id);
            try {
              await handler.func(info);
            } catch (error) {
              // Only V8 starts error.stack with the message.
              let details = String(error);
              if (error && error.stack) {
                details = error.stack.includes(details)
                  ? error.stack
                  : details + "\n" + error.stack;
              }
              psynet.log.error(
                "Error in trial handler for event " + id + ": " + details,
              );
              throw error;
            } finally {
              trial.pendingEventHandlers.remove(id);
            }
          }
        };

        event.hitTriggers = function (info) {
          if ((trial.stopping || trial.stopped) && id !== "trialStop") {
            return;
          }
          for (const target of event.toBeTriggered) {
            trial.setTimer(() => target.fire(info), target.delay * 1000);
          }
        };

        return event;
      };

      let genericEvent = function (id) {
        // We use snake_case here to mirror the specification format
        // that comes from the Python back-end
        return Event(id, {
          is_triggered_by: [],
          trigger_condition: "all",
          delay: 0.0,
          once: false,
        });
      };

      trial.initEvents = function () {
        let rawEvents = psynetTemplateData.events;
        Object.entries(rawEvents).forEach(
          ([id, spec]) => (trial.events[id] = Event(id, spec)),
        );
        Object.values(trial.events).forEach((event) =>
          event.propagateTriggers(),
        );
      };

      trial.initEvents();

      // TODO: Distinguish page-scoped timers from trial-cycle timers. Some
      // pages use delayed trial events for page-level gating across prompt
      // loops, so normal trial restarts must not clear all timers blindly.
      trial.setTimer = function (handler, timeout) {
        let timer = setTimeout(handler, timeout);
        trial.timers.push(timer);
        return timer;
      };

      trial.setRepeatingTimer = function (handler, interval) {
        let timer = setInterval(handler, interval);
        trial.intervals.push(timer);
        return timer;
      };

      trial.clearTimers = function () {
        trial.timers.forEach((timer) => clearTimeout(timer));
        trial.intervals.forEach((interval) => clearInterval(interval));
        trial.timers = [];
        trial.intervals = [];
      };

      trial.pendingEventHandlers = (() => {
        let data = {};
        return {
          data: data,

          add: function (id) {
            let time = new Date();
            data[id] = {
              timeStarted: time,
            };
          },

          remove: function (id) {
            delete data[id];
          },

          waitFor: async function (providedOptions) {
            let options = {
              pollInterval: 0.005,
              timeOut: 10,
              ignore: [],
            };

            Object.assign(options, providedOptions);

            let timer = 0;

            function queueIsEmpty() {
              let pendingHandlers = Object.keys(data);
              let filteredHandlers = pendingHandlers.filter(
                (id) => !options.ignore.includes(id),
              );
              return filteredHandlers.length == 0;
            }

            function checkQueue() {
              return new Promise((resolve, reject) => {
                let poller = setInterval(() => {
                  if (queueIsEmpty()) {
                    clearInterval(poller);
                    resolve();
                  } else {
                    timer += options.pollInterval;
                    if (timer >= options.timeOut) {
                      let pendingHandlers = Object.keys(data);
                      reject();
                      clearInterval(poller);
                      throw new Error(
                        "Timed out when waiting for event handlers to complete. Pending handlers: " +
                          pendingHandlers.join(", "),
                      );
                    }
                  }
                }, options.pollInterval);
              });
            }

            await checkQueue();
          },
        };
      })();

      trial.logEvent = function (id, info) {
        let time = new Date();
        trial.eventLog.push({
          eventType: id,
          localTime: time,
          info: info,
        });
        psynet.log.debug(id);
      };

      trial.registerEvent = async function (id, providedOptions) {
        if (
          (trial.stopping || trial.stopped) &&
          !["trialStop", "trialStopped"].includes(id)
        ) {
          return;
        }
        let options = {
          info: null,
          once: false,
        };
        Object.assign(options, providedOptions);

        let event = trial.events[id];
        if (event !== undefined && event.happened && options.once) {
          return;
        }

        trial.state = id;
        trial.logEvent(id, options.info);
        if (
          [
            "trialPrepare",
            "trialStart",
            "promptStart",
            "promptEnd",
            "trialFinish",
            "trialStop",
            "trialStopped",
            "responseEnable",
            "submitEnable",
          ].includes(id)
        ) {
          psynet.log.info("Registered trial event: " + id + ".");
        }

        if (event !== undefined) {
          event.happened = true;
          event.showMessage();
          event.runJS(options.info);
          await event.runHandlers(options.info);
          if (
            (trial.stopping || trial.stopped) &&
            !["trialStop", "trialStopped"].includes(id)
          ) {
            return;
          }
          event.hitTriggers(options.info);
        }
      };

      trial.onEvent = function (id, handler, providedOptions) {
        if (typeof handler !== "function") {
          throw new Error("Handler must be a function in trial.onEvent");
        }
        // Higher priority values are executed first
        let options = {
          priority: 0.0,
        };
        Object.assign(options, providedOptions);

        let event = trial.events[id];
        if (event === undefined) {
          event = genericEvent(id);
          trial.events[id] = event;
        }
        event.handlers.push({
          func: handler,
          priority: options.priority,
        });
      };

      // Wall-clock seconds, independent of audio: a suspended AudioContext's
      // clock stands still, which would freeze the trial progress display.
      trial.getGlobalTime = function () {
        return performance.now() / 1000;
      };

      trial.listEvents = function () {
        return Object.keys(trial.events);
      };

      trial.init = async function () {
        // Should only be called once, on page load
        await trial.registerEvent("trialConstruct");
        $("#buttonStart").attr("disabled", false);
      };

      trial.stop = async function (providedOptions) {
        /**
         * Can be called manually to stop the trial.
         * Is idempotent (you can call it multiple times
         * with no bad side effects).
         */
        let options = {
          force: false,
        };
        Object.assign(options, providedOptions);

        if (trial.stopping || trial.stopped) {
          return;
        }
        if (!options.force && !trial.inProgress) {
          return;
        }
        trial.stopping = true;
        trial.clearTimers();
        trial.inProgress = false;
        try {
          await this.pendingEventHandlers.waitFor();
          await trial.registerEvent("trialStop");
          trial.reset();
          trial.stopped = true;
        } finally {
          trial.stopping = false;
        }
      };

      trial.restart = async function (providedOptions) {
        // Can be called manually at an arbitrary point to restart the trial
        let options = {
          from: "trialPrepare",
        };
        Object.assign(options, providedOptions);

        await trial.stop();
        trial.reset();
        trial.inProgress = true;
        await trial.registerEvent(options.from);
      };

      return trial;
    };

    let registerCoreTrialHandlers = function (trial) {
      trial.onEvent("trialConstruct", async function () {
        await psynet.media.init();
        $(".wait-for-media-load").removeAttr("disabled");
        psynet.media.prefetch(psynet.page.attributes?.upcoming_media);
      });

      trial.onEvent("trialPrepare", function () {
        trial.inProgress = true;
      });

      trial.onEvent("trialFinished", function () {
        trial.inProgress = false;
      });

      trial.onEvent("trialStopped", function () {
        trial.inProgress = false;
      });

      trial.onEvent("responseEnable", psynet.response.enable);
      trial.onEvent("submitEnable", psynet.submit.enable);
    };

    psynet.submit = {
      // .sd-navigation__complete-btn is the complete button in SurveyJS
      enable: () =>
        $(".submit, .sd-navigation__complete-btn").removeAttr("disabled"),
      disable: () =>
        $(".submit, .sd-navigation__complete-btn").attr("disabled", "disabled"),
    };

    psynet.response = {
      staged: {
        rawAnswer: null,
        metadata: {},
        blobs: {},
      },
      enable: () => $(".response").removeAttr("disabled"),
      disable: () => $(".response").attr("disabled", "disabled"),
    };

    psynet.submissionControlState = null;

    psynet.captureSubmissionControlState = function () {
      if (psynet.submissionControlState !== null) return;
      psynet.submissionControlState = {
        controls: Array.from(
          document.querySelectorAll(
            ".response, .submit, .sd-navigation__complete-btn",
          ),
          (element) => ({ element, disabled: element.disabled }),
        ),
        pendingButtons: [],
      };
    };

    // Covers the clicked button's label with a spinner until the submission
    // finishes; restoreSubmissionControlState removes it if the page stays.
    psynet.showSubmissionSpinner = function (button) {
      if (!button || psynet.submissionControlState === null) return;
      let spinner = document.createElement("span");
      spinner.className = "psynet-button-spinner spinner-border spinner-border-sm";
      spinner.setAttribute("aria-hidden", "true");
      button.appendChild(spinner);
      button.classList.add("psynet-button-pending");
      button.setAttribute("aria-busy", "true");
      psynet.submissionControlState.pendingButtons.push({ button, spinner });
    };

    psynet.restoreSubmissionControlState = function () {
      if (psynet.submissionControlState === null) {
        psynet.response.enable();
        psynet.submit.enable();
        return;
      }
      psynet.submissionControlState.controls.forEach(({ element, disabled }) => {
        if (element.isConnected) element.disabled = disabled;
      });
      psynet.submissionControlState.pendingButtons.forEach(({ button, spinner }) => {
        spinner.remove();
        button.classList.remove("psynet-button-pending");
        button.removeAttribute("aria-busy");
      });
      psynet.submissionControlState = null;
    };

    psynet.clearSubmissionControlState = function () {
      psynet.submissionControlState = null;
    };

    psynet.rebuildTrial = async function () {
      if (psynet.trial) {
        await psynet.trial.stop({ force: true });
      }
      psynet.trial = Trial();
      registerCoreTrialHandlers(psynet.trial);
    };

    psynet.trial = Trial();
    registerCoreTrialHandlers(psynet.trial);

    psynet.media.types = ["audio", "image", "html", "video"];
    psynet.media.data = {};

    psynet.media.sounds = [];

    psynet.media.loaded = false;

    psynet.media.objectUrls = new Set();

    psynet.media.activeRequests = new Set();
    psynet.media.loadGeneration = 0;

    psynet.media.downloadProgress = {
      byFile: {},
    };

    psynet.media.types.forEach(function (mediaType) {
      psynet.media.downloadProgress.byFile[mediaType] = {};
    });

    psynet.media.downloadProgress.set = function (mediaType, fileId, value) {
      psynet.media.downloadProgress.byFile[mediaType][fileId] = value;
      psynet.media.downloadProgress.updateDisplay();
    };

    psynet.media.downloadProgress.getTotal = function () {
      let res = [];
      Object.values(psynet.media.downloadProgress.byFile).forEach(
        function (processes) {
          Object.values(processes).forEach(function (i) {
            res.push(i);
          });
        },
      );
      return psynet.utils.mean(res);
    };

    psynet.media.downloadProgress.bar = function () {
      return document.getElementById("media-download-progress-bar");
    };

    psynet.media.downloadProgress.updateDisplay = function () {
      let bar = psynet.media.downloadProgress.bar();
      if (bar !== null) {
        const total = Math.round(psynet.media.downloadProgress.getTotal());
        bar.style.width = total + "%";
        if (bar.parentElement?.id !== "footer") {
          bar.hidden = total >= 100;
        }
      }
    };

    psynet.media.downloadProgress.reset = function () {
      psynet.media.types.forEach(function (mediaType) {
        psynet.media.downloadProgress.byFile[mediaType] = {};
      });
      let bar = psynet.media.downloadProgress.bar();
      if (bar !== null) {
        bar.style.width = "0%";
        if (bar.parentElement?.id !== "footer") {
          bar.hidden = false;
        }
      }
    };

    // The last thing we expect of the user is that the resources, that need to be loaded, are dumped as a json:
    // For example here, we request a batch file that contains three files and we request a single file
    // As we can see each file has a ID and a url where the file is stored
    psynet.media.requests = psynetTemplateData.mediaRequests;

    // psynet.media.requests = {
    //     "audio": {
    //         "batch": {
    //             "url": "file_concatenated.mp3",
    //             "ids": ["funk_game_loop", "honey_bee", "there_it_is"],
    //             "type": "batch"
    //         },
    //         "bier": "bier.wav"
    //     }
    // };

    psynet.media.stopAllAudio = function (options) {
      if (typeof stop_all_tonejs_audio === "function") {
        stop_all_tonejs_audio();
      }
      return Promise.all(
        psynet.media.sounds.slice().map(function (sound) {
          return sound.stop(options);
        }),
      );
    };

    psynet.media.isCurrentLoadGeneration = function (loadGeneration) {
      return (
        loadGeneration === undefined ||
        loadGeneration === psynet.media.loadGeneration
      );
    };

    // Sounds that loadAudio has loaded or is loading, by id.
    let audioLoads = new Map();

    psynet.media.invalidateActiveLoads = function () {
      psynet.media.loadGeneration += 1;
      // Sounds loaded for an earlier page belong to that page.
      audioLoads.clear();
      Array.from(psynet.media.activeRequests).forEach(function (request) {
        try {
          request.abort();
        } catch (error) {
          psynet.log.warn(
            "Failed to abort media request: " +
              (error && error.message ? error.message : String(error)),
          );
        }
      });
      psynet.media.activeRequests.clear();
    };

    psynet.media.registerObjectUrl = function (url) {
      if (typeof url === "string" && url.startsWith("blob:")) {
        psynet.media.objectUrls.add(url);
      }
      return url;
    };

    psynet.media.revokeObjectUrl = function (url) {
      if (!(typeof url === "string" && url.startsWith("blob:"))) {
        return;
      }
      try {
        URL.revokeObjectURL(url);
      } catch (error) {
        psynet.log.warn(
          "Failed to revoke object URL: " + (error && error.message ? error.message : String(error)),
        );
      } finally {
        psynet.media.objectUrls.delete(url);
      }
    };

    psynet.media.stopStream = function (stream) {
      if (!stream || typeof stream.getTracks !== "function") {
        return;
      }
      stream.getTracks().forEach(function (track) {
        if (track && typeof track.stop === "function") {
          track.stop();
        }
      });
    };

    psynet.cleanupPageResources = async function () {
      psynet.log.info("Cleaning page resources before swapped-page activation.");
      psynet.media.invalidateActiveLoads();
      await psynet.media.stopAllAudio({ fadeOut: 0 });

      let clearPlayer = function (player) {
        if (!player) {
          return;
        }
        if (player.tagName === "VIDEO") {
          try {
            player.pause();
          } catch (error) {}
          player.removeAttribute("src");
          if (typeof player.load === "function") {
            player.load();
          }
        } else if (player.tagName === "IMG") {
          player.removeAttribute("src");
        }
      };

      Object.values(psynet.media.data).forEach(function (entries) {
        Object.values(entries || {}).forEach(function (entry) {
          if (!entry) {
            return;
          }
          if (entry.objectUrl) {
            psynet.media.revokeObjectUrl(entry.objectUrl);
          }
          if (entry.url) {
            psynet.media.revokeObjectUrl(entry.url);
          }
          clearPlayer(entry.player);
        });
      });

      Array.from(psynet.media.objectUrls).forEach(function (url) {
        psynet.media.revokeObjectUrl(url);
      });

      psynet.media.types.forEach(function (mediaType) {
        psynet.media.data[mediaType] = {};
        psynet[mediaType] = psynet.media.data[mediaType];
      });
      psynet.media.sounds = [];
      psynet.media.loaded = false;
      psynet.media.downloadProgress.reset();
    };

    psynet.media.getMicrophoneMetadataFromAudioStream = function (stream) {
      var audioTracks = stream.getAudioTracks();
      if (audioTracks.length === 0) {
        psynet.log.error("No tracks found");
        return {};
      } else if (audioTracks.length > 1) {
        psynet.log.warn(
          "Expected exactly one audio track, but got " +
            audioTracks.length +
            " tracks. " +
            "Recording the first track.",
        );
      }

      var audioTrack = audioTracks[0];
      const audioTrackSettings = audioTrack.getSettings();
      return {
        microphone: {
          label: audioTrack.label,
          enabled: audioTrack.enabled,
          muted: audioTrack.muted,
          channelCount: audioTrackSettings.channelCount,
          autoGainControl: audioTrackSettings.autoGainControl,
          echoCancellation: audioTrackSettings.echoCancellation,
          noiseSuppression: audioTrackSettings.noiseSuppression,
          latency: audioTrackSettings.latency,
          sampleRate: audioTrackSettings.sampleRate,
          sampleSize: audioTrackSettings.sampleSize,
        },
      };
    };

    class NullAudioContext {
      get currentTime() { return Date.now() / 1000; }
      get state() { return "unavailable"; }
      static _unavailable() {
        throw new Error(
          "AudioContext is not available in this browser. " +
          "If your experiment uses audio, add 'audio_playback' to " +
          "Experiment.browser_capabilities so that PsyNet screens out " +
          "browsers without it."
        );
      }
      decodeAudioData() { NullAudioContext._unavailable(); }
      createBufferSource() { NullAudioContext._unavailable(); }
      createGain() { NullAudioContext._unavailable(); }
      createMediaStreamSource() { NullAudioContext._unavailable(); }
      get destination() { NullAudioContext._unavailable(); }
    }

    psynet.media.initAudioContext = function () {
      if (
        psynet.media.audioContext &&
        psynet.media.audioContext.state !== "closed"
      ) {
        if (psynet.media.audioContext.state === "suspended") {
          psynet.media.audioContext.resume();
        }
        return;
      }

      let context = null;
      if ("webkitAudioContext" in window) context = new webkitAudioContext();
      if ("AudioContext" in window) context = new AudioContext();
      if (!context) {
        psynet.log.warn(
          "No AudioContext available; audio playback is disabled. " +
            "The browser_capabilities check should detect and route this participant out.",
        );
        psynet.media.audioContext = new NullAudioContext();
        return;
      }
      if (context.state == "suspended") {
        context.resume();
      }
      psynet.media.audioContext = context;
    };

    // Page code that plays or records audio without an audio media request
    // (through psynet.media.audioContext, Tone.js or an unmuted <video>) calls
    // this before trialConstruct, so psynet.media.init() makes sure audio can
    // start. Code with an AudioContext of its own, such as Tone.js, passes it
    // so that it starts too. Pages that preload audio need no call.
    // resetPageState clears both between pages.
    psynet.media.audioRequired = false;
    psynet.media.otherAudioContexts = [];
    psynet.media.requireAudio = function (context) {
      psynet.media.audioRequired = true;
      if (context) {
        psynet.media.otherAudioContexts.push(context);
      }
    };

    let audioContexts = function () {
      return [psynet.media.audioContext, ...psynet.media.otherAudioContexts];
    };

    let audioSuspended = function () {
      return audioContexts().some((context) => context.state === "suspended");
    };

    let resumeAudio = function () {
      return Promise.all(audioContexts().map((context) => context.resume()));
    };

    let pageNeedsAudio = function () {
      let audioRequests = (psynet.media.requests || {}).audio || {};
      return (
        psynet.media.audioRequired || Object.keys(audioRequests).length > 0
      );
    };

    // Browsers keep an AudioContext suspended until the participant interacts
    // with the document, unless their autoplay policy allows audio anyway.
    // Firefox and Chrome then allow resume() at any time; Safari only inside
    // the click handler itself, so a resume() that does not settle quickly is
    // treated as refused. Audio can also start late, for example while the
    // browser opens the audio output, so the dialog closes by itself once the
    // context runs.
    const AUDIO_RESUME_WAIT_MS = 500;

    let waitForResume = function (resumed) {
      return Promise.race([
        resumed.catch(() => {}),
        new Promise((resolve) => setTimeout(resolve, AUDIO_RESUME_WAIT_MS)),
      ]);
    };

    // Closes the dialog of a page that is being replaced, without letting
    // that page continue.
    psynet.media.cancelAudioPrompt = function () {};

    let askUserToEnableAudio = function () {
      let contexts = audioContexts();
      return new Promise((resolve) => {
        let modal = $("#resume-modal");
        let button = $("#resume-button");
        let cancelled = false;
        let hide = function () {
          contexts.forEach((context) =>
            context.removeEventListener("statechange", closeWhenRunning),
          );
          button.off("click");
          modal.css("display", "none");
        };
        let close = function () {
          if (cancelled) {
            return;
          }
          hide();
          $("#js-psych").trigger("focus");
          resolve();
        };
        psynet.media.cancelAudioPrompt = function () {
          cancelled = true;
          hide();
        };
        let closeWhenRunning = function () {
          if (!audioSuspended()) {
            close();
          }
        };
        contexts.forEach((context) =>
          context.addEventListener("statechange", closeWhenRunning),
        );
        modal.css("display", "block");
        button.one("click", async function () {
          // resume() must run synchronously inside the click for Safari.
          let resumed = resumeAudio();
          modal.css("display", "none");
          await waitForResume(resumed);
          close();
        });
        closeWhenRunning();
      });
    };

    let ensureAudioRunning = async function () {
      psynet.media.initAudioContext();
      if (!audioSuspended()) {
        return;
      }
      await waitForResume(resumeAudio());
      // Ask again if the browser still refuses after a click.
      while (audioSuspended()) {
        psynet.log.info(
          "The browser blocked audio until the participant clicks; " +
            "asking them to enable sound.",
        );
        await askUserToEnableAudio();
      }
    };

    psynet.media.init = async function () {
      // Every page gets an AudioContext, since page code may decode sounds
      // without a media request; only pages that need audio ask the
      // participant to enable it. Media downloads while they read the prompt.
      psynet.media.initAudioContext();
      let audioReady = pageNeedsAudio() ? ensureAudioRunning() : null;
      let requests = psynet.media.requests;
      let mediaTypes = Object.keys(requests);
      // Nothing here touches the progress bar: it may not exist (show_footer =
      // false omits it), and its appearance belongs to participant.css, which
      // keeps it a solid accent rather than animating a gradient.
      await Promise.all([
        audioReady,
        ...mediaTypes.map((x) => processRequests(x, requests[x])),
      ]);
    };

    let initMediaType = function (mediaType) {
      let x = {};
      psynet.media.data[mediaType] = x;
      psynet[mediaType] = x;
    };

    let initStimulus = function (id, mediaType) {
      psynet.media.data[mediaType][id] = {
        loaded: false,
      };
    };

    let processRequests = function (mediaType, requests) {
      initMediaType(mediaType);
      checkRequests(requests);

      return Promise.all(
        Object.keys(requests).map(function (id) {
          let value = requests[id];
          if (isBatch(value)) {
            return preloadBatch(id, value, mediaType);
          } else {
            let url = value;
            return preloadStimulus(id, url, mediaType);
          }
        }),
      );
    };

    let isBatch = function (x) {
      return psynet.utils.isDict(x);
    };

    async function unzipBatch(url) {
      console.log("Zip file: " + url);
      let prefetched = await prefetchedData(url, "arraybuffer");
      let batchdata = (
        prefetched
          ? Promise.resolve(prefetched)
          : fetch(url).then((response) => response.arrayBuffer())
      )
        .then((data) => JSZip.loadAsync(data))
        .then((zip) => {
          return zip.file("stim.batch").async("uint8array");
        })
        .then((data) => {
          return data;
        });
      return batchdata;
    }

    let preloadBatch = async function (batchId, batch, mediaType) {
      let url = batch.url;

      let args = {
        batchId: batchId,
        stimulusIds: batch.ids,
        mediaType: mediaType,
        fileId: batchId,
        loadGeneration: psynet.media.loadGeneration,
      };
      args.stimulusIds.forEach(function (id) {
        initStimulus(id, mediaType);
      });

      let unzip = batch.unzip;
      if (unzip) {
        let data = await unzipBatch(batch.url);
        return processMediaBatch[mediaType](data.buffer, args);
      } else {
        return createRequest(
          url,
          mediaType,
          processMediaBatch[mediaType],
          args,
        );
      }
    };

    let preloadStimulus = function (stimulusId, url, mediaType) {
      let args = {
        stimulusId: stimulusId,
        mediaType: mediaType,
        fileId: stimulusId,
        loadGeneration: psynet.media.loadGeneration,
      };
      initStimulus(stimulusId, mediaType);
      return createRequest(
        url,
        mediaType,
        createMediaFromBuffer[mediaType],
        args,
      );
    };

    function reportRequestError(url, status) {
      let msg;
      if (status === 404) {
        msg =
          "Failed to load media asset at " + url + " (404, file not found).";
      } else {
        msg =
          "Failed to load media asset at " +
          url +
          " (error code = " +
          status +
          ").";
      }
      throw Error(msg);
    }

    // Pages of trial makers that prepare trials in advance list the next
    // trials' files in ``upcoming_media``. Once the current page's media has
    // loaded, they download here, so that the next pages load at once. Images
    // load through <img> elements, which later <img> elements and requests
    // for the same URL reuse; other files are kept as blobs until no upcoming
    // page lists them. A full page load starts again with nothing.
    psynet.media.prefetched = new Map();
    psynet.media.prefetchedImages = new Map();

    psynet.media.prefetch = function (urls) {
      // Pages between trials, such as a break, keep the files for later trials.
      if (!urls) return;
      let files = new Set(
        ["audio", "video", "html"].flatMap((type) => urls[type] || []),
      );
      let images = new Set(urls.image || []);
      let keepOnly = function (cache, wanted) {
        Array.from(cache.keys())
          .filter((url) => !wanted.has(url))
          .forEach((url) => cache.delete(url));
      };
      keepOnly(psynet.media.prefetched, files);
      keepOnly(psynet.media.prefetchedImages, images);
      let warn = function (url, error) {
        psynet.log.warn("Couldn't download " + url + " early: " + error);
      };
      files.forEach(function (url) {
        if (psynet.media.prefetched.has(url)) {
          return;
        }
        let blob = fetch(url)
          .then(function (response) {
            if (!response.ok) {
              throw Error("status " + response.status);
            }
            return response.blob();
          })
          .catch(function (error) {
            warn(url, error);
            return null;
          });
        psynet.media.prefetched.set(url, blob);
      });
      images.forEach(function (url) {
        if (psynet.media.prefetchedImages.has(url)) {
          return;
        }
        let image = new Image();
        image.src = url;
        image.decode().catch((error) => warn(url, error));
        psynet.media.prefetchedImages.set(url, image);
      });
    };

    // A downloaded copy of ``url``, or null to download it now.
    let prefetchedData = async function (url, responseType) {
      let blob = await psynet.media.prefetched.get(url);
      if (!blob) {
        return null;
      }
      return responseType === "blob" ? blob : blob.arrayBuffer();
    };

    async function createRequest(url, mediaType, callbackFunction, args) {
      let loadGeneration = args.loadGeneration;
      let responseType;
      if (mediaType == "audio" || mediaType == "html") {
        responseType = "arraybuffer";
      } else if (mediaType == "image" || mediaType == "video") {
        responseType = "blob";
      } else {
        throw Error("Unsupported media type: " + mediaType);
      }

      // Make sure all batches are processed as arraybuffers
      if (args["batchId"]) {
        responseType = "arraybuffer";
      }

      let prefetched = await prefetchedData(url, responseType);
      if (prefetched) {
        if (!psynet.media.isCurrentLoadGeneration(loadGeneration)) {
          return false;
        }
        psynet.media.downloadProgress.set(mediaType, args["fileId"], 100);
        await callbackFunction(prefetched, args);
        return true;
      }

      let request = new XMLHttpRequest();
      request.open("GET", url, true);
      request.responseType = responseType;

      request.onprogress = function (e) {
        if (!psynet.media.isCurrentLoadGeneration(loadGeneration)) {
          return;
        }
        psynet.media.downloadProgress.set(
          args["mediaType"],
          args["fileId"],
          (e.loaded * 100) / e.total,
        );
      };

      return new Promise((resolve, reject) => {
        let finishRequest = function () {
          psynet.media.activeRequests.delete(request);
        };

        request.onload = async function () {
          finishRequest();
          if (!psynet.media.isCurrentLoadGeneration(loadGeneration)) {
            resolve(false);
            return;
          }
          try {
            if (request.status === 200) {
              await callbackFunction(request.response, args);
              resolve(true);
            } else {
              reportRequestError(url, request.status);
            }
          } catch (error) {
            reject(error);
          }
        };

        request.onerror = function () {
          finishRequest();
          reject(
            Error(
              "Failed to load media asset at " +
                url +
                " (network error).",
            ),
          );
        };

        request.onabort = function () {
          finishRequest();
          resolve(false);
        };

        psynet.media.activeRequests.add(request);
        request.send();
      });
    }

    let checkRequests = function (requests) {
      // - Checks for missing URLs in batches.
      // - Checks for duplicated IDs
      let ids = [];

      let log = function (id) {
        var value = requests[id];
        if (psynet.utils.isDict(value)) {
          logBatch(value);
        } else {
          logStimulus(id);
        }
      };

      let logStimulus = function (id) {
        if (psynet.utils.keyExistsInArray(id, ids)) {
          throw Error(
            "The ID you specified `" +
              id +
              "` already exists! IDs must be unique!",
          );
        }
        ids.push(id);
      };

      let logBatch = function (batch) {
        if (!("url" in batch)) {
          throw Error('Each batch object must contain a "url" attribute.');
        }
        if (!("ids" in batch)) {
          throw Error(
            'Each batch object must contain an "ids" attribute specifying its constituent stimuli.',
          );
        }
        let stimulusIds = batch["ids"];
        stimulusIds.forEach(logStimulus);
      };

      Object.keys(requests).forEach(log);
    };

    let createAudioStimulus = function (
      data,
      stimulusId,
      loadGeneration,
      isCurrent = () => true,
    ) {
      psynet.log.debug("Decoding sound " + stimulusId + "...");

      return new Promise((resolve, reject) => {
        let failed = function (error) {
          reject(Error("Couldn't decode sound " + stimulusId + ": " + error));
        };
        psynet.media.audioContext.decodeAudioData(data, function (buffer) {
          if (!psynet.media.isCurrentLoadGeneration(loadGeneration) || !isCurrent()) {
            resolve(false);
            return;
          }
          psynet.log.debug("Sound " + stimulusId + " decoded.");

          let out = psynet.media.data.audio[stimulusId];
          if (!out) {
            resolve(false);
            return;
          }
          out.buffer = buffer;

          out.play = function (providedOptions) {
            let options = {
              fadeIn: 0.0,
              fadeOut: 0.0,
              startDelay: 0.01,
              gain: 1,
              loop: false,
              start: null,
              end: null,
            };

            Object.assign(options, providedOptions);

            const start = options.start === null ? 0.0 : options.start;
            const duration =
              options.end === null ? undefined : options.end - options.start;

            let sound = {
              source: psynet.media.audioContext.createBufferSource(),
              gainNode: psynet.media.audioContext.createGain(),
              startTime:
                psynet.media.audioContext.currentTime + options.startDelay,
              options: options,
              manuallyStopped: false,
              duration: duration === undefined ? buffer.duration : duration,
              stimulusId: stimulusId,
              onEnd: null,
            };

            // A page change stops the trial. A JSPage kept for the next
            // trial keeps it, but shows that trial through a new update(),
            // and a page of the same session updates the page in place;
            // both renew psynet.soundScope.
            const soundTrial = psynet.trial;
            const soundScope = psynet.soundScope;
            let stopTimer = null;
            let completionTimer = null;
            let stopCompletionTimer = null;
            let stopPromise = null;
            let resolveStopPromise = null;
            let completed = false;
            let resolveFinished;
            // Resolves once the sound has ended or been stopped.
            sound.finished = new Promise((resolve) => {
              resolveFinished = resolve;
            });

            let clearSoundTimers = function () {
              if (stopTimer !== null) {
                clearTimeout(stopTimer);
                stopTimer = null;
              }
              if (completionTimer !== null) {
                clearTimeout(completionTimer);
                completionTimer = null;
              }
              if (stopCompletionTimer !== null) {
                clearTimeout(stopCompletionTimer);
                stopCompletionTimer = null;
              }
            };

            let settleStopPromise = function () {
              if (resolveStopPromise !== null) {
                resolveStopPromise();
                resolveStopPromise = null;
              }
              stopPromise = null;
            };

            let isSoundTrialActive = function () {
              return (
                psynet.trial === soundTrial &&
                psynet.soundScope === soundScope &&
                !soundTrial.stopping &&
                !soundTrial.stopped
              );
            };

            let stopSource = function () {
              try {
                sound.source.stop();
              } catch (error) {
                if (!error || error.name !== "InvalidStateError") {
                  psynet.log.warn(
                    "Failed to stop audio " +
                      sound.stimulusId +
                      ": " +
                      (error && error.message ? error.message : String(error)),
                  );
                }
              }
              completeSound();
            };

            let completeSound = function () {
              if (completed) {
                return;
              }
              completed = true;
              clearSoundTimers();
              settleStopPromise();
              resolveFinished();
              psynet.log.debug("Finished sound with ID = " + sound.stimulusId);
              psynet.media.sounds = psynet.media.sounds.filter(
                (s) => s !== sound,
              );
              if (!isSoundTrialActive()) {
                return;
              }
              soundTrial.registerEvent("audioFinished: " + sound.stimulusId);
              if (sound.options.loop && !sound.manuallyStopped) {
                psynet.log.debug("Looping sound with ID = " + out.stimulusId);
                out.play(sound.options);
              }
            };

            sound.source.buffer = buffer;

            sound.source.connect(sound.gainNode);
            sound.gainNode.connect(psynet.media.audioContext.destination);

            sound.gainNode.gain.setValueAtTime(0.001, sound.startTime);

            sound.source.start(sound.startTime, start, duration);

            if (options.gain > 1e-10) {
              sound.gainNode.gain.exponentialRampToValueAtTime(
                options.gain,
                psynet.media.audioContext.currentTime +
                  options.startDelay +
                  options.fadeIn,
              );
            }

            if (sound.options.fadeOut > 0.0) {
              stopTimer = psynet.trial.setTimer(
                () => sound.stop({ fadeOut: options.fadeOut, manual: false }),
                1000 * (options.startDelay + sound.duration - options.fadeOut),
              );
            }

            completionTimer = psynet.trial.setTimer(() => {
              psynet.log.warn(
                "Audio ended event did not fire for " +
                  sound.stimulusId +
                  "; using timed fallback completion.",
              );
              completeSound();
            }, 1000 * (options.startDelay + sound.duration + 0.1));

            sound.stop = function (providedOptions) {
              let options = {
                fadeOut: sound.options.fadeOut,
                manual: true,
              };

              Object.assign(options, providedOptions);

              if (completed) {
                return Promise.resolve();
              }
              if (stopPromise !== null) {
                sound.manuallyStopped = sound.manuallyStopped || options.manual;
                return stopPromise;
              }

              clearSoundTimers();

              psynet.log.debug("Stopping audio " + sound.stimulusId + ".");

              sound.manuallyStopped = options.manual;

              if (stopPromise === null) {
                stopPromise = new Promise((resolve) => {
                  resolveStopPromise = resolve;
                });
              }

              let gainNow = sound.gainNode.gain.value;
              let timeNow = psynet.media.audioContext.currentTime;

              if (sound.gainNode.gain.value > 0.001) {
                sound.gainNode.gain.setValueAtTime(gainNow, timeNow);
                sound.gainNode.gain.exponentialRampToValueAtTime(
                  0.001,
                  timeNow + options.fadeOut,
                );
              }

              const finishStop = () => {
                stopCompletionTimer = null;
                stopSource();
              };

              if (options.fadeOut <= 0) {
                queueMicrotask(finishStop);
              } else {
                stopCompletionTimer = soundTrial.setTimer(
                  finishStop,
                  options.fadeOut * 1000,
                );
              }
              return stopPromise;
            };

            sound.source.addEventListener("ended", function () {
              completeSound();
            });

            psynet.media.sounds.push(sound);
            return sound;
          };

          out.stop = function (options) {
            return Promise.all(
              psynet.media.sounds
                .filter((s) => s.stimulusId == stimulusId)
                .map((s) => s.stop(options)),
            );
          };

          out.loaded = true;

          resolve(true);
        }, failed);
      });
    };

    psynet.media.blobToArrayBuffer = async function (blob) {
      let buffer = await new Response(blob).arrayBuffer();
      return buffer;
    };

    // Loads a sound that isn't in the page's media, for example from a page
    // module's update(), and resolves with psynet.audio[id]. Each URL is
    // downloaded once, sharing the copies of upcoming pages' files. Rejects
    // if the file can't be downloaded or decoded, so callers can retry.
    psynet.media.loadAudio = function (url, id = url) {
      let generation = psynet.media.loadGeneration;
      let pending = audioLoads.get(id);
      if (pending && pending.url === url && pending.generation === generation) {
        return pending.load;
      }
      let entry = { generation, url };
      // A later load with the same id replaces this one.
      let isCurrent = () => audioLoads.get(id) === entry;
      let superseded = () =>
        new Error("Loading " + url + " as " + id + " was replaced by a later load.");
      let load = (async function () {
        let data = await prefetchedData(url, "arraybuffer");
        if (!data) {
          let response = await fetch(url);
          if (!response.ok) {
            reportRequestError(url, response.status);
          }
          data = await response.arrayBuffer();
        }
        if (!psynet.media.isCurrentLoadGeneration(generation)) {
          throw new Error("The page changed while " + url + " was loading.");
        }
        if (!isCurrent()) throw superseded();
        if (!psynet.media.data.audio) {
          initMediaType("audio");
        }
        initStimulus(id, "audio");
        psynet.media.initAudioContext();
        if (!(await createAudioStimulus(data, id, generation, isCurrent))) {
          if (!isCurrent()) throw superseded();
          throw new Error("The page changed while " + url + " was loading.");
        }
        return psynet.audio[id];
      })();
      entry.load = load;
      audioLoads.set(id, entry);
      load.catch(() => {
        if (audioLoads.get(id) === entry) audioLoads.delete(id);
      });
      return load;
    };

    // Used to add extra stimuli that aren't loaded as part of the initial media load
    // (needs refactoring in a general cross-media way)
    psynet.media.addExtraAudioStimulus = async function (buffer, stimulusId) {
      initStimulus(stimulusId, "audio");
      await createAudioStimulus(
        buffer,
        stimulusId,
        psynet.media.loadGeneration,
      );
    };

    let createMediaFromBuffer = {};
    createMediaFromBuffer.audio = function (data, args) {
      if (!psynet.media.isCurrentLoadGeneration(args.loadGeneration)) {
        return false;
      }
      psynet.media.downloadProgress.set(args.mediaType, args.fileId, 100);
      return createAudioStimulus(data, args.stimulusId, args.loadGeneration);
    };

    let getImageMetadataFromURL = function (url) {
      return new Promise((resolve, reject) => {
        let img = new Image();
        img.onload = () =>
          resolve({
            width: img.width,
            height: img.height,
          });
        img.onerror = () => reject();
        img.src = url;
      });
    };

    function getMimeTypeFromArrayBuffer(arrayBuffer) {
      const uint8arr = new Uint8Array(arrayBuffer);
      var dec = new TextDecoder();
      var text = dec.decode(uint8arr).toLowerCase().replace(" ", "");

      if (text.includes("<svg")) {
        return "image/svg+xml";
      } else {
        return null;
      }
    }

    createMediaFromBuffer.html = async function (data, args) {
      let stimulusId = args["stimulusId"];
      let mediaType = args["mediaType"];
      let fileId = args["fileId"];

      if (!psynet.media.isCurrentLoadGeneration(args.loadGeneration)) {
        return false;
      }
      let player = document.getElementById(stimulusId);
      if (player != null) {
        psynet.log.debug(
          "Associating " +
            mediaType +
            " '" +
            stimulusId +
            "' with the player of the same name.'",
        );
        const uint8arr = new Uint8Array(data);
        var dec = new TextDecoder();
        player.innerHTML = dec.decode(uint8arr);
      }
      let out = psynet.media.data[mediaType][stimulusId];
      if (!out) {
        return false;
      }
      out.player = player;
      out.innerHTML = player.innerHTML;
      // let metadata = await getSvgMetadataFromData(player.innerHTML);
      // {#out.url = url;#}
      // {#out.width = metadata.width;#}
      // {#out.height = metadata.height;#}
      // {#out.aspectRatio = out.width / out.height;#}
      out.loaded = true;

      psynet.media.downloadProgress.set(mediaType, fileId, 100);
      return true;
    };

    createMediaFromBuffer.image = async function (data, args) {
      let stimulusId = args["stimulusId"];
      let mediaType = args["mediaType"];
      let fileId = args["fileId"];

      if (!psynet.media.isCurrentLoadGeneration(args.loadGeneration)) {
        return false;
      }
      let player = document.getElementById(stimulusId);

      if (player) {
        psynet.log.debug(
          "Associating " +
            mediaType +
            " '" +
            stimulusId +
            "' with the player of the same name.'",
        );
      } else {
        player = document.createElement("div");
      }

      if (!data.type) {
        let mimeType = getMimeTypeFromArrayBuffer(data);
        data = new Blob([data], { type: mimeType });
      }

      player.src = psynet.media.registerObjectUrl(URL.createObjectURL(data));

      let out = psynet.media.data[mediaType][stimulusId];
      if (!out) {
        return false;
      }
      out.player = player;
      out.objectUrl = player.src;

      let url = player.src;
      let metadata = await getImageMetadataFromURL(url);
      if (!psynet.media.isCurrentLoadGeneration(args.loadGeneration)) {
        return false;
      }
      out.url = url;
      out.width = metadata.width;
      out.height = metadata.height;
      out.aspectRatio = out.width / out.height;
      out.loaded = true;

      psynet.media.downloadProgress.set(mediaType, fileId, 100);
      return true;
    };

    createMediaFromBuffer.video = async function (data, args) {
      let stimulusId = args["stimulusId"];
      let mediaType = args["mediaType"];
      let fileId = args["fileId"];

      if (!psynet.media.isCurrentLoadGeneration(args.loadGeneration)) {
        return false;
      }
      let player = document.getElementById(stimulusId);
      if (player != null) {
        psynet.log.debug(
          "Associating " +
            mediaType +
            " '" +
            stimulusId +
            "' with the player of the same name.'",
        );
        let blob = data instanceof Blob ? data : new Blob([data]);
        player.preload = "auto";
        let cleanup;
        let ready = new Promise((resolve, reject) => {
          cleanup = () => {
            player.removeEventListener("loadeddata", onReady);
            player.removeEventListener("canplay", onReady);
            player.removeEventListener("canplaythrough", onReady);
            player.removeEventListener("error", onError);
          };
          let onReady = () => {
            cleanup();
            resolve();
          };
          let onError = () => {
            cleanup();
            // A page swap revokes the object URL of a video still loading.
            if (!psynet.media.isCurrentLoadGeneration(args.loadGeneration)) {
              resolve();
              return;
            }
            reject(
              new Error(
                "Failed to load video '" +
                  stimulusId +
                  "' (MediaError " +
                  player.error?.code +
                  (player.error?.message ? ": " + player.error.message : "") +
                  ").",
              ),
            );
          };
          player.addEventListener("loadeddata", onReady, { once: true });
          player.addEventListener("canplay", onReady, { once: true });
          player.addEventListener("canplaythrough", onReady, { once: true });
          player.addEventListener("error", onError, { once: true });
        });
        player.src = psynet.media.registerObjectUrl(URL.createObjectURL(blob));
        player.classList.remove("loader");
        player.load();
        if (player.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA) {
          cleanup();
        } else {
          await ready;
        }
      }

      if (!psynet.media.isCurrentLoadGeneration(args.loadGeneration)) {
        return false;
      }
      let out = psynet.media.data[mediaType][stimulusId];
      if (!out) {
        return false;
      }
      out.player = player;
      if (player != null && player.src) {
        out.objectUrl = player.src;
      }
      out.loaded = true;

      psynet.media.downloadProgress.set(mediaType, fileId, 100);
      return true;
    };

    let processMediaBatch = {};

    processMediaBatch.extract_stimuli = function (data, args) {
      let stimulusIds = args["stimulusIds"];
      let mediaType = args["mediaType"];
      let fileId = args["fileId"];
      let loadGeneration = args["loadGeneration"];

      if (!psynet.media.isCurrentLoadGeneration(loadGeneration)) {
        return false;
      }

      function extractBuffer(src, start, length) {
        // This function is used to find the start and end of each file
        let dstU8 = new Uint8Array(length);
        let srcU8 = new Uint8Array(src, start, length);
        dstU8.set(srcU8);
        return dstU8;
      }

      let numFiles = 0;
      psynet.log.debug(
        "Unpacking the " + mediaType + ' batch "' + fileId + '".',
      );
      let bb = new DataView(data);
      let offset = 0;
      let promises = [];

      while (offset < bb.byteLength) {
        let stimulusId = stimulusIds[numFiles];
        let length = bb.getUint32(offset, true);
        offset += 4;
        let media = extractBuffer(data, offset, length);
        offset += length;
        numFiles++;

        if (numFiles > stimulusIds.length) {
          throw Error(
            "Too many stimuli found in batch file (" +
              "expected " +
              stimulusIds.length +
              ", got at least" +
              numFiles +
              ").",
          );
        }

        args = {
          stimulusId: stimulusId,
          mediaType: mediaType,
          fileId: fileId,
          loadGeneration: loadGeneration,
        };

        // In contrast to audio, video, and image are not loaded into the DOM, so we need to create a player
        if (mediaType === "html") {
          $("#media-container").prepend(
            '<div style="display: none" class="html" id="' +
              stimulusId +
              '"></div>',
          );
        }

        if (mediaType === "image") {
          $("#media-container").prepend(
            '<img style="display: none" class="image" id="' +
              stimulusId +
              '"></img>',
          );
        } else if (mediaType === "video") {
          $("#media-container").prepend(
            '<video style="display: none" class="video" id="' +
              stimulusId +
              '"></video>',
          );
        }

        promises.push(createMediaFromBuffer[mediaType](media.buffer, args));
      }
      if (numFiles < stimulusIds.length) {
        throw Error(
          "Too few stimuli found in batch file (" +
            "expected " +
            stimulusIds.length +
            ", got " +
            numFiles +
            ").",
        );
      }
      return Promise.all(promises);
    };

    const SUPPORTED_MODALITIES = ["audio", "image", "html", "video"];
    SUPPORTED_MODALITIES.forEach(function (modality) {
      processMediaBatch[modality] = function (data, args) {
        //, ids,) {
        return processMediaBatch.extract_stimuli(data, args);
      };
    });

    let initModal = function (modalId, buttonId, closeClass = "close") {
      let modal = document.getElementById(modalId);
      let commentBtn = document.getElementById(buttonId);
      let span = document.getElementsByClassName(closeClass)[0];

      if (modal !== null && commentBtn !== null) {
        commentBtn.onclick = function () {
          modal.style.display = "block";
        };

        span.onclick = function () {
          modal.style.display = "none";
        };

        window.onclick = function (event) {
          if (event.target === modal) {
            modal.style.display = "none";
          }
        };
      }

      $("#send-comment")
        .off("click.psynetComment")
        .on("click.psynetComment", function () {
        var text = $("#comment-text");
        var textValue = text.val();

        if (textValue !== "") {
          psynet.comments.push(textValue);
          text.val("");
          psynet.alert(psynetTemplateData.strings.commentStored);
        }
        });
    };

    psynet.estimateDownloadSpeed = function () {
      // Returns estimated download speed in megabits/second
      // (at the time of writing, this is capped at 10).
      let connection =
        navigator.connection ||
        navigator.mozConnection ||
        navigator.webkitConnection;
      if (connection) {
        return connection.downlink;
      } else {
        return null;
      }
    };

    psynet.pageLoaded = false;

    let waitForDocumentReady = function () {
      return new Promise((resolve) => {
        psynet.runWhenDocumentReady(resolve);
      });
    };

    let waitForBrowserCheck = async function () {
      return await browser.validate();
    };

    psynet.initPage = async function () {
      console.log("Initialising page...");

      psynet.registerErrorHandler();
      initModal("comment-modal", "comment-button");

      psynet.response.disable();
      psynet.submit.disable();
      $(".wait-for-media-load").attr("disabled", "disabled");

      await waitForDocumentReady();
      psynet.rememberLoadedDocumentScripts();

      psynet.pageLoadTime = new Date();
      psynet.pageLoaded = true;
      psynet.assignmentId = psynetTemplateData.assignmentId;
      psynet.participantId = psynetTemplateData.participantId;
      psynet.uniqueId = psynetTemplateData.uniqueId;

      let correctBrowser = await waitForBrowserCheck();

      updateProgressAndReward();

      if (correctBrowser) {
        // Yield once, so that tasks the page's scripts queued run before the
        // trial starts.
        await new Promise((resolve) => setTimeout(resolve, 0));
        await psynet.prepareBackgroundRecording();
        await psynet.trial.init();
      }
    };

    psynet.registerErrorHandler = function () {
      if (psynet._errorHandlerRegistered) {
        return;
      }
      psynet._errorHandlerRegistered = true;
      window.onerror = function (msg, url, line, col, error) {
        if (error) {
          psynet.log.error(error.stack);
        }
      };
      window.addEventListener("unhandledrejection", function (event) {
        let reason = event.reason;
        psynet.log.error((reason && reason.stack) || String(reason));
      });
    };

    psynet.submitResponse = async function (onRejection) {
      let response;

      try {
        response = await psynet.compileResponse();
      } catch (error) {
        onRejection?.();
        if (psynet.submissionControlState !== null) {
          psynet.restoreSubmissionControlState();
        }
        if (psynetTemplateData.flags.lucidRecruitment) {
          psynet.addBeforeUnloadEventListener();
        }
        throw error;
      }
      if (response === psynet.SUBMISSION_HANDLED) {
        return;
      }

      await psynet.nextPage(
        response.rawAnswer,
        response.metadata,
        response.blobs,
        onRejection,
      );
    };

    psynet.compileResponse = async function () {
      let response = {};
      let retrieveResponseHandler = psynet.getRetrieveResponseHandler();
      let stageResponseHandler = psynet.getStageResponseHandler();

      if (typeof retrieveResponseHandler == "undefined") {
        if (stageResponseHandler) {
          let stagedResponse = await stageResponseHandler();
          if (stagedResponse === psynet.SUBMISSION_HANDLED) {
            return stagedResponse;
          }
        }
        response = psynet.response.staged;
      } else {
        response = retrieveResponseHandler();
      }

      return response;
    };

    // ---- Response submission / handling ------------------------------------
    // Every POST to /response goes through this queue, one at a time and in
    // the order they were made. Each reply is handled, including the page it
    // loads, before the next is sent, so answers given in advance are sent
    // before whatever the participant does next.
    let queueSubmission = serialQueue();

    // Record the first click before a control can swap out its page. The
    // window listener survives in-place swaps, and the browser's click count
    // identifies the rest of the sequence without a separate timer.
    let clickSequencePageUuid;
    window.addEventListener(
      "click",
      function (event) {
        if (event.detail === 1) {
          clickSequencePageUuid = window.pageUuid;
        }
      },
      { capture: true },
    );
    psynet.isCarryoverDoubleClick = function (event) {
      return (
        event?.detail > 1 &&
        clickSequencePageUuid !== undefined &&
        clickSequencePageUuid !== window.pageUuid
      );
    };

    psynet.nextPage = async function (
      rawAnswer,
      metadata,
      blobs,
      onRejection,
      options = {},
    ) {
      if (!options.background && psynet.pageState.submitting) {
        psynet.log.info("Blocked nextPage because a submission is pending.");
        return false;
      }
      // A queued answer refused here was never sent, so its trial is shown
      // again to be answered later, unless the page has failed. Answers to
      // swapped-in pages name their own page, so the page now on screen
      // needn't be ready.
      if (!psynet.pageReady && options.pageUuid === undefined) {
        psynet.log.info("Blocked nextPage because pageReady is false.");
        if (psynet.pageFailureShown) {
          return false;
        }
        let alerted = psynet.alert(psynetTemplateData.strings.pageLoadNotReady);
        if (options.background) {
          psynet.answers.showAgain = true;
          await alerted;
        }
        return false;
      }
      if (psynet.timelineHold) {
        psynet.log.warn(
          "Blocked a page submission while the timeline is held.",
        );
        return false;
      }
      if (options.background) {
        return await postSubmission(rawAnswer, metadata, blobs, onRejection, options);
      }
      let staged = psynet.response.staged;
      let uploads = Object.keys(blobs ?? staged.blobs ?? {}).length;
      if (
        psynet.nextRenderedPage() &&
        !uploads &&
        !psynet.pageState.asynchronousUploadSources?.length
      ) {
        return await psynet.answerWithRenderedPage(
          rawAnswer === undefined ? staged.rawAnswer : rawAnswer,
          metadata === undefined ? staged.metadata : metadata,
        );
      }
      // The time taken and events end when the participant answered, though
      // the answer may wait for earlier ones to be sent.
      metadata = {
        time_taken: (new Date() - psynet.pageLoadTime) / 1000,
        event_log: [...psynet.trial.eventLog],
        ...(metadata === undefined ? staged.metadata : metadata),
      };
      return await psynet.sendSubmission(
        rawAnswer,
        metadata,
        blobs,
        onRejection,
        options,
      );
    };

    // Queue a submission made on the page shown, unless one already is.
    // Answers go through nextPage, which may show the next trial first; a
    // barrier's release, a timeline hold's check and Back aren't answers and
    // come here directly. By its turn, the submission is dropped if the page
    // has changed or an answer given in advance was not sent.
    psynet.sendSubmission = function (
      rawAnswer,
      metadata,
      blobs,
      onRejection,
      options = {},
    ) {
      let page = psynet.pageState;
      if (page.submitting) {
        psynet.log.info("Blocked a submission because one is pending.");
        return Promise.resolve(false);
      }
      page.submitting = true;
      let generation = psynet.pageModuleGeneration;
      let answers = psynet.answers;
      let waiting = queueSubmission.pending() > 0 && !options.timelineHoldResume;
      if (waiting) psynet.setTimelineTransitionBusy(true);
      return queueSubmission(async () => {
        if (waiting) psynet.setTimelineTransitionBusy(false);
        let current =
          psynet.pageModuleGeneration === generation &&
          psynet.answers === answers &&
          !psynet.pageFailureShown &&
          (options.timelineHoldResume || !psynet.timelineHold);
        let passed =
          current &&
          (await postSubmission(rawAnswer, metadata, blobs, onRejection, options));
        if (!passed && psynet.pageState === page) page.submitting = false;
        return passed;
      });
    };

    // rawAnswer, metadata, and blobs default to psynet.response.staged if
    // they are not provided explicitly. Returns true if the answer passes
    // validation checks.
    let postSubmission = async function (
      rawAnswer,
      metadata,
      blobs,
      onRejection,
      options,
    ) {
      psynet.log.info("Submitting response via nextPage.");
      if (rawAnswer === undefined) {
        rawAnswer = psynet.response.staged.rawAnswer;
      }
      if (metadata === undefined) {
        metadata = psynet.response.staged.metadata;
      }
      if (metadata.comments === undefined) {
        metadata.comments = psynet.comments;
      }
      if (blobs === undefined) {
        blobs = psynet.response.staged.blobs;
      }
      let lucid =
        psynetTemplateData.flags.lucidRecruitment && !options.timelineHoldResume;
      if (lucid) {
        psynet.removeBeforeUnloadEventListener();
      }
      let passedValidation = await submitGenericResponse(
        rawAnswer,
        metadata,
        blobs,
        onSuccessResponse,
        onErrorResponse,
        onRejection,
        options,
      );
      if (!passedValidation && lucid) {
        psynet.addBeforeUnloadEventListener();
      }
      return passedValidation;
    };

    // Show the page before this one again. If the server sent it with this
    // page, it is shown at once and the server is told in the background, as
    // for an answer; otherwise the server is asked once the answers given in
    // advance are sent, so it goes back from the page shown.
    psynet.canGoBack = function () {
      return psynet.pageReady && !psynet.timelineHold && !psynet.pageState.submitting;
    };

    psynet.goBack = async function () {
      let page = psynet.previousPage;
      if (!psynet.canGoBack()) {
        return false;
      }
      if (!page || psynet.answers.queue.length) {
        return psynet.sendSubmission(null, {}, {}, undefined, { back: true });
      }
      psynet.pageState.submitting = true;
      psynet.answers.queue.push({
        back: true,
        value: null,
        metadata: {},
        pageUuid: psynet.submissionPageUuid,
        nextPageUuid: page.page_uuid,
        nextContents: JSON.stringify(page.contents),
        nextLayoutKey: page.layout_key,
      });
      // These belong to the page left; the reply brings the shown page's.
      psynet.upcomingPages = [];
      psynet.previousPage = null;
      await psynet.swapInPage(page);
      return true;
    };

    psynet.alert = function (text) {
      return new Promise((resolve) => {
        let alertModal = $("#alert-modal");
        let alertButton = $("#alert-button");
        let alertText = $("#alert-message");
        alertText.text(text);
        alertModal.css("display", "block");
        alertButton.one("click", function () {
          alertModal.css("display", "none");
          resolve();
        });
      });
    };

    psynet.requireTimelineFragmentPayload = function (response) {
      if (response && response.timeline_fragment) {
        return response.timeline_fragment;
      }
      throw new Error(
        "Missing timeline_fragment in approved /response while inplace timeline transitions are enabled.",
      );
    };

    psynet.isSameSessionPageUpdate = function (response) {
      let nextSessionId = response.page.attributes?.session_id;
      let currentSessionId = psynet.page.attributes?.session_id;
      return (
        nextSessionId !== undefined &&
        nextSessionId !== null &&
        currentSessionId !== undefined &&
        currentSessionId !== null &&
        nextSessionId === currentSessionId
      );
    };

    psynet.requiresFullPageReloadTransition = function (response) {
      return Boolean(
        psynet.page.attributes?.requires_full_page_reload ||
          response.page?.attributes?.requires_full_page_reload,
      );
    };

    psynet.loadNextTimelinePageWithReload = async function () {
      await psynet.drainRecordingUploads();
      psynet.resetAnswers();
      if (psynetTemplateData.flags.lucidRecruitment) {
        psynet.removeBeforeUnloadEventListener();
      }
      window.location = "/timeline?unique_id=" + psynet.uniqueId;
    };

    // Finish the assignment and go to the exit page without leaving the
    // completed timeline in history. Using location.replace (instead of
    // Dallinger's window.location assignment) means Back from exit cannot
    // revive a finished session; the server also redirects finished
    // /timeline visits as a backstop.
    psynet.finishAndGoToExit = async function () {
      await psynet.drainRecordingUploads();
      const participantId = dallinger.identity.participantId;
      const exitRoute = dallinger.recruiterExitRoute();
      return dallinger
        .post("/worker_complete", {
          participant_id: participantId,
          unique_id: dallinger.identity.uniqueId,
        })
        .done(function () {
          dallinger.allowExit();
          let openedFromDashboard = false;
          try {
            openedFromDashboard =
              window.opener &&
              window.opener.location.pathname.startsWith("/dashboard");
          } catch (error) {
            openedFromDashboard = false;
          }
          if (window.opener && !openedFromDashboard) {
            window.opener.location.replace(exitRoute);
            window.close();
          } else {
            window.location.replace(exitRoute);
          }
        })
        .fail(function () {
          psynetErrorPage.go({
            uniqueId: psynet.uniqueId,
            participantId: participantId,
          });
        });
    };

    // If the browser restores a timeline page from the back/forward cache
    // (for example after Back from exit), force a reload so the server can
    // redirect finished participants.
    window.addEventListener("pageshow", async function (event) {
      if (event.persisted) {
        await psynet.drainRecordingUploads();
        window.location.reload();
      }
    });

    psynet.handleApprovedResponse = async function (response) {
      psynet.log.debug("Response received successfully.");
      psynet.pageReceivedAt = Date.now();
      psynet.upcomingPages = response.timeline_fragment?.upcoming_pages ?? [];
      psynet.previousPage = response.timeline_fragment?.previous_page ?? null;

      if (psynet.adoptRenderedReply(response)) {
        return true;
      }
      let kept = psynet.keptPageFragment(response);
      if (kept) {
        psynet.keepPage(kept);
        return true;
      }
      psynet.warnIfContentsChanged(response);
      // Any other reply ends the prediction, dropping the later answers.
      psynet.resetAnswers();
      return psynet.changePage(() => showReply(response));
    };

    let showReply = async function (response) {
      if (response.page?.attributes?.requires_full_page_reload && !psynet.isSameSessionPageUpdate(response)) {
        psynet.stopTimelineHold();
        await psynet.loadNextTimelinePageWithReload();
        return true;
      }

      let hold = response.page?.attributes?.timeline_hold;
      let shownHold = psynet.page?.attributes?.timeline_hold;
      let holdPageShown = hold?.page_uuid === shownHold?.page_uuid;
      if (hold && !holdPageShown && !hold.replaces_page && shownHold?.replaces_page) {
        // An indicator over the previous hold's waiting screen would show
        // that screen's out-of-date text, so the server renders this hold.
        psynet.stopTimelineHold();
        await psynet.loadNextTimelinePageWithReload();
        return true;
      }
      if (hold && (!hold.replaces_page || holdPageShown)) {
        // Nothing records while the participant waits.
        await psynet.endPageRecording([]);
        psynet.updatePageForTimelineHold(response.page);
        psynet.pageState.submitting = false;
        psynet.beginTimelineHold(hold);
        if (psynetTemplateData.flags.lucidRecruitment) {
          psynet.addBeforeUnloadEventListener();
        }
        return true;
      }

      let resumingTimelineHold = psynet.timelineHold !== null;
      psynet.stopTimelineHold();

      if (psynet.isSameSessionPageUpdate(response)) {
        psynet.soundScope = {};
        psynet.page = response.page;
        psynet.submissionPageUuid = response.page.attributes.page_uuid;
        psynet.pageState.pageUuid = response.page.attributes.page_uuid;
        window.pageUuid = psynet.pageState.pageUuid;
        psynet.ensureArrivalUpdates(response.page.attributes?.arrival_updates);
        psynet.waiting.start(response.page.attributes?.waiting);
        psynet.pageLoadTime = new Date();
        psynet.pageState.backgroundRecording = response.page.attributes.background_recording;
        await psynet.prepareBackgroundRecording();
        psynet.pageState.recordingCaptureSources = psynet.pageState.backgroundRecording?.sources || [];
        await psynet.releaseUnusedRecordingStreams();
        await psynet.trial.registerEvent("pageUpdated");
        psynet.pageState.submitting = false;
        psynet.restoreSubmissionControlState();
        if (psynetTemplateData.flags.lucidRecruitment) {
          psynet.addBeforeUnloadEventListener();
        }
        return true;
      }

      psynet.clearSubmissionControlState();
      if (psynet.requiresFullPageReloadTransition(response)) {
        await psynet.loadNextTimelinePageWithReload();
        return true;
      }

      if (psynetTemplateData.flags.inplaceTimelineTransitions) {
        try {
          await psynet.loadNextTimelinePageFromResponse(
            psynet.requireTimelineFragmentPayload(response),
          );
        } catch (error) {
          if (!resumingTimelineHold) throw error;

          // The response write has already committed, so the preserved page
          // cannot safely resume. Reload the authoritative server page instead.
          psynet.log.error(error.stack || String(error));
          await psynet.loadNextTimelinePageWithReload();
        }
      } else {
        await psynet.loadNextTimelinePageWithReload();
      }

      return true;
    };

    psynet.handleRejectedResponse = async function (
      response,
      onRejection,
      options = {},
    ) {
      psynet.log.debug("Response rejected.");
      if (options.timelineHoldResume) {
        psynet.log.warn(
          "A timeline hold resume check was rejected: " + response.message,
        );
        // Genuine rejects (multi-tab mismatch, missing hold record) still
        // reload the authoritative timeline instead of polling the overlay
        // with a rejected page_uuid.
        psynet.stopTimelineHold();
        await psynet.loadNextTimelinePageWithReload();
      } else if (options.interrupted && !response.message) {
        // The server hasn't seen the release yet; keep waiting.
        psynet.restoreSubmissionControlState();
        psynet.waiting.start(psynet.page.attributes?.waiting);
      } else if (options.interrupted) {
        // This page is stale, e.g. another tab already moved on.
        await psynet.loadNextTimelinePageWithReload();
      } else if (options.back) {
        // The server's page can't go back, for example because another tab
        // already moved on.
        await psynet.loadNextTimelinePageWithReload();
      } else if (options.background && response.stale_page) {
        // The server has moved past this page, for example because the page
        // was reloaded while an earlier answer was still being sent.
        psynet.resetAnswers();
        await psynet.loadNextTimelinePageWithReload();
      } else if (response.time_limit_seconds_left !== undefined) {
        // The time limit's countdown resubmits when the server's deadline arrives.
        psynet.restoreSubmissionControlState();
      } else if (options.background) {
        // The page's controls stay enabled for background answers, so the
        // trial is shown again only once the participant has read the message.
        psynet.answers.handle = null;
        psynet.answers.showAgain = true;
        await psynet.alert(response.message);
      } else {
        psynet.alert(response.message);
        psynet.restoreSubmissionControlState();
      }
      if (onRejection) {
        onRejection(response);
      }
      return false;
    };

    psynet.isBusyResponse = function (request) {
      if (request.status !== 503) return false;
      try {
        let body = JSON.parse(request.response);
        return body.status === "busy" || body.submission === "busy";
      } catch (error) {
        return false;
      }
    };

    // The server answers 404 with this status when the participant is no
    // longer in its database, e.g. a tab left open across a restart.
    psynet.isUnknownParticipantResponse = function (request) {
      if (!request || request.status !== 404) return false;
      try {
        // An XMLHttpRequest has `response`; a jQuery jqXHR `responseText`.
        let body =
          request.responseJSON ||
          JSON.parse(request.responseText || request.response || "");
        return body.status === "unknown_participant";
      } catch (error) {
        return false;
      }
    };

    psynet.timelineHoldBusyRetryMs = 250;

    // The server answers busy before writing anything, so a submission can be
    // resent. Back off with growing gaps, because under load a partner's
    // barrier check can hold the participant row for several seconds; up to
    // 25% random shortening keeps clients from retrying in step. A busy reply
    // may itself take up to the lock timeout, so no retry starts more than
    // about 10 s after the first send (elapsedMs). Returns null once the
    // retries are used up. A timeline hold resume retries once, because the
    // hold has its own retry. Keep in step with _BUSY_RETRY_DELAYS_S and
    // _BUSY_RETRY_WINDOW_S in psynet/participant.py.
    psynet.busyRetryDelayMs = function (attempt, options = {}, elapsedMs = 0) {
      const delays = [250, 500, 1000, 2000, 2000, 2000, 2000];
      const limit = options.timelineHoldResume ? 1 : delays.length;
      if (attempt >= limit) return null;
      const delay = Math.round(delays[attempt] * (0.75 + 0.25 * Math.random()));
      return elapsedMs + delay > 10000 ? null : delay;
    };

    // How long a submission keeps retrying while a docker-ssh app wakes;
    // longer than the controller's slowest wake.
    psynet.hibernationRetryLimitMs = 5 * 60 * 1000;

    psynet.hibernationRetryDelayMs = function (request) {
      // A sleeping or waking docker-ssh app answers 503 with this status
      // from its front door; the request never reached the experiment, so
      // resending it cannot record an answer twice.
      if (request.status !== 503) return null;
      let body;
      try {
        body = JSON.parse(request.response);
      } catch (error) {
        return null;
      }
      if (body?.status !== "hibernating" && body?.status !== "waking") {
        return null;
      }
      let seconds = Number(request.getResponseHeader("Retry-After"));
      if (!Number.isFinite(seconds) || seconds <= 0) {
        seconds = 5;
      }
      return Math.min(seconds, 10) * 1000;
    };

    psynet.showWakingNotice = function (visible) {
      psynet.showStatusNotice(
        "psynet-waking-notice",
        visible
          ? psynetTemplateData.strings?.wakingUp ||
              "Getting ready, please wait..."
          : null,
      );
    };

    // Shows ``text`` in a notice at the top of the page, or removes the
    // notice if ``text`` is null. Notices with different ids stack, in the
    // order they were first shown.
    psynet.showStatusNotice = function (id, text) {
      let notice = document.getElementById(id);
      if (text === null) {
        notice?.remove();
        return;
      }
      if (notice) {
        notice.psynetText = text;
        if (notice.textContent !== text) notice.textContent = text;
        return;
      }
      let stack = document.getElementById("psynet-status-notices");
      if (!stack) {
        stack = document.createElement("div");
        stack.id = "psynet-status-notices";
        stack.style.cssText =
          "position: fixed; top: 1rem; left: 50%; transform: translateX(-50%); z-index: 1080; " +
          "display: flex; flex-direction: column; align-items: center; gap: 0.5rem;";
        document.body.appendChild(stack);
      }
      notice = document.createElement("div");
      notice.id = id;
      notice.className = "alert alert-info";
      notice.setAttribute("role", "status");
      notice.style.cssText = "margin: 0;";
      notice.psynetText = text;
      stack.appendChild(notice);
      // Screen readers announce a status region's text only if it changes
      // after the region is in the page. A later call may change the text
      // before then.
      setTimeout(() => {
        notice.textContent = notice.psynetText;
      }, 0);
    };

    // If the server refused the response and asked for it to be resent
    // later, returns {delayMs, message}. Otherwise returns null.
    psynet.retryLaterRejection = function (request) {
      if (request.status !== 200) return null;
      let body;
      try {
        body = JSON.parse(request.response);
      } catch (error) {
        return null;
      }
      let seconds = body?.retry_after;
      if (
        body?.submission !== "rejected" ||
        !Number.isFinite(seconds) ||
        seconds <= 0
      ) {
        return null;
      }
      return { delayMs: seconds * 1000, message: body.message };
    };

    psynet.waitIfRetryLater = async function (request) {
      // Return true, after waiting, when a rejected response should be resent.
      let rejection = psynet.retryLaterRejection(request);
      if (rejection === null) {
        psynet.showStatusNotice("psynet-retry-notice", null);
        return false;
      }
      psynet.log.info("The response can't be accepted yet; sending it again later.");
      psynet.showStatusNotice("psynet-retry-notice", rejection.message);
      await new Promise((resolve) => setTimeout(resolve, rejection.delayMs));
      return true;
    };

    psynet.waitIfAppIsWaking = async function (request, retry, options = {}) {
      // Return true, after waiting, when a sleeping app's 503 should be
      // resent. ``retry`` carries the deadline across one submission's tries.
      let delay = psynet.hibernationRetryDelayMs(request);
      if (delay !== null) {
        if (retry.deadline === undefined) {
          retry.deadline = Date.now() + psynet.hibernationRetryLimitMs;
        }
        if (Date.now() < retry.deadline) {
          psynet.log.warn("The experiment is waking up; retrying the submission.");
          if (!options.timelineHoldResume) {
            psynet.showWakingNotice(true);
          }
          await new Promise((resolve) => setTimeout(resolve, delay));
          return true;
        }
      }
      psynet.showWakingNotice(false);
      return false;
    };

    psynet.scheduleTimelineHoldBusyRetry = function (controller) {
      if (!controller || controller.stopped) {
        return;
      }
      if (controller.busyRetryTimer != null) {
        return;
      }
      controller.busyRetryTimer = setTimeout(() => {
        controller.busyRetryTimer = null;
        if (controller.stopped || psynet.timelineHold !== controller) {
          return;
        }
        psynet.resumeTimelineHold("queued hold wake");
      }, psynet.timelineHoldBusyRetryMs);
    };

    psynet.handleHoldResumeTransportFailure = async function (request) {
      let status = request && request.status;
      psynet.log.warn(
        "A timeline hold resume check failed (" +
          (status || "network") +
          "); keeping the preserved page.",
      );
      if (psynet.timelineHold) {
        // Match busy 503: do not set resumeRequested, or the in-flight
        // resume's finally would wake again immediately.
        psynet.scheduleTimelineHoldCheck(psynet.timelineHold);
      }
      return false;
    };

    psynet.handleBusyResponse = async function (request, options = {}) {
      let body = {};
      try {
        body = JSON.parse(request.response);
      } catch (error) {
        body = {};
      }
      let message =
        body.message || "The experiment is temporarily busy. Please try again.";
      if (options.timelineHoldResume) {
        psynet.log.warn("A timeline hold resume check was busy: " + message);
        if (psynet.timelineHold) {
          // The same POST already retried one busy 503. Do not set
          // resumeRequested (that livelocks in finally) and do not wait for
          // the safety poll: stacked-hold tests silence it, and the hold
          // timeout is much slower than a partner wake.
          if (!psynet.timelineHold.busyRetryUsed) {
            psynet.timelineHold.busyRetryUsed = true;
            psynet.scheduleTimelineHoldBusyRetry(psynet.timelineHold);
          }
          // A later busy 503 lets resumeTimelineHold's finally schedule the
          // safety poll once. Scheduling here as well double-counts it.
        }
        return false;
      }
      psynet.log.warn("The experiment was busy: " + message);
      if (options.background) {
        psynet.answers.handle = null;
        psynet.answers.showAgain = true;
        await psynet.alert(message);
        return false;
      }
      psynet.alert(message);
      psynet.restoreSubmissionControlState();
      return false;
    };

    let onSuccessResponse = async function (request, onRejection, options) {
      let response = JSON.parse(request.response);
      if (response.submission === "approved") {
        return await psynet.handleApprovedResponse(response);
      }
      if (response.submission === "rejected") {
        // Keep recording for the corrected answer.
        await backgroundRecorder?.resume();
        return await psynet.handleRejectedResponse(
          response,
          onRejection,
          options,
        );
      }
      throw Error("Received a malformed response.");
    };

    let onPageUpdated = function (event) {
      if (typeof unityInstance === "undefined") return;
      console.log(
        "Dispatched 'onPageUpdated' event. Sending data to Unity:\nattributes:" +
          psynet.page.attributes +
          "\ncontents:" +
          psynet.page.contents,
      );
      unityInstance.SendMessage(
        "PsynetObj",
        "GetData",
        JSON.stringify({
          attributes: psynet.page.attributes,
          contents: psynet.page.contents,
        }),
      );
    };

    let onErrorResponse = function () {
      psynetErrorPage.go({
        uniqueId: psynet.uniqueId,
        participantId: psynetTemplateData.participantId,
      });
    };

    let addBlobs = function (formData, blobs) {
      for (let [key, value] of Object.entries(blobs)) {
        if (key === "json") {
          throw Error("Blobs may not be named 'json'.");
        }
        formData.append(key, value);
      }
    };

    let prepareJsonSubmission = function (rawAnswer, metadata, options = {}) {
      var currentTime = new Date();

      var allMetadata = {
        time_taken: (currentTime - psynet.pageLoadTime) / 1000,
        platform: platform.toString(),
        download_speed_megabits_per_sec: psynet.estimateDownloadSpeed(),
        event_log: psynet.trial.eventLog,
      };

      if (metadata !== undefined) {
        for (var x in metadata) {
          allMetadata[x] = metadata[x];
        }
      }

      return JSON.stringify({
        participant_id: psynet.participantId,
        page_uuid: options.pageUuid ?? psynet.submissionPageUuid,
        assignment_id: psynet.assignmentId,
        unique_id: psynet.uniqueId,
        raw_answer: rawAnswer,
        metadata: allMetadata,
        include_timeline_fragment: !psynet.page.attributes
          ?.requires_full_page_reload,
        timeline_hold_resume: Boolean(options.timelineHoldResume),
        interrupted: Boolean(options.interrupted),
        back: Boolean(options.back),
      });
    };

    // Document ownership preserves uploads across in-place page cleanup.
    let recordingCapture;
    psynet.getRecordingCapture = function () {
      recordingCapture ||= recordingModule("/static/scripts/recording-capture.js").then(module => ({
        devices: new module.RecordingDevices(),
        RecordingClip: module.RecordingClip,
      })).catch(error => { recordingCapture = null; throw error; });
      return recordingCapture;
    };
    // Streams belong to the document so that consecutive recording pages reuse
    // them without asking again. Release any the new page does not capture, so
    // the camera light and screen-sharing banner turn off between recordings.
    psynet.releaseUnusedRecordingStreams = async function () {
      if (!recordingCapture) return;
      const captured = new Set(psynet.pageState.recordingCaptureSources || []);
      try {
        const {devices} = await recordingCapture;
        for (const source of [...devices.streams.keys()]) {
          if (!captured.has(source)) devices.release(source);
        }
      } catch (error) {
        psynet.log.warn(`Could not release recording streams: ${error.message}`);
      }
    };
    // Ordinary transitions stop the page's background clips and release streams
    // while rebuilding the page. Holds keep the page, so they do it here.
    psynet.endPageRecording = async function (captureSources) {
      await backgroundRecorder?.discard();
      psynet.pageState.recordingCaptureSources = captureSources;
      await psynet.releaseUnusedRecordingStreams();
    };
    let recordingUploadQueue;
    let recordingUploadMessage;
    // Lets the participant leave while recordings or answers are still being
    // sent, for example to exit the experiment.
    psynet.allowUnload = function () {
      recordingUploadQueue?.allowUnload();
      answersMayBeLost = false;
    };
    psynet.allowRecordingUnload = psynet.allowUnload;
    psynet.drainRecordingUploads = async function () {
      if (!recordingUploadQueue?.pendingBytes) return;
      psynet.setTimelineTransitionBusy(true);
      psynet.showTimelineHoldIndicator(recordingUploadMessage);
      try { await recordingUploadQueue.drain(); }
      finally {
        psynet.setTimelineTransitionBusy(false);
        psynet.hideTimelineHoldIndicator();
      }
    };
    let backgroundRecorder;
    let backgroundUnavailable = false;

    // Backpressure: a participant may run at most one recording page ahead of
    // their uploads, and only if the queue has room for this page's
    // recordings. On a slow connection they wait here, as they would have for
    // an upload inside the submission, instead of building a backlog.
    async function waitForRecordingBacklog(recordings, maxBytes) {
      if (recordingUploadQueue.hasRoom(recordings, maxBytes)) return;
      psynet.showTimelineHoldIndicator(recordingUploadMessage);
      try { await recordingUploadQueue.waitForRoom(recordings, maxBytes); }
      finally { psynet.hideTimelineHoldIndicator(); }
    }
    async function recordingModule(path) {
      let timer;
      try {
        return await Promise.race([import(path),new Promise((_,reject) => {
          timer = setTimeout(() => reject(new Error("Recording transport initialization timed out.")),5000);
        })]);
      } finally { clearTimeout(timer); }
    }
    // One document-wide queue for all recording controls. Its fixed capacity
    // (the queue default, two maximum-size recordings) must not depend on which
    // control happens to create it first.
    async function getRecordingQueue() {
      recordingUploadMessage = (psynet.pageConfig.recordingLabels || psynet.pageState.backgroundRecording?.labels)?.uploading || recordingUploadMessage;
      if (!recordingUploadQueue) {
        const {MediaUploadQueue} = await recordingModule("/static/scripts/media-upload.js");
        recordingUploadQueue = new MediaUploadQueue();
      }
      return recordingUploadQueue;
    }
    psynet.prepareBackgroundRecording = async function () {
      await backgroundRecorder?.discard();
      backgroundUnavailable = false;
      const config = psynet.pageState.backgroundRecording;
      if (!config) return;
      try {
        await getRecordingQueue();
        const {BackgroundRecorder} = await recordingModule("/static/scripts/background-recording.js");
        backgroundRecorder ||= new BackgroundRecorder((await psynet.getRecordingCapture()).devices);
        await backgroundRecorder.begin(config);
      } catch (error) {
        psynet.log.warn(`Background recording unavailable: ${error.message}`);
        backgroundUnavailable = true;
      }
    };

    // A recording submission whose acceptance is still unknown (the reply was
    // lost or unreadable). Until the server answers definitively, every resend
    // on the same page uses this exact submission: the same JSON, recordings and
    // recovery secret. The server can then replay its original acceptance, and
    // the uploaded bytes match the reservation it issued.
    let unconfirmedRecordingSubmission = null;
    let recordingSubmissionToResend = function () {
      if (unconfirmedRecordingSubmission?.pageUuid !== psynet.submissionPageUuid) {
        unconfirmedRecordingSubmission = null;
      }
      return unconfirmedRecordingSubmission;
    };

    // The server may have accepted the answer, and an error page would lose its
    // recordings. Let the participant resend the same submission instead, so the
    // server can recover its original reply.
    let offerRecordingResend = async function (request, options) {
      psynet.log.warn(
        `Recording submission outcome unknown (HTTP ${request.status}); keeping it for a resend.`,
      );
      let message =
        (psynet.pageConfig.recordingLabels || psynet.pageState.backgroundRecording?.labels)?.unconfirmed ||
        "We could not confirm that your answer was received. Please check your connection and press Next again.";
      if (options.background) {
        // Showing the trial again lets the participant answer, which resends.
        psynet.answers.handle = null;
        psynet.answers.showAgain = true;
        await psynet.alert(message);
        return;
      }
      psynet.alert(message);
      psynet.restoreSubmissionControlState();
    };

    let submitGenericResponse = async function (
      rawAnswer,
      metadata,
      blobs,
      onSuccessResponse,
      onErrorResponse,
      onRejection,
      options,
    ) {
      // rawAnswer - an arbitrary Javascript object (not necessarily an Object) to be sent to JSON
      // blobs - optional Object, each attribute should be a blob to upload.
      //       - Note that 'json' is not a permitted name for an attribute
      //
      // Returns true if the answer passed validation checks, false otherwise.
      // Predicted answers are sent while the participant answers the next trial.
      if (!options.background) {
        if (!options.timelineHoldResume) {
          psynet.captureSubmissionControlState();
        }
        $(" .response, .submit ").prop("disabled", true);
      }

      let capturedRecordings = {};
      const submittedPageUuid = options.pageUuid ?? psynet.submissionPageUuid;
      // Answers sent in the background carry no recordings unless queued with
      // them, as the page's settings may already be the next trial's.
      const withoutRecordings =
        options.timelineHoldResume || (options.background && !options.withRecordings);
      const background = withoutRecordings ? null : psynet.pageState.backgroundRecording;
      const sources = withoutRecordings ? null : (background ? background.sources : psynet.pageState.asynchronousUploadSources);
      const resend = Array.isArray(sources) ? recordingSubmissionToResend() : null;
      let json;
      if (resend) {
        psynet.log.info("Resending a recording submission whose acceptance is unconfirmed.");
        capturedRecordings = resend.recordings;
        json = resend.json;
        blobs = {};
      } else if (Array.isArray(sources)) {
        if (background) {
          let capture;
          try {
            if (backgroundUnavailable) throw new Error("Background capture could not initialize.");
            capture = await backgroundRecorder.finish();
          } catch (error) {
            psynet.log.warn(`Background recording unavailable: ${error.message}`);
            capture = {recordings:{},sizes:{},unavailable:Object.fromEntries(sources.map(source => [source,"capture_error"]))};
          }
          try {
            await waitForRecordingBacklog(capture.recordings, background.max_bytes);
            const prepared = recordingUploadQueue.prepare(capture.recordings, background.max_bytes);
            capturedRecordings = prepared.recordings;
            // More specific capture outcomes take precedence over an empty-blob result.
            capture.unavailable = {...prepared.unavailable, ...capture.unavailable};
          } catch (error) {
            psynet.log.warn(`Recording transport unavailable: ${error.message}`);
            capturedRecordings = {};
            capture.unavailable = {
              ...Object.fromEntries(sources.map(source => [source, "transport_unavailable"])),
              ...capture.unavailable,
            };
          }
          metadata = {...metadata,background_recording:{sizes:capture.sizes,unavailable:capture.unavailable,outcomes:capture.outcomes}};
        } else {
          const sizes = {};
          for (const source of sources) {
            const blob = blobs?.[`${source}Recording`];
            capturedRecordings[source] = blob;
            sizes[source] = blob instanceof Blob ? blob.size : 0;
          }
          let unavailable;
          try {
            const maxBytes = psynet.pageConfig.asynchronousUploadMaxBytes;
            await getRecordingQueue();
            await waitForRecordingBacklog(capturedRecordings, maxBytes);
            const prepared = recordingUploadQueue.prepare(capturedRecordings, maxBytes);
            capturedRecordings = prepared.recordings;
            unavailable = prepared.unavailable;
          } catch (error) {
            psynet.log.warn(`Recording transport unavailable: ${error.message}`);
            capturedRecordings = {};
            unavailable = Object.fromEntries(sources.map(source => [source, "transport_unavailable"]));
          }
          metadata = { ...metadata, recording_uploads: sizes, recording_upload_unavailable: unavailable };
          blobs = {};
        }
        const secret = Array.from(crypto.getRandomValues(new Uint8Array(32)), value => value.toString(16).padStart(2, "0")).join("");
        metadata = {...metadata, recording_recovery_secret:secret};
        json = prepareJsonSubmission(rawAnswer, metadata, options);
        unconfirmedRecordingSubmission = {
          pageUuid: psynet.submissionPageUuid, json, recordings: capturedRecordings,
        };
      } else {
        json = prepareJsonSubmission(rawAnswer, metadata, options);
      }

      var formData = new FormData();
      formData.append("json", json);

      if (blobs !== undefined) {
        addBlobs(formData, blobs);
      }

      return new Promise((resolve) => {
        const submissionStarted = performance.now();
        let attempt = 0;
        let busyRetries = 0;
        let firstSentAt;
        let wakeRetry = {};
        let send = function (countAttempt = true) {
          if (countAttempt) attempt += 1;
          // The busy window starts once the app is awake, not at the first send.
          if (busyRetries === 0) firstSentAt = Date.now();
          let request = new XMLHttpRequest();
          request.onreadystatechange = async function () {
            if (request.readyState !== 4) return;
            if (await psynet.waitIfAppIsWaking(request, wakeRetry, options)) {
              send(false);
              return;
            }
            if (await psynet.waitIfRetryLater(request)) {
              send(false);
              return;
            }
            const busyRetryMs = psynet.isBusyResponse(request)
              ? psynet.busyRetryDelayMs(busyRetries, options, Date.now() - firstSentAt)
              : null;
            if (busyRetryMs !== null) {
              busyRetries += 1;
              psynet.log.warn(
                "The experiment was busy; retrying the submission.",
              );
              await new Promise((retry) => setTimeout(retry, busyRetryMs));
              // Busy retries have their own budget, separate from transport retries.
              send(false);
              return;
            }
            let invalidJson = false;
            if (request.status === 200) {
              try { JSON.parse(request.response); } catch (_) { invalidJson = true; }
            }
            if (Array.isArray(sources) && attempt < 3 &&
                !psynet.isBusyResponse(request) &&
                ([0, 502, 503, 504].includes(request.status) || invalidJson)) {
              await new Promise(retry => setTimeout(retry, 500));
              send();
              return;
            }
            let passedValidation = false;
            try {
              if (request.status === 200) {
                psynet.log.debug("Response was successfully received.");
                const accepted = JSON.parse(request.response);
                if (Array.isArray(sources)) {
                  // The server answered definitively: an approval enqueues this
                  // submission's recordings below, and a rejection lets the next
                  // attempt send a corrected answer with a new snapshot.
                  unconfirmedRecordingSubmission = null;
                }
                if (accepted.submission === "approved" && Array.isArray(sources)) {
                  const serverTime = Date.parse(accepted.recording_upload_server_time);
                  for (const upload of accepted.recording_uploads || []) {
                    // Bound retention by the original lifetime cap even on a replay.
                    const deadline = submissionStarted + Date.parse(upload.expires_at) - serverTime;
                    try {
                      recordingUploadQueue.enqueue({
                        ...upload, deadline, blob: capturedRecordings[upload.source],
                        group: submittedPageUuid, renewInterval: upload.renew_interval_ms,
                      }).then(outcome => {
                        if (outcome.status === "failed") {
                          psynet.log.warn(`Recording ${upload.id} upload failed: ${outcome.reason}`);
                        }
                      });
                    } catch (error) {
                      psynet.log.warn(`Could not queue recording ${upload.id}: ${error.message}`);
                    }
                  }
                }
                passedValidation = await onSuccessResponse(
                  request,
                  onRejection,
                  options,
                );
              } else if (psynet.isBusyResponse(request)) {
                passedValidation = await psynet.handleBusyResponse(
                  request,
                  options,
                );
              } else if (psynet.isUnknownParticipantResponse(request)) {
                // Retrying (as a timeline hold would) can't bring the session
                // back; the error page explains.
                psynet.stopTimelineHold();
                onErrorResponse(request);
              } else if (options.timelineHoldResume) {
                passedValidation =
                  await psynet.handleHoldResumeTransportFailure(request);
              } else if (Array.isArray(sources) && [0, 502, 503, 504].includes(request.status)) {
                // Only a transport failure leaves acceptance unknown; PsyNet's
                // own error replies go to its error recovery as before.
                await offerRecordingResend(request, options);
              } else {
                psynet.log.debug("Something went wrong.");
                onErrorResponse(request);
              }
            } catch (error) {
              if (options.timelineHoldResume && request.status !== 200) {
                psynet.log.warn(error.stack || String(error));
                passedValidation =
                  await psynet.handleHoldResumeTransportFailure(request);
              } else if (Array.isArray(sources) && unconfirmedRecordingSubmission) {
                // The reply could not be read, so acceptance is still unknown.
                psynet.log.warn(error.stack || String(error));
                await offerRecordingResend(request, options);
              } else if (psynetTemplateData.flags.inplaceTimelineTransitions) {
                await psynet.handleTimelineTransitionFailure(error);
              } else {
                psynet.log.error(error.stack || String(error));
                onErrorResponse(request);
              }
            } finally {
              resolve(passedValidation);
            }
          };
          request.open("POST", "/response");
          // Long enough for lock waits and barrier checks under load.
          if (options.timelineHoldResume || Array.isArray(sources)) {
            request.timeout = psynet.timelineHoldResumeTimeoutMs;
          }
          request.send(formData);
        };
        send();
      });
    };

    let createTrialProgress = function () {
      let config = psynetTemplateData.trialProgressDisplayConfig;
      let opacities = { light: 0.25, medium: 0.6, dark: 1.0 };

      let init = function () {
        config.stages.forEach((stage) => (stage.html = {}));
        config.stages.forEach((stage) => {
          stage.html.past = addBarSegment(stage.color, opacities.dark);
        });
        config.stages.forEach((stage) => {
          stage.html.future = addBarSegment(stage.color, opacities.light);
        });
        config.stages.forEach((stage) => {
          stage.update = function (elapsed) {
            let proportionOfStageComplete = bound(
              (elapsed - stage.time[0]) / stage.duration,
              0,
              1,
            );
            let proportionOfBarComplete =
              (proportionOfStageComplete * stage.duration) / config.duration;
            stage.html.past.setWidth(100 * proportionOfBarComplete);
            let proportionOfStageIncomplete = 1 - proportionOfStageComplete;
            let proportionOfBarIncomplete =
              (proportionOfStageIncomplete * stage.duration) / config.duration;
            stage.html.future.setWidth(100 * proportionOfBarIncomplete);
            if (proportionOfStageComplete > 0) {
              if (stage.persistent || proportionOfStageComplete < 1) {
                activeStage = stage;
              } else {
                activeStage = null;
              }
            }
          };
        });
        if (psynet.trialProgressIntervalId) {
          clearInterval(psynet.trialProgressIntervalId);
        }
        psynet.trialProgressIntervalId = psynet.trial.setRepeatingTimer(
          update,
          5,
        );
      };

      let bound = function (x, min, max) {
        return Math.max(min, Math.min(x, max));
      };

      let addBarSegment = function (color, opacity) {
        let bar = $("#trial-progress-bar");
        let segment = $("<div/>", {
          class: "progress-bar trial-progress-bar-segment",
          role: "progressbar",
          style:
            "width: 0%; opacity: " +
            opacity +
            "; background-color: " +
            psynet.theme.resolveColor(color) +
            ";",
          "aria-valuenow": "0",
          "aria-valuemin": "0",
          "aria-valuemax": "100",
        });
        bar.append(segment);
        segment.setWidth = function (percent) {
          segment.css("width", percent + "%");
          segment.attr("aria-valuenow", percent);
        };
        return segment;
      };

      let activeStage = null;
      let startTime = null;

      let start = function () {
        startTime = psynet.trial.getGlobalTime();
      };

      let stop = function () {
        startTime = null;
        activeStage = null;
      };

      let setText = function (content, color) {
        if (content == "") {
          resetText();
        } else {
          let text = $("#trial-progress-caption-contents");
          text.text(content);
          if (color) {
            text.css("color", psynet.theme.resolveColor(color));
          }
        }
      };

      let resetText = function () {
        let text = $("#trial-progress-caption-contents");
        text.html("&nbsp;");
      };

      let update = function () {
        let elapsed =
          startTime !== null ? psynet.trial.getGlobalTime() - startTime : 0.0;
        config.stages.forEach((s) => s.update(elapsed));
        if (config.stages.length > 0) {
          if (activeStage) {
            setText(activeStage.caption, activeStage.color);
          } else {
            resetText();
          }
        }
      };

      psynet.trial.onEvent("trialConstruct", init, { priority: -1000 });
      psynet.trial.onEvent(config.start, start);
      psynet.trial.onEvent("trialStopped", stop);
      psynet.trial.onEvent("pageUpdated", onPageUpdated);

      return {
        stages: config.stages,
        setText: setText,
        start: start,
        stop: stop,
      };
    };

    psynet.trialProgress = createTrialProgress();

    psynet.audio = psynet.media.data.audio;
    psynet.image = psynet.media.data.image;
    psynet.html = psynet.media.data.html;
    psynet.video = psynet.media.data.video;

    return psynet;
  })();

  let updateProgressAndReward = function () {
    // Until queued answers reach the server, it reports the progress from
    // before them, while a page shown in advance already has the new one.
    if (psynet.uniqueId !== undefined && !psynet.answers?.queue.length) {
      $.ajax({
        url: "/timeline/progress_and_reward",
        cache: false,
        data: { uniqueId: psynet.uniqueId },
        error: function (request) {
          if (psynet.isUnknownParticipantResponse(request)) {
            clearInterval(psynet.progressAndRewardTimer);
            psynet.stopTimelineHold();
            psynetErrorPage.go({
              uniqueId: psynet.uniqueId,
              participantId: psynetTemplateData.participantId,
            });
          }
        },
      }).done(function (data) {
        let progressPercentage = data["progressPercentage"];
        let progressPercentageStr = progressPercentage + "%";
        // The bar carries the width and the accessible value; the visible
        // percentage is drawn from the label's data attribute.
        $("#timeline-progress-bar").css("width", progressPercentageStr);
        $("#timeline-progress-bar").attr("aria-valuenow", progressPercentage);
        $("#timeline-progress-label").attr("data-progress", progressPercentageStr);

        if (data["reward"] !== undefined) {
          $("#time-reward").text(data["reward"]["time"].toFixed(2));
          $("#performance-reward").text(
            data["reward"]["performance"].toFixed(2),
          );
          $("#total-reward").text(data["reward"]["total"].toFixed(2));
        }
      });
    }
  };
  psynet.updateProgressAndReward = updateProgressAndReward;

  if (psynetTemplateData.flags.dynamicallyUpdateProgressBarAndReward) {
    psynet.progressAndRewardTimer = setInterval(updateProgressAndReward, 1000);
  }

  function alertParticipantOpenedDevtools() {
    console.warn(
      "You have opened the developer tools. " +
        "The experimenter is informed about this possible misconduct. " +
        "You might be excluded from the experiment.",
    );
  }

  function writeToDbParticipantOpenedDevtools() {
    dallinger.post(psynetTemplateData.routes.participantOpenedDevtools);
  }

  function logParticipantOpenedDevtools() {
    psynet.log.warning(
      "Participant " +
        psynet.participantId +
        " opened the browser's developer tools.",
    );
  }

  function isConsoleOpen() {
    let consoleOpen = false;
    let f = function () {};
    f.toString = function () {
      consoleOpen = true;
    };
    console.profile(f);
    console.profileEnd(f);
    return consoleOpen;
  }

  if (psynetTemplateData.flags.checkParticipantOpenedDevtools) {
    let warnedDevtools = false;
    setInterval(() => {
      if (!warnedDevtools && isConsoleOpen()) {
        logParticipantOpenedDevtools();
        writeToDbParticipantOpenedDevtools();
        alertParticipantOpenedDevtools();
        warnedDevtools = true;
      }
    }, 1000);
  }

  window.psynet = psynet;
  if (window.psynetLayout) {
    psynet.layout = window.psynetLayout;
  }

  psynet.clearLucidTermination = function () {
    psynet.removeBeforeUnloadEventListener();
    $(document).off(".psynetLucidTermination");

    if (psynet.lucidTerminationIntervalIds) {
      psynet.lucidTerminationIntervalIds.forEach((id) => clearInterval(id));
    }
    psynet.lucidTerminationIntervalIds = [];

    if (psynet.lucidTerminationEvents && psynet.lucidTerminationResetHandler) {
      psynet.lucidTerminationEvents.forEach((eventName) => {
        window.removeEventListener(eventName, psynet.lucidTerminationResetHandler);
      });
    }
    psynet.lucidTerminationEvents = [];
    psynet.lucidTerminationResetHandler = null;
  };

  psynet.initEarlyExitButton = function () {
    // Keep a failed script load local to the Leave button rather than
    // failing the whole page bootstrap.
    if (!window.psynetEarlyExit) {
      psynet.log.error("The early-exit script did not load.");
      return;
    }
    window.psynetEarlyExit.init();
  };

  psynet.initLucidTermination = function () {
    psynet.clearLucidTermination();
    psynet.terminateParticipant = function (reason) {
      psynet.log.error(
        `Not terminating the participant (reason: ${reason}): ` +
          "the experiment does not recruit through Lucid.",
      );
    };

    if (!psynetTemplateData.flags.lucidRecruitment) {
      return;
    }

    const NO_FOCUS_TIMEOUT = psynetTemplateData.lucid.noFocusTimeoutMs;
    const NO_FOCUS_TIMEOUT_REASON =
      psynetTemplateData.lucid.noFocusTimeoutReason;
    const OVERALL_TIMEOUT = psynetTemplateData.lucid.overallTimeoutS;
    const POLLING_INTERVAL = 1000;

    let triedToLeave = false;
    let noFocusSince = 0;
    let noActivitySince = 0;
    let secondsLeft = psynetTemplateData.lucid.secondsLeft;

    function terminateParticipant(reason) {
      psynet.removeBeforeUnloadEventListener();
      clearInterval(checkTriedToLeaveIntervalID);
      clearInterval(clockIntervalID);
      // Termination ends the session like early exit, so it abandons pending
      // uploads instead of holding the participant until their deadlines.
      psynet.allowUnload();
      return window.location.replace(
        "/terminate_participant?" +
          new URLSearchParams({ unique_id: psynetTemplateData.uniqueId, reason }),
      );
    }
    psynet.terminateParticipant = terminateParticipant;

    function checkTriedToLeave() {
      if (triedToLeave) {
        terminateParticipant("user-tried-to-leave");
      }
    }

    function updateClocks() {
      let msg = "";

      if (psynet.timelineHold) {
        // Overlay waits replace WaitPage reloads. Sitting on a hold is not
        // inactivity or no-focus; overall HIT time still counts below.
        noFocusSince = 0;
        noActivitySince = 0;
      } else if (document.hasFocus()) {
        noFocusSince = 0;
      } else {
        noFocusSince += POLLING_INTERVAL;
        if (noFocusSince > NO_FOCUS_TIMEOUT) {
          terminateParticipant(
            NO_FOCUS_TIMEOUT_REASON + NO_FOCUS_TIMEOUT / 1000 + "s",
          );
        } else {
          msg =
            "No focus: " +
            noFocusSince / 1000 +
            "/" +
            NO_FOCUS_TIMEOUT / 1000 +
            "s";
        }
      }

      if (!psynet.timelineHold) {
        noActivitySince += POLLING_INTERVAL;
      }
      const noActivityTimeout = psynetTemplateData.lucid.inactivityTimeoutMs;
      if (noActivitySince > noActivityTimeout) {
        terminateParticipant(
          "inactivity-timeout-" +
            psynetTemplateData.lucid.inactivityTimeoutS +
            "s",
        );
      }
      msg +=
        " No activity: " +
        noActivitySince / 1000 +
        "/" +
        noActivityTimeout / 1000 +
        "s";

      if (secondsLeft <= 0) {
        psynet.removeBeforeUnloadEventListener();
        terminateParticipant("overall-timeout-" + OVERALL_TIMEOUT + "s");
      }
      secondsLeft -= POLLING_INTERVAL / 1000;
      msg += " Overall timeout: " + secondsLeft + "/" + OVERALL_TIMEOUT + "s";
    }

    beforeunloadFunction = function (event) {
      if (psynetTemplateData.lucid.shouldWarnOnBeforeUnload) {
        event.returnValue = "Are you sure you want to leave?";
        triedToLeave = true;
      }
    };

    psynet.addBeforeUnloadEventListener();
    window.beforeunloadFunction = beforeunloadFunction;

    const checkTriedToLeaveIntervalID = setInterval(
      checkTriedToLeave,
      POLLING_INTERVAL,
    );
    const clockIntervalID = setInterval(updateClocks, POLLING_INTERVAL);

    psynet.lucidTerminationIntervalIds = [
      checkTriedToLeaveIntervalID,
      clockIntervalID,
    ];

    $(document).on(
      "click.psynetLucidTermination",
      ".btn:not(#early-exit-button):not(#early-exit-cancel), .sd-btn",
      function () {
        psynet.removeBeforeUnloadEventListener();
      },
    );

    const events = [
      "click",
      "keypress",
      "load",
      "mousedown",
      "mousemove",
      "touchstart",
    ];
    psynet.lucidTerminationEvents = events;
    psynet.lucidTerminationResetHandler = function () {
      noActivitySince = 0;
    };
    events.forEach((eventName) => {
      window.addEventListener(eventName, psynet.lucidTerminationResetHandler);
    });
  };
})();
