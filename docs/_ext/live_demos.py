"""Where readers can see a demo's code, and where they can try it.

``demos/live.json`` lists the demos that are deployed, with their addresses::

    {
      "experiments/gibbs_within": "https://creatures.example.org"
    }

The homepage, the demo catalog and the slides show a *Try it* button for each of
these, next to the link to its code. The other demos only have the link to the
code. ``docs/developer/updating_documentation.rst`` explains how to add one.
"""

import html
import json
from pathlib import Path

from sphinx.errors import ConfigError

ROOT = Path(__file__).resolve().parents[2]
LIVE = "demos/live.json"
CODE_URL = "https://gitlab.com/PsyNetDev/PsyNet/-/tree/master/demos/"


def code_url(demo):
    """The address of a demo's code on GitLab."""
    return CODE_URL + demo


def load_live(path, demos=ROOT / "demos"):
    """Return the addresses of the deployed demos, by their path in ``demos/``."""
    live = json.loads(Path(path).read_text(encoding="utf-8"))
    for demo, url in live.items():
        if not (demos / demo / "experiment.py").is_file():
            raise ConfigError(f"{LIVE}: there is no demo called {demo!r}")
        if not str(url).startswith("https://"):
            raise ConfigError(f"{LIVE}: {demo!r} needs an address with https://")
    return live


def live_url(app, demo):
    """The address where readers can try a demo, or None."""
    return app.config.psynet_live_demos.get(demo)


def live_button(app, demo, title):
    """The *Try it* button for a demo's card, or nothing."""
    url = live_url(app, demo)
    if url is None:
        return ""
    return (
        f'<a class="btn try" href="{html.escape(url)}" '
        f'aria-label="Try it: {html.escape(title)}">Try it</a>'
    )


def _read(app, config):
    # As a config value, a change to the file redraws every page.
    config.psynet_live_demos = load_live(Path(app.srcdir) / LIVE)


def setup(app):
    app.add_config_value("psynet_live_demos", {}, "env", types=[dict])
    app.connect("config-inited", _read)
    return {"parallel_read_safe": True, "parallel_write_safe": True}
