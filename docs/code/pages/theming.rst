Theming
=======

Every participant-facing page (ad, consent, timeline, waiting and error pages)
shares a default theme. Page content sits on a white surface over a light
gray page background. The theme itself is black, white and gray, so that color
on a page belongs to the stimuli. Its accent, a near-black ink, marks the
primary action, the progress indicator and selected options. Below 720px wide the surface
padding tightens so that pages fit a phone without horizontal overflow.

Design tokens
-------------

The theme is defined in a single stylesheet, ``psynet/resources/css/participant.css``,
which is served at ``/static/css/participant.css``. It expresses every color
and size through CSS custom properties, so most restyling means redefining a
few tokens rather than overriding rules.

.. list-table::
   :header-rows: 1
   :widths: 30 20 50

   * - Token
     - Default
     - Purpose
   * - ``--psynet-page-bg``
     - ``#f3f3f4``
     - Page background behind the content surface.
   * - ``--psynet-surface``
     - ``#ffffff``
     - Content surface that holds page content.
   * - ``--psynet-surface-sunken``
     - ``#f7f7f8``
     - Panels that group response options.
   * - ``--psynet-chrome-bg``
     - ``#e6e6e8``
     - The progress rail above the content.
   * - ``--psynet-footer-bg``
     - ``var(--psynet-page-bg)``
     - The footer below the content. On phones, it has the color of
       ``--psynet-surface``, like the rest of the page.
   * - ``--psynet-rail-fill``
     - ``var(--psynet-accent)``
     - Filled portion of the timeline progress rail and the media-download
       rail.
   * - ``--psynet-accent-solid``
     - ``var(--psynet-accent)``
     - Fill for solid buttons, with ``--psynet-accent-solid-contrast`` for
       their labels.
   * - ``--psynet-border``
     - ``#e2e2e4``
     - Default border color for surfaces and controls.
   * - ``--psynet-control-border``
     - ``#85858a``
     - Outline of response buttons, dark enough to mark a control that has no
       fill.
   * - ``--psynet-text``
     - ``#1b1b1d``
     - Body text.
   * - ``--psynet-text-muted``
     - ``#626266``
     - Secondary text, for example the reward footer.
   * - ``--psynet-accent``
     - ``#1b1b1d``
     - Primary action, progress fill, selected states, focus ring.
   * - ``--psynet-accent-rgb``
     - ``27, 27, 29``
     - Comma-separated channels of the accent. Bootstrap links and
       utilities such as ``text-primary`` read this, not the hex token.
   * - ``--psynet-accent-hover``
     - ``#3f3f44``
     - Hover state for primary actions and links.
   * - ``--psynet-accent-hover-rgb``
     - ``63, 63, 68``
     - Comma-separated channels of the hover color, for Bootstrap.
   * - ``--psynet-accent-soft``
     - ``#ececee``
     - Light tint behind selected and hovered response options.
   * - ``--psynet-accent-contrast``
     - ``#ffffff``
     - Text drawn on the accent, for example primary-button labels.
   * - ``--psynet-danger``
     - ``#c0454c``
     - Recording, warnings, "too loud" audio-meter states, and the footer's
       **Leave** button. The named color ``red`` resolves here.
   * - ``--psynet-danger-soft``
     - ``#fbeff0``
     - Quiet danger surface, for example hovering **Leave**.
   * - ``--psynet-success``
     - ``#2f7d5b``
     - Completed stages and "just right" audio-meter states. The named
       color ``green`` resolves here.
   * - ``--psynet-warning``
     - ``#9a6700``
     - Get-ready stages. The named color ``orange`` resolves here.
   * - ``--psynet-info``
     - ``#2f6fc4``
     - Neutral notices and stages. The named color ``blue`` resolves here.
   * - ``--psynet-radius-button``
     - ``2rem``
     - Corner radius of buttons.
   * - ``--psynet-content-width``
     - ``900px``
     - Maximum width of the content surface.
   * - ``--psynet-measure``
     - ``62ch``
     - Maximum width of prose.
   * - ``--psynet-graphic-vertical-chrome``
     - ``25rem``
     - Height reserved around a
       :class:`~psynet.graphics.GraphicPrompt` so the page fits the window.
       Windows below 540px tall use ``10rem``.
   * - ``--psynet-graphic-min-size``
     - ``8rem``
     - Minimum size of a graphic when the reserved height applies.
   * - ``--psynet-audio-meter-height``
     - ``10px``
     - Height of the microphone-level track.

To recolor an experiment, redefine the tokens in your own stylesheet. In the
light palette, buttons, progress and focus follow ``--psynet-accent``, but
hover states and the tint behind selected response options have their own
tokens (``--psynet-accent-hover`` and ``--psynet-accent-soft``). Links and
Bootstrap utilities such as ``text-primary`` also need the matching ``-rgb``
tokens, because Bootstrap composes those colors from RGB triples:

.. code-block:: css

    /* static/theme.css */
    :root {
        --psynet-accent: #7a4fa3;
        --psynet-accent-rgb: 122, 79, 163;
        --psynet-accent-hover: #623e84;
        --psynet-accent-hover-rgb: 98, 62, 132;
        --psynet-accent-soft: #f1eaf7;
        --psynet-page-bg: #f5f2f8;
    }

Register the stylesheet on the experiment class:

.. code-block:: python

    class Exp(psynet.experiment.Experiment):
        css_links = ["static/theme.css"]

PsyNet adds a content version to this local URL when it renders the page, so
the URL changes whenever the file changes and no cache-busting query
parameters are needed. Raw ``<link>`` or ``<script>`` tags written directly in
a custom template are not rewritten; their unversioned ``/static/...`` URLs
still work and are revalidated by the browser instead of cached indefinitely.

``participant.css`` avoids ``!important``, so an ordinary rule in your own
stylesheet overrides a default without extra specificity. The
``demos/features/custom_theme`` demo is a complete example.

.. note::

    Token overrides apply to timeline pages. ``css`` and ``css_links`` are not
    currently injected into the ad and consent pages; to restyle those, provide
    your own ``templates/ad.html`` or ``templates/consent.html``.

Wider stimuli
-------------

If a stimulus needs more room than the default content width, widen the surface
for the whole experiment:

.. code-block:: python

    Exp.css.append(":root { --psynet-content-width: 1140px; }")

Prose remains bounded by ``--psynet-measure``, so widening the surface does not
lengthen lines of text.

.. _full-window-scenes:

Full-window scenes
------------------

A game or a 3D scene can fill the window. Two sets of classes lay the page
out, on phones too, and draw the timeline's progress on top of the scene.

With ``psynet-stage`` the scene is the whole page, and short texts lie on it
as pills. This is the page of ``demos/experiments/stag_hunt_live``:

.. code-block:: python

    tags.div(
        tags.canvas(id="hunt-meadow", cls="psynet-stage-scene"),
        tags.div(
            tags.h4(id="hunt-status", cls="psynet-stage-pill"),
            tags.p(id="hunt-time", cls="psynet-stage-pill"),
            cls="psynet-stage-top",
        ),
        tags.ul(id="hunt-scores", cls="psynet-stage-bottom"),
        cls="psynet-stage",
    )

With ``psynet-backdrop`` on the canvas, the scene lies behind the page, and
the question and its controls become a card at the bottom.
``demos/experiments/gibbs_within`` uses it.

Both demos draw with `three.js <https://threejs.org>`_, which PsyNet includes.
A page's JavaScript module can import it, with helpers for the camera,
sunlight, land, trees and figures:

.. code-block:: javascript

    import {THREE, View, addSunlight} from "/static/packages/psynet/scripts/scene-3d.js";

The library is about 720 KB. The module's ``calm`` is true for participants who
prefer reduced motion; the demos then leave out decorative movement.

Color and stimuli
-----------------

The default theme has no saturated color near the stimuli, in light or dark
mode. The exceptions carry a meaning: errors, warnings, recording and the
footer's **Leave** button. If black buttons are too strong next to pale or
low-contrast stimuli, soften the accent:

.. code-block:: python

    Exp.css.append(
        ":root {"
        " --psynet-accent: #55555a; --psynet-accent-rgb: 85, 85, 90;"
        " --psynet-accent-hover: #44444a; --psynet-accent-hover-rgb: 68, 68, 74;"
        " }"
    )

Named colors on trial progress stages (``red``, ``green``, ``blue``)
follow ``--psynet-danger``, ``--psynet-success``, and ``--psynet-info``
rather than the browser's primary colors. Override those tokens the same
way, or pass a hex value to :class:`~psynet.timeline.ProgressStage`.
``white`` is left as CSS white so that a caption stays visible in dark mode.

Dark mode
---------

Setting ``color_mode`` to ``dark`` or ``auto`` in ``config.txt`` switches the
tokens to a dark palette (see :doc:`/reference/configuration`). If you
override tokens and support dark mode, define your overrides for both
schemes. The dark palette sets ``--psynet-accent-solid`` (solid buttons) and
``--psynet-rail-fill`` (the progress rail) to fixed grays instead of deriving
them from the accent, so override those too:

.. code-block:: css

    :root {
        --psynet-accent: #7a4fa3;
        --psynet-accent-rgb: 122, 79, 163;
        --psynet-accent-hover: #623e84;
        --psynet-accent-hover-rgb: 98, 62, 132;
        --psynet-accent-soft: #f1eaf7;
    }
    [data-bs-theme="dark"] {
        --psynet-accent: #b48ad4;
        --psynet-accent-rgb: 180, 138, 212;
        --psynet-accent-hover: #c9a8e2;
        --psynet-accent-hover-rgb: 201, 168, 226;
        --psynet-accent-soft: #33283d;
        --psynet-accent-solid: #7a4fa3;
        --psynet-rail-fill: #8a63b0;
    }

Response options
----------------

:class:`~psynet.modular_page.RadioButtonControl` and
:class:`~psynet.modular_page.CheckboxControl` render each option as a full-width
row with a minimum height of 46px, so the whole row is clickable. The rows sit
in a panel (``.psynet-options``) that grows with them, so a long list scrolls
the page rather than a nested scrollbar inside the control; create such a page
with ``expect_scrolling=True``. The markup is:

.. code-block:: html

    <div class="control-container psynet-options">
        <label class="psynet-option">
            <input type="radio" id="..." name="..." class="response">
            <span class="psynet-option-label">Label</span>
        </label>
    </div>

To restyle options, target ``.psynet-option`` and ``.psynet-option-label``.

:class:`~psynet.modular_page.PushButtonControl` groups choices in
``.push-button-container``. Vertical lists (``arrange_vertically=True``)
stay in a single column. The buttons are outlined, which leaves the solid fill
to the button that moves on; a button on its own is solid. They sit directly on
the content surface with no panel behind them, and the list grows with them in the same way as
``.psynet-options``.

The Next and Reset buttons sit in ``.psynet-actions``.

The selected state is styled with ``:has()``, which is why PsyNet rejects
browsers without ``:has()`` support (see :doc:`/reference/configuration`).

Pages that scroll
-----------------

The footer is part of the document at every window width. On a short page it
rests at the bottom edge of the window; on a long page it follows the content,
so it never covers a response control. The document is the only scroll
container.

A page should fit a typical laptop window (1280×720) unless it is created with
``expect_scrolling=True``. That attribute only affects
:doc:`front-end layout checks </test/frontend>`; participants see the same
page either way.
