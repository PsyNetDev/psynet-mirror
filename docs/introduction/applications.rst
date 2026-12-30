.. _applications:

What's PsyNet for?
==================

PsyNet supports a great range of experiments, from simple to complex.

Rating large stimulus sets
--------------------------

Participants rate or compare sounds, images or videos, each seeing a different subset of a stimulus set that can run to thousands of items.

**PsyNet handles:** spreading ratings evenly across stimuli, serving media files, and screening out inattentive participants.

**Docs:** :doc:`/design/trials`

.. example-publications:: rating

.. demo-carousel::

   pipelines/simple_rating
   pipelines/similarity
   experiments/static
   features/dense_color
   features/rapid_ratings_built_in

Adaptive procedures
-------------------

Each trial is chosen based on the participant's earlier answers, for example making a discrimination task harder after correct responses.

**PsyNet handles:** running the adaptive logic on the server between trials, and recording each decision alongside the responses.

**Docs:** :doc:`/design/chains`

.. example-publications:: adaptive

.. demo-carousel::

   experiments/staircase_pitch_discrimination
   features/staircase_on_one_page
   features/trial_cue_adaptive

Sampling with people
--------------------

Participants adjust a slider or choose between two stimuli, and each answer moves a shared chain toward the stimulus that best fits a description, such as "happy" or "beautiful".

**PsyNet handles:** Gibbs sampling and Markov chain Monte Carlo with people, including creating each new stimulus from the chain's current state.

**Docs:** :doc:`/design/chains`

.. example-publications:: sampling

.. demo-carousel::

   experiments/gibbs
   experiments/gibbs_within
   experiments/gibbs_chords
   experiments/gibbs_image
   experiments/gibbs_audio
   experiments/mcmcp

Chains and cultural transmission
--------------------------------

Participants reproduce what the previous participant produced: a story, a melody or a rhythm. Over many generations, the chains reveal the biases people bring to memory and perception.

**PsyNet handles:** assigning participants to chains, creating each new stimulus from the previous response, and keeping every chain's history in the export.

**Docs:** :doc:`/design/chains`

.. example-publications:: chains

.. demo-carousel::

   experiments/chain_trial_maker
   experiments/imitation_chain_video
   experiments/tapping_iterated
   experiments/imitation_chain
   experiments/graph

Recording and production
------------------------

Participants sing, speak or tap into their microphone or camera. The recording is analyzed as soon as it arrives, so the result can drive feedback, scoring or the next stimulus.

**PsyNet handles:** capturing and uploading recordings, running your analysis on the server, and exporting the files with the data.

**Docs:** :doc:`/design/stimuli`

.. example-publications:: recording

.. demo-carousel::

   pipelines/tapping
   experiments/static_audio
   experiments/vertical_processing
   experiments/imitation_chain_video

Create and rate
---------------

Some participants create stimuli, such as recordings or descriptions, and others rate them or pick the best. The winners can seed the next round of creation.

**PsyNet handles:** matching creators with raters, collecting enough ratings per creation, and passing the selected creations on.

**Docs:** :doc:`/code/trials/create_and_rate`

.. example-publications:: create-and-rate

.. demo-carousel::

   experiments/create_and_rate/basic
   experiments/create_and_rate/robot_voice
   experiments/create_and_rate/picnic
   experiments/create_rate_sync

Groups and interaction
----------------------

Participants join the same session and interact in real time, by chatting, playing a game, or waiting for each other before moving on together.

**PsyNet handles:** forming groups as participants arrive, keeping them in step, and passing messages between their browsers.

**Docs:** :doc:`/code/multiplayer/synchronization`

.. demo-carousel::

   experiments/stag_hunt_live
   experiments/microsociety_live
   experiments/shared_canvas_live
   experiments/bargaining_live
   experiments/public_goods_live
   experiments/rock_paper_scissors_live
   experiments/chatroom_simple
   experiments/unity_autoplay

Across languages and countries
------------------------------

Participants take the same experiment in their own language, recruited from many countries at once.

**PsyNet handles:** translating participant-facing text, checking language proficiency, and recruiting through international panels.

**Docs:** :doc:`/code/participants/internationalization`

.. example-publications:: languages

.. demo-carousel::

   experiments/translation
   experiments/language_tests
   experiments/vocabulary_test

When PsyNet isn't the right tool
--------------------------------

- Fixed questionnaires with no adaptive logic are quicker to build in a
  survey platform.
- Tasks that need timing beyond what a web browser offers, such as response
  boxes, EEG triggers or displays timed to the exact screen refresh, are
  better suited to lab software. Ordinary reaction time tasks work well in
  PsyNet: see the flanker demo in :doc:`/demos/index`.
- PsyNet has no visual experiment builder: experiments are written as
  Python code, although a coding agent can write much of that code from a
  description.
