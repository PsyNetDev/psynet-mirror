"""Sphinx directive that shows demo screenshots as slides.

Each line of the directive body is a demo path relative to ``demos/``::

    .. demo-carousel::

       experiments/gibbs
       experiments/mcmcp

A demo's screenshot is ``_static/images/gallery/<path with / replaced by __>.png``.
Demos without a screenshot show a placeholder. Each slide links to the demo's
source on GitLab, and has a *Try it* button if ``live_demos.py`` knows where the
demo runs. Titles come from ``CAPTIONS`` below. The slides look and move
like those of the ``slides`` directive (``page_blocks.py``), only narrower.
"""

import html
import posixpath
from pathlib import Path

from docutils import nodes
from live_demos import code_url, live_button
from sphinx.util.docutils import SphinxDirective

GALLERY_DIR = Path("_static") / "images" / "gallery"
PLACEHOLDER = "phone_placeholder.svg"

# Titles of the slides. Name the paradigm rather than the folder, and keep them
# short enough for two lines.
CAPTIONS = {
    "pipelines/simple_rating": "Rating sounds (adjectives)",
    "pipelines/similarity": "Rating sounds (similarity)",
    "experiments/staircase_pitch_discrimination": "Adaptive pitch discrimination task",
    "features/trial_cue_adaptive": "Custom adaptive paradigm",
    "experiments/gibbs": "Gibbs Sampling with People",
    "experiments/mcmcp": "Markov Chain Monte Carlo with People",
    "experiments/chain_trial_maker": "Serial reproduction (stories)",
    "experiments/imitation_chain": "Serial reproduction (numbers)",
    "experiments/tapping_iterated": "Serial reproduction (rhythms)",
    "pipelines/tapping": "Isochronous tapping and music entrainment",
    "experiments/vertical_processing": "Singing back chords",
    "experiments/create_and_rate/basic": "Create and rate (basic)",
    "experiments/create_and_rate/robot_voice": "Create and rate (voices)",
    "experiments/create_and_rate/picnic": "Create and rate (rules)",
    "experiments/chatroom_simple": "Chatroom",
    "experiments/rock_paper_scissors_live": "Rock paper scissors",
    "experiments/static": "Rating pictures",
    "features/dense_color": "Rating colors",
    "features/rapid_ratings_built_in": "Rapid ratings",
    "features/staircase_on_one_page": "Adaptive brightness task",
    "experiments/gibbs_within": "Shaping a 3D creature",
    "experiments/gibbs_chords": "Tuning chords by ear",
    "experiments/gibbs_image": "Shaping a flower",
    "experiments/gibbs_audio": "Shaping a voice",
    "experiments/imitation_chain_video": "Passing on a gesture",
    "experiments/graph": "Coloring necklaces",
    "experiments/static_audio": "Repeating a spoken word",
    "experiments/create_rate_sync": "Create and rate (in a group)",
    "experiments/stag_hunt_live": "Stag hunt",
    "experiments/microsociety_live": "Fishing on a shared lake",
    "experiments/shared_canvas_live": "Collecting coins on an island",
    "experiments/bargaining_live": "Bargaining over coins",
    "experiments/public_goods_live": "Public goods game",
    "experiments/vocabulary_test": "Vocabulary tests",
    "experiments/unity_autoplay": "Unity game",
    "experiments/translation": "Translation",
    "experiments/language_tests": "Language tests",
}


class DemoCarousel(SphinxDirective):
    """Render the listed demos as a row of slides."""

    has_content = True

    def run(self):
        demos = [line.strip() for line in self.content if line.strip()]
        static_root = posixpath.relpath(
            "_static", posixpath.dirname(self.env.docname) or "."
        )
        slides = "".join(self._slide(demo, static_root) for demo in demos)
        return [
            nodes.raw(
                "",
                '<div class="slides-frame slides-demos" role="group" aria-label="Demos">'
                f'<div class="slides">{slides}</div></div>',
                format="html",
            )
        ]

    def _slide(self, demo, static_root):
        if not (Path(self.env.srcdir).parent / "demos" / demo).is_dir():
            raise self.error(f"Demo {demo!r} is not a directory under demos/.")
        image = demo.replace("/", "__") + ".png"
        self.env.note_dependency(str(GALLERY_DIR / image))
        if not (Path(self.env.srcdir) / GALLERY_DIR / image).exists():
            image = PLACEHOLDER
        src = posixpath.join(static_root, "images", "gallery", image)
        caption = CAPTIONS.get(demo)
        if caption is None:
            raise self.error(
                f"Demo {demo!r} has no title. Add one to CAPTIONS "
                "in docs/_ext/demo_carousel.py."
            )
        return (
            '<div class="slide">'
            f'<span class="slide-picture slide-phone"><img src="{src}" alt="" loading="lazy"></span>'
            f'<span class="slide-text"><a class="slide-title" href="{code_url(demo)}">'
            f"{html.escape(caption)}</a></span>"
            f"{live_button(self.env.app, demo, caption)}</div>"
        )


def setup(app):
    app.add_directive("demo-carousel", DemoCarousel)
    return {"parallel_read_safe": True, "parallel_write_safe": True}
