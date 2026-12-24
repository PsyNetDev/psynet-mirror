.. _what_its_like:

What's it like to use PsyNet?
=============================

Nowadays coding agents (e.g. ChatGPT, Cursor) make it straightforward to design
and run complex experiments in minutes. Your workflow might look something like
this:

.. rst-class:: study-step

1. Describe what you want
-------------------------

You set up an experiment folder with ``psynet setup``, open it in your
coding agent, and describe the study the way you would brief a
research assistant, for example a study that asks how pleasant 40 chords
sound. You can also hand it a paper that you want to replicate.
The agent asks a couple of questions, such as whether everyone should hear
every chord, then proposes a plan before writing anything.

.. step-animation:: describe

.. rst-class:: study-step

2. Build it
-----------

The agent writes the experiment, runs it, reads the errors and
fixes them. A few minutes later you have a short folder of
ordinary files, and ``experiment.py`` reads from top to bottom
like the plan you agreed. Anything PsyNet doesn't provide, the agent
writes in Python or JavaScript alongside it.

.. step-animation:: build

.. rst-class:: study-step

3. Try it yourself
------------------

One command opens the experiment in your browser, and you take part as
a participant would, on a laptop or a phone. When an instruction reads
badly or a button sits in the wrong place, you tell the agent, and
the change is there when you refresh.

.. step-animation:: try

.. rst-class:: study-step

4. Check it with simulated participants
---------------------------------------

The agent sends a crowd of simulated participants through the
whole experiment and load-tests the server with many participants
arriving at once. The simulated answers form a practice
dataset, so you can write your analysis now. A design simulation
checks that 160 ratings per chord measure each chord's
pleasantness precisely enough. Everything is
collected into an audit, a small website that you read before
signing off (see `examples
<https://psynetdev.gitlab.io/example-audits/>`_).

.. step-animation:: simulate

.. rst-class:: study-step

5. Launch
---------

One command puts the experiment on your server and creates a draft
study on Prolific, which you check and publish.

.. step-animation:: launch

.. rst-class:: study-step

6. Watch it run
---------------

Participants start arriving within minutes. The dashboard shows who is
part-way through, who has finished and what each has been paid. You add
places on Prolific in batches while you watch the first data, or let
PsyNet recruit automatically until every chord has its 160 ratings;
ratings from participants who fail its checks don't count towards them.

.. step-animation:: watch

.. rst-class:: study-step

7. Download the data
--------------------

When the last rating arrives, one command downloads everything, with
a table for each kind of record. You run
the analysis you wrote against the practice data, and take the server
down.

.. step-animation:: analyse
