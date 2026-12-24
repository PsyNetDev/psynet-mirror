===========
Page blocks
===========

The elements of the homepage work on any page of the documentation. They are
Sphinx directives, defined in ``docs/_ext/page_blocks.py``, and follow the light
and dark mode.

Slides
------

``slides`` makes a row of cards that readers swipe through, or move with the
two buttons. Each ``slide`` takes a title and any content.

.. slides::
   :label: Examples of slides

   .. slide:: A demo's screenshot
      :demo: experiments/gibbs_within

      ``:demo:`` takes the path of a demo that has a screenshot in the
      gallery.

   .. slide:: A game
      :game: lake

      ``:game:`` takes the name of a folder in ``docs/_extra/games``.

   .. slide:: A drawing
      :illustration: what_its_like/watch.svg

      ``:illustration:`` takes an SVG file, as the ``illustration``
      directive does.

   .. slide:: Only text
      :eyebrow: Eyebrow

      ``:eyebrow:`` adds a small line above the title. A slide without a
      picture starts with its text.

.. code-block:: rst

   .. slides::
      :label: Examples of slides

      .. slide:: A demo's screenshot
         :demo: experiments/gibbs_within

         Text, with any markup.

      .. slide:: A picture
         :image: /_static/images/running_studies/example.png
         :alt: What the picture shows

         ``:image:`` always needs an ``:alt:``.

``:label:`` names the row for screen readers. Keep each slide to a picture, a
title and a sentence or two. Put anything that every reader needs, such as the
steps of an installation, into the page itself.

Cards in a row
--------------

With ``:row:``, the cards stand side by side on a computer. On a phone they
become slides.

.. slides::
   :row:
   :label: The three main sections of the documentation

   .. slide:: Learn

      What PsyNet does, explained without code, in :doc:`/learn`.

   .. slide:: Build

      How to write an experiment, in :doc:`/build`.

   .. slide:: Run

      How to test, launch and monitor it, in :doc:`/run`.

.. code-block:: rst

   .. slides::
      :row:
      :label: The three main sections of the documentation

      .. slide:: Learn

         What PsyNet does, explained without code, in :doc:`/learn`.

A game in the page
------------------

``game`` shows a picture of one of the :doc:`games </games/index>`. The game
starts in its place when somebody presses *Play*. On a phone it opens as a page of
its own.

.. game:: creature

.. code-block:: rst

   .. game:: creature

A web page in a window
----------------------

``browser-window`` frames a screenshot of a web page. ``:address:`` is the line at
its top, and may be left out.

.. browser-window:: /_static/images/running_studies/recruiters/prolific/auto-recruit-dashboard.png
   :alt: The dashboard page with the controls for recruiting
   :address: PsyNet dashboard

.. code-block:: rst

   .. browser-window:: /_static/images/running_studies/recruiters/prolific/auto-recruit-dashboard.png
      :alt: The dashboard page with the controls for recruiting
      :address: PsyNet dashboard

A moving list
-------------

``moving-list`` lets short names drift past, one name per line. It stops under the
mouse and with its button, and stands still for readers who ask their
computer for less motion.

.. moving-list::
   :label: Experiments built from

   Trials
   Chains
   Groups
   Live games
   Recordings
   Questionnaires
   Rewards

.. code-block:: rst

   .. moving-list::
      :label: Experiments built from

      Trials
      Chains
      Groups

A step of a study
-----------------

``step-animation`` shows one of the animations from the homepage's timeline:
``describe``, ``build``, ``try``, ``simulate``, ``launch``, ``watch`` or
``analyse``. Use each one once per page. When the sections of a page have the
class ``study-step``, a figure walks down the line beside them, as on
:doc:`/introduction/what_its_like`.

.. step-animation:: simulate

.. code-block:: rst

   .. rst-class:: study-step

   Check it with simulated participants
   ------------------------------------

   The agent sends simulated participants through the experiment.

   .. step-animation:: simulate

Buttons
-------

.. button-ref:: /quickstart
   :ref-type: doc
   :color: primary

   Quickstart

.. code-block:: rst

   .. button-ref:: /quickstart
      :ref-type: doc
      :color: primary

      Quickstart
