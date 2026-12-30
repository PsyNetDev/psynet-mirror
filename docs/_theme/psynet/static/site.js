// The header of every page: light and dark mode, versions, search and menu.
{
  const $ = (id) => document.getElementById(id);
  const root = document.documentElement;

  // Light and dark: follow the system until someone chooses
  const button = $("mode");
  const dark = matchMedia("(prefers-color-scheme: dark)");
  const stored = () => {
    try {
      return localStorage.getItem("mode");
    } catch {
      return null;
    }
  };
  const wear = (theme) => {
    root.dataset.theme = theme;
    button.setAttribute("aria-pressed", theme === "dark");
    dispatchEvent(new Event("themechange"));
  };
  const chosen = () => ["light", "dark"].includes(stored());
  const own = () => (chosen() ? stored() : dark.matches ? "dark" : "light");
  button.setAttribute("aria-pressed", root.dataset.theme === "dark");
  button.onclick = () => {
    const theme = root.dataset.theme === "dark" ? "light" : "dark";
    try {
      localStorage.setItem("mode", theme);
      localStorage.setItem("theme", theme);
    } catch {
      // The choice then lasts for this page only.
    }
    wear(theme);
  };
  dark.addEventListener("change", () => wear(own()));
  addEventListener("storage", (event) => {
    if (event.key === "mode") wear(own());
  });

  // A line under the header once the page has moved
  const bar = $("bar");
  const line = () => bar.classList.toggle("past", scrollY > 4);
  addEventListener("scroll", line, { passive: true });
  line();

  // Menu
  const burger = $("burger");
  const menu = $("menu");
  const open = (yes) => {
    menu.hidden = !yes;
    burger.setAttribute("aria-expanded", yes);
    document.body.classList.toggle("locked", yes);
  };
  burger.onclick = () => open(menu.hidden);
  matchMedia("(min-width: 1081px)").addEventListener("change", () => open(false));

  // Search
  const find = $("find");
  const search = () => {
    find.showModal();
    find.querySelector("input").select();
  };
  $("finder").onclick = (event) => {
    if (event.metaKey || event.ctrlKey) return;
    event.preventDefault();
    search();
  };
  find.onclick = (event) => {
    if (event.target === find) find.close();
  };

  // Versions
  const versions = $("versions");
  const [pick, list] = versions.children;
  const unfold = (yes) => {
    list.hidden = !yes;
    pick.setAttribute("aria-expanded", yes);
  };
  const { json, version, page } = versions.dataset;
  const base = new URL(root.dataset.content_root, location.href);
  let loaded;
  const load = async () => {
    const entries = await (await fetch(new URL(json, base))).json();
    for (const entry of entries) {
      const link = document.createElement("a");
      link.href = entry.url;
      link.textContent = entry.name ?? entry.version;
      if (entry.version === version) link.setAttribute("aria-current", "true");
      // Open the same page in that version if it has one
      link.onclick = async (event) => {
        if (event.metaKey || event.ctrlKey) return;
        event.preventDefault();
        const same = new URL(page, entry.url).href;
        const found = await fetch(same, { method: "HEAD" }).catch(() => null);
        location.href = found?.ok ? same : entry.url;
      };
      const item = document.createElement("li");
      item.append(link);
      list.append(item);
    }
  };
  pick.onclick = async () => {
    if (!list.hidden) return unfold(false);
    try {
      await (loaded ??= load());
      unfold(true);
    } catch {
      loaded = null;
      list.replaceChildren();
    }
  };
  addEventListener("click", (event) => {
    if (!versions.contains(event.target)) unfold(false);
  });

  addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      if (!list.hidden) {
        unfold(false);
        pick.focus();
      }
      if (!menu.hidden) {
        open(false);
        burger.focus();
      }
    }
    const typing = event.target.closest?.("input, textarea, select, canvas, [contenteditable]");
    const asked =
      (event.key === "/" && !typing) || (event.key === "k" && (event.metaKey || event.ctrlKey));
    if (asked && !find.open) {
      event.preventDefault();
      search();
    }
  });
}
