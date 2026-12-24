import re
import warnings
from importlib import resources
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from markupsafe import Markup

from psynet.chatroom import ChatRoom
from psynet.end import (
    RejectedConsentLogic,
    SuccessfulEndLogic,
    UnsuccessfulEndLogic,
)
from psynet.exit import (
    EarlyExitConfirmation,
    ExitContext,
    ExitPath,
    ExitPlan,
    PaymentDecision,
    PaymentState,
)
from psynet.experiment import Experiment
from psynet.modular_page import (
    ModularPage,
    MusicNotationPrompt,
    Prompt,
    PushButtonControl,
    RadioButtonControl,
    SliderControl,
)
from psynet.page import InfoPage, JSPage, SuccessfulEndPage, UnsuccessfulEndPage
from psynet.participant import Participant
from psynet.timeline import (
    AsyncCodeBlock,
    CodeBlock,
    CreditEstimate,
    Elt,
    Event,
    MediaSpec,
    Page,
    PageMaker,
    ProgressStage,
    ReactiveGoTo,
    StartWhile,
    Timeline,
    conditional,
    for_loop,
    join,
    randomize,
    sequence,
    switch,
    while_loop,
)
from psynet.trial.chain import ChainNode, ChainTrial, ChainTrialMaker
from psynet.utils import DuplicateKeyError


def test_conditional_treats_a_truthy_result_as_true():
    true_page, false_page = (
        InfoPage("Yes", time_estimate=1),
        InfoPage("No", time_estimate=1),
    )
    elts = conditional(lambda participant: 4, true_page, false_page)
    go_to = next(elt for elt in elts if isinstance(elt, ReactiveGoTo))
    assert (
        go_to.get_target(
            experiment=None, participant=SimpleNamespace(module_state=None)
        )
        is go_to.targets[True]
    )


def test_switch_with_integer_keys_still_rejects_other_values():
    pages = {n: InfoPage(str(n), time_estimate=1) for n in (0, 1)}
    elts = switch(lambda participant: 2, pages)
    go_to = next(elt for elt in elts if isinstance(elt, ReactiveGoTo))
    with pytest.raises(ValueError, match="not present among the target keys"):
        go_to.get_target(
            experiment=None, participant=SimpleNamespace(module_state=None)
        )


def test_merge_media_spec():
    x = MediaSpec(audio={"stim-0": "stim-0.wav"})
    y = MediaSpec(audio={"stim-1": "stim-1.wav", "stim-2": "stim-2.wav"})
    z = MediaSpec(audio={"stim-1": "stim-1.wav", "stim-2": "stim-2b.wav"})
    q = MediaSpec(audio={"stim-3": "stim-3.wav"})

    with pytest.raises(DuplicateKeyError):
        MediaSpec.merge(x, y, z).data == MediaSpec(
            audio={
                "stim-0": "stim-0.wav",
                "stim-1": "stim-1.wav",
                "stim-2": "stim-2b.wav",
            }
        )

    assert (
        MediaSpec.merge(x, y).data
        == MediaSpec(
            audio={
                "stim-0": "stim-0.wav",
                "stim-1": "stim-1.wav",
                "stim-2": "stim-2.wav",
            }
        ).data
    )

    assert (
        MediaSpec.merge(x, y, q).data
        == MediaSpec(
            audio={
                "stim-0": "stim-0.wav",
                "stim-1": "stim-1.wav",
                "stim-2": "stim-2.wav",
                "stim-3": "stim-3.wav",
            }
        ).data
    )


def test_partial_render_makes_embedded_scripts_inert():
    html = """
    <div id="psynet-timeline-fragment">
      <script src="/static/example.js" data-example="1"></script>
      <script type="application/json">{"example": true}</script>
      <script type="text/html"><div>template</div></script>
      <script type="text/psynet-script">window.deferred = true;</script>
    </div>
    """
    inert_html = Page._make_embedded_scripts_inert(html)

    assert inert_html.count('type="text/psynet-script"') == 2
    assert 'data-example="1"' in inert_html
    assert 'type="application/json"' in inert_html
    assert 'type="text/html"' in inert_html


def test_only_pages_whose_answers_may_be_turned_down_say_so():
    def page(control, **kwargs):
        return ModularPage("q", Prompt("?"), control, time_estimate=1, **kwargs)

    assert not page(PushButtonControl(["a", "b"]))._may_reject_answers()
    assert page(RadioButtonControl(["a", "b"]))._may_reject_answers()
    assert not page(
        RadioButtonControl(["a", "b"], force_selection=False)
    )._may_reject_answers()
    assert not page(
        SliderControl(start_value=0, min_value=0, max_value=1)
    )._may_reject_answers()
    assert page(
        PushButtonControl(["a"]), validate=lambda answer: None
    )._may_reject_answers()

    class WaitingControl(PushButtonControl):
        def check_ready_for_response(self, experiment, participant):
            return None

    assert page(WaitingControl(["a"]))._may_reject_answers()

    class WaitingPage(ModularPage):
        def check_ready_for_response(self, experiment, participant):
            return None

    assert WaitingPage(
        "q", Prompt("?"), PushButtonControl(["a"]), time_estimate=1
    )._may_reject_answers()


def test_only_pages_built_from_declared_components_are_swapped_in():
    class CustomControl(PushButtonControl):
        pass

    def page(control=None, prompt=None, **kwargs):
        control = control or PushButtonControl(["a"])
        return ModularPage(
            "q", prompt or Prompt("?"), control, time_estimate=1, **kwargs
        )

    def because(control=None, **kwargs):
        return page(control, **kwargs)._cannot_be_rendered_early_because()

    assert because() is None
    # Page modules run as usual on a swapped-in page; only a JSPage's module
    # shows the next trials itself.
    music = page(prompt=MusicNotationPrompt("X:1\nK:C\nC"))
    assert music._cannot_be_rendered_early_because() is None
    assert not music._show_in_advance()
    assert because(js_page_modules=["/static/setup.js"]) is None
    task = JSPage("task", "<div id='task'></div>", "/static/task.js", time_estimate=1)
    assert task._cannot_be_rendered_early_because() is None
    assert task._show_in_advance()
    assert not JSPage(
        "task", "<div></div>", "/static/task.js", time_estimate=1, time_limit=5
    )._show_in_advance()

    class TaskPage(JSPage):
        pass

    class SetsUpTask(JSPage):
        def consume(self, experiment, participant):
            super().consume(experiment, participant)

    # A subclass keeps its page for the next trials, but isn't swapped in.
    subclass = TaskPage("task", "<div></div>", "/static/task.js", time_estimate=1)
    assert subclass._module_shows_the_next_trials()
    assert subclass._cannot_be_rendered_early_because() is not None
    assert not SetsUpTask(
        "task", "<div></div>", "/static/task.js", time_estimate=1
    )._show_in_advance()

    class CompletesTask(JSPage):
        def on_complete(self, experiment, participant):
            participant.var.done = True

    assert not CompletesTask(
        "task", "<div></div>", "/static/task.js", time_estimate=1
    )._show_in_advance()
    with pytest.raises(TypeError, match="one module"):
        JSPage("task", "", "/static/task.js", js_page_modules=["/static/b.js"])
    assert because(chatroom=ChatRoom("room")) == (
        "ChatRoom doesn't set can_swap_in_advance"
    )
    assert because(CustomControl(["a"])) == (
        "CustomControl doesn't set can_swap_in_advance"
    )
    assert because(RadioButtonControl(["a"])) is None
    assert because(session_id="game") == "it has a session_id"
    assert because(time_limit=5) == "it has a time limit"


def test_no_back_button_among_a_barriers_waiting_pages():
    pages = [InfoPage(text, time_estimate=1) for text in "ABC"]
    timeline = Timeline(*pages)
    index = timeline.elts["main"].index(pages[1])
    assert timeline._can_go_back("main", index)
    pages[1].links["barrier"] = object()
    assert not timeline._can_go_back("main", index)
    assert not timeline._can_go_back("main", index + 1)


def test_pages_say_why_they_cant_be_left_or_rendered_early():
    class SetsUp(InfoPage):
        can_swap_in_advance = True

        def consume(self, experiment, participant):
            super().consume(experiment, participant)

    info = InfoPage("A", time_estimate=1)
    assert info._cannot_be_left_early_because() is None
    assert info._cannot_be_rendered_early_because() is None
    assert SetsUp("B", time_estimate=1)._cannot_be_rendered_early_because() == (
        "it overrides consume"
    )
    radio = ModularPage("q", Prompt("?"), RadioButtonControl(["a"]), time_estimate=1)
    assert radio._cannot_be_left_early_because() == (
        "the server may turn its answers down (validate or check_ready_for_response)"
    )

    class Completes(InfoPage):
        def on_complete(self, experiment, participant):
            participant.var.done = True

    assert Completes("C", time_estimate=1)._cannot_be_left_early_because() == (
        "it overrides on_complete"
    )

    class Holds(InfoPage):
        is_timeline_hold = True

    assert Holds("D", time_estimate=1)._cannot_be_rendered_early_because() == (
        "it holds the timeline"
    )


def test_layout_key_covers_main_body_and_js_vars():
    def key(body, **js_vars):
        page = Page(time_estimate=1, template_str="", page_config=js_vars)
        return page.layout_key(f'<div id="main-body">{body}</div>', None, None)

    assert key("task", timing=1) == key("task", timing=1)
    assert key("task", timing=1) != key("other task", timing=1)
    assert key("task", timing=1) != key("task", timing=2)
    assert key("task", timing=None) != key("task")

    page = Page(
        time_estimate=1, template_str="", media=MediaSpec(audio={"a": "/1.wav"})
    )
    other = Page(
        time_estimate=1, template_str="", media=MediaSpec(audio={"a": "/2.wav"})
    )
    html = '<div id="main-body">task</div>'
    assert page.layout_key(html, None, None) != other.layout_key(html, None, None)


def test_timeline_template_emits_js_dependencies_as_blocking_head_scripts():
    from psynet import __file__ as psynet_file

    template = (
        Path(psynet_file).parent / "templates" / "timeline-page.html"
    ).read_text()
    assert "{% for src in js_dependencies %}" in template
    assert "data-psynet-load-failed" in template
    # SurveyJS is large; pages that need it declare it via js_dependencies.
    assert "scripts/survey-jquery/" not in template
    # A second jQuery from Dallinger's libs block would drop head-loaded plugins.
    assert "{% block jquery %}{% endblock %}" in template
    head_block = template.split("{% block head %}")[1].split("{% endblock %}")[0]
    assert "scripts/jquery-4.0.0.min.js" in head_block
    assert "psynetHeadJQuery" not in template


def test_automatic_trial_waits_for_page_ready():
    page = InfoPage("Automatic trial")

    triggers = {
        event_id: [trigger["triggering_event"] for trigger in event["is_triggered_by"]]
        for event_id, event in page.events.items()
    }

    assert "pageReady" in page.events
    assert triggers["pageReady"] == []
    assert triggers["trialPrepare"] == ["pageReady"]
    assert triggers["trialStart"] == ["trialPrepare"]


def test_manual_trial_waits_for_request_and_page_ready():
    page = InfoPage("Manual trial", start_trial_automatically=False)

    triggers = [
        trigger["triggering_event"]
        for trigger in page.events["trialPrepare"]["is_triggered_by"]
    ]

    assert triggers == ["trialManualRequest", "pageReady"]
    assert page.events["trialPrepare"]["trigger_condition"] == "all"


@pytest.mark.parametrize(
    "html",
    [
        '<script type="module">export const value = 1;</script>',
        '<script type="module" src="/static/widget.js"></script>',
    ],
)
def test_embedded_module_is_rejected(html):
    with pytest.raises(
        ValueError,
        match=r"(?s)error codes: embedded_module.*upgrade-to-psynet-14",
    ):
        Page._check_embedded_script_contract(html)


def test_partial_render_skips_beautifulsoup_for_fragment_roots(monkeypatch):
    """In-place fragments must not BeautifulSoup the timeline shell unless needed."""
    import psynet.timeline as timeline_mod

    calls = {"n": 0}
    real_init = timeline_mod.BeautifulSoup.__init__

    def tracking_init(self, *args, **kwargs):
        calls["n"] += 1
        return real_init(self, *args, **kwargs)

    monkeypatch.setattr(timeline_mod.BeautifulSoup, "__init__", tracking_init)
    html = """
    <div id="psynet-timeline-fragment">
      <div id="main-body"><p>Hello</p><div>nested</div></div>
      <script>var x = 1;</script>
      <script type="application/json">{"html": "</div>"}</script>
    </div>
    """
    rendered = Page._extract_partial_render(html)
    assert calls["n"] == 0
    assert "main-body" in rendered
    assert "nested" in rendered
    assert 'type="text/psynet-script"' in rendered
    assert '{"html": "</div>"}' in rendered


def test_partial_render_does_not_rewrite_script_tags_inside_json():
    html = """
    <div id="psynet-timeline-fragment">
      <script id="psynet-template-data" type="application/json">{"prompt": "<script src=x>"}</script>
      <script>var x = 1;</script>
    </div>
    """
    rendered = Page._extract_partial_render(html)
    assert '{"prompt": "<script src=x>"}' in rendered
    assert rendered.count('type="text/psynet-script"') == 1
    assert "var x = 1;" in rendered


def test_template_string_for_render_rewrites_timeline_page_parent():
    child = '{% extends "timeline-page.html" %}\n{% block main_body %}Hi{% endblock %}'
    rewritten = Page._template_string_for_render(child, partial_mode=True)
    assert '{% extends "timeline-fragment.html" %}' in rewritten
    assert '{% extends "timeline-page.html" %}' not in rewritten
    assert Page._template_string_for_render(child, partial_mode=False) == child
    custom = "{% extends 'macros.html' %}<p>custom</p>"
    assert Page._template_string_for_render(custom, partial_mode=True) == custom


def test_rewritten_wait_page_compiles_against_the_fragment_parent():
    from importlib import resources

    from jinja2 import Environment, FileSystemLoader

    templates = resources.files("psynet") / "templates"
    env = Environment(loader=FileSystemLoader(str(templates)), autoescape=True)
    env.get_template("timeline-fragment.html")
    source = (templates / "wait-page.html").read_text(encoding="utf-8")
    rewritten = Page._template_string_for_render(source, partial_mode=True)
    assert '{% extends "timeline-fragment.html" %}' in rewritten
    env.from_string(rewritten)


def test_spa_markup_skips_beautifulsoup_without_html_tags(monkeypatch):
    import psynet.timeline as timeline_mod

    calls = {"n": 0}
    real_init = timeline_mod.BeautifulSoup.__init__

    def tracking_init(self, *args, **kwargs):
        calls["n"] += 1
        return real_init(self, *args, **kwargs)

    monkeypatch.setattr(timeline_mod.BeautifulSoup, "__init__", tracking_init)
    codes = Page._collect_spa_markup_contract_codes(
        '<p><span style="font-weight: bold;">Hello</span></p>'
    )
    assert calls["n"] == 0
    assert codes == []


def test_spa_markup_still_parses_style_tags(monkeypatch):
    import psynet.timeline as timeline_mod

    calls = {"n": 0}
    real_init = timeline_mod.BeautifulSoup.__init__

    def tracking_init(self, *args, **kwargs):
        calls["n"] += 1
        return real_init(self, *args, **kwargs)

    monkeypatch.setattr(timeline_mod.BeautifulSoup, "__init__", tracking_init)
    codes = Page._collect_spa_markup_contract_codes(
        "<p>Hello</p><style>.x { color: red; }</style>"
    )
    assert calls["n"] == 1
    assert "style_tag" in codes


def test_embedded_script_contract_skips_parsing_pages_without_modules(monkeypatch):
    """Full-page render must not BeautifulSoup the timeline shell unless needed."""
    import psynet.timeline as timeline_mod

    calls = {"n": 0}
    real_init = timeline_mod.BeautifulSoup.__init__

    def tracking_init(self, *args, **kwargs):
        calls["n"] += 1
        return real_init(self, *args, **kwargs)

    monkeypatch.setattr(timeline_mod.BeautifulSoup, "__init__", tracking_init)
    Page._check_embedded_script_contract(
        "<script>var x = 1;</script><script type='text/javascript'>ok()</script>"
    )
    assert calls["n"] == 0


def test_partial_body_extraction_uses_named_fragment_wrapper():
    html = """
    <html>
      <head>
        <style>.global-template-style { color: rgb(1, 2, 3); }</style>
        <style data-psynet-fragment-style="true">.page-api-style { color: rgb(4, 5, 6); }</style>
        <link rel="stylesheet" href="/static/global-template.css">
        <link rel="stylesheet" href="/static/page-api.css" data-psynet-fragment-stylesheet="true">
      </head>
      <body>
        <template><div>outside fragment</div></template>
        <div id="psynet-timeline-fragment">
          <div id="timeline-header"></div>
          <div id="main-body">
            <template><div>inside fragment</div></template>
            <div id="psynet-fragment-assets">
              <div id="psynet-page-css-links">
                <link rel="stylesheet" href="/static/page-api.css">
              </div>
              <div id="psynet-page-css">
                <style>.page-api-style { color: rgb(4, 5, 6); }</style>
              </div>
            </div>
          </div>
          <nav id="footer"></nav>
          <script id="psynet-template-data" type="application/json">{}</script>
        </div>
        <div id="spinner"></div>
      </body>
    </html>
    """

    fragment = Page._extract_partial_body(html)

    assert "timeline-header" in fragment
    assert "inside fragment" in fragment
    assert "psynet-template-data" in fragment
    assert ".page-api-style" in fragment
    assert "/static/page-api.css" in fragment
    assert fragment.count(".page-api-style") == 1
    assert fragment.count("/static/page-api.css") == 1
    assert ".global-template-style" not in fragment
    assert "/static/global-template.css" not in fragment
    assert "outside fragment" not in fragment
    assert "spinner" not in fragment


def test_timeline_fragment_ignores_commented_div_close():
    """A commented-out ``</div>`` must not truncate the in-place fragment."""
    html = """
    <div id="psynet-timeline-fragment">
      <div id="main-body">
        <!-- </div> -->
        <p id="after-comment">still inside</p>
      </div>
    </div>
    """
    inner = Page._timeline_fragment_inner_html(html)
    assert inner is not None
    assert "still inside" in inner
    fragment = Page._extract_partial_body(html)
    assert "after-comment" in fragment
    assert "still inside" in fragment


def test_partial_body_extraction_requires_named_fragment_wrapper():
    with pytest.raises(ValueError, match="could not find fragment root"):
        Page._extract_partial_body("<div id='main-body'></div>")


def test_prepared_partial_fragment_rendering_does_not_repeat_pre_render():
    # /response runs pre_render() before committing its write phase. The
    # read-only render helper must not execute author preparation twice.
    calls = []
    page = MagicMock(upcoming_pages=None)
    page._upcoming_pages_payload.return_value = None
    page._previous_page_payload.return_value = None
    page.layout_key.return_value = "key"
    page._cannot_be_rendered_early_because.return_value = None
    page.pre_render.side_effect = lambda: calls.append("pre_render")
    page.render.side_effect = lambda *args, **kwargs: calls.append("render") or "<html>"
    participant = SimpleNamespace(page_uuid="uuid-123")
    experiment = MagicMock()
    experiment.prepare_voluntary_exit_plan.side_effect = lambda *args: calls.append(
        "prepare_exit"
    )

    payload = Experiment._render_prepared_partial_timeline_payload(
        page, experiment=experiment, participant=participant
    )

    assert calls == ["render"]
    experiment.prepare_voluntary_exit_plan.assert_not_called()
    assert payload == {"html": "<html>", "page_uuid": "uuid-123", "layout_key": "key"}


def test_same_session_page_payload_uses_pre_render_contents():
    page = SimpleNamespace(contents="before")
    page.pre_render = lambda: setattr(page, "contents", "after")
    page.early_exit_available = lambda experiment, participant: False
    page.__json__ = lambda participant: {"contents": page.contents}
    payload = {"submission": "approved", "page": {"contents": "before"}}
    participant = SimpleNamespace(page_uuid="uuid-after")

    page_uuid = Experiment._prepare_approved_inplace_page(
        MagicMock(), participant, page, payload
    )

    assert page_uuid == "uuid-after"
    assert payload["page"]["contents"] == "after"


def test_advance_past_ready_holds_skips_a_cleared_hold():
    hold = MagicMock()
    hold.is_timeline_hold = True
    hold.prepare_resume_if_ready.return_value = True
    hold.time_estimate = 1.5
    nxt = MagicMock()
    nxt.is_timeline_hold = False
    experiment = Experiment.__new__(Experiment)
    experiment.timeline = MagicMock()
    experiment.timeline.get_current_elt.return_value = nxt
    participant = SimpleNamespace()
    participant.inc_progress = MagicMock()

    page = experiment._advance_past_ready_holds(participant, hold)

    assert page is nxt
    hold.account_wait.assert_called_once_with(participant, settle=True)
    participant.inc_progress.assert_called_once_with(1.5)
    experiment.timeline.advance_page.assert_called_once_with(experiment, participant)


def test_advance_past_ready_holds_clears_catchup_mark_if_advance_raises():
    """A skip that raises must not leave silent=True for later holds."""
    from psynet.timeline_hold import _consume_next_hold_catchup

    hold = MagicMock()
    hold.is_timeline_hold = True
    hold.prepare_resume_if_ready.return_value = True
    hold.time_estimate = 1
    experiment = Experiment.__new__(Experiment)
    experiment.timeline = MagicMock()
    experiment.timeline.advance_page.side_effect = RuntimeError("boom")
    participant = SimpleNamespace()
    participant.inc_progress = MagicMock()

    with pytest.raises(RuntimeError, match="boom"):
        experiment._advance_past_ready_holds(participant, hold)

    assert _consume_next_hold_catchup() is False


def test_finalize_barrier_arrivals_stops_after_max_passes(monkeypatch):
    """A timeline that mints a new visit each skip must not occupy a worker."""
    participant = SimpleNamespace(id=1)
    hold = SimpleNamespace(is_timeline_hold=True)

    monkeypatch.setattr("psynet.sync._MAX_BARRIER_WALK_PASSES", 3)
    monkeypatch.setattr(
        "psynet.experiment._set_transaction_lock_timeout", lambda seconds: None
    )
    monkeypatch.setattr(
        Experiment, "_run_queued_barrier_checks", classmethod(lambda *a, **k: True)
    )
    monkeypatch.setattr(
        Experiment,
        "_relock_arriver_after_barrier_check",
        classmethod(lambda *a, **k: (participant, hold)),
    )
    monkeypatch.setattr(
        Experiment,
        "_next_stacked_barrier_checks",
        staticmethod(lambda *a, **k: ["next-id"]),
    )
    monkeypatch.setattr(
        "psynet.sync._pending_checks_should_wait_for_claim", lambda ids: False
    )

    with pytest.raises(RuntimeError, match="did not settle"):
        Experiment._finalize_barrier_arrivals(
            experiment=SimpleNamespace(),
            participant_id=1,
            checks=["first-id"],
            result=SimpleNamespace(page=None, payload={}),
        )


def test_finalize_barrier_arrivals_settles_on_the_last_allowed_pass(monkeypatch):
    """Emptying the queue on the cap pass must not raise."""
    participant = SimpleNamespace(id=1)
    hold = SimpleNamespace(is_timeline_hold=True)
    n = {"i": 0}

    def _next(*_a, **_k):
        n["i"] += 1
        return [] if n["i"] >= 3 else ["next-id"]

    monkeypatch.setattr("psynet.sync._MAX_BARRIER_WALK_PASSES", 3)
    monkeypatch.setattr(
        "psynet.experiment._set_transaction_lock_timeout", lambda seconds: None
    )
    monkeypatch.setattr(
        Experiment, "_run_queued_barrier_checks", classmethod(lambda *a, **k: True)
    )
    monkeypatch.setattr(
        Experiment,
        "_relock_arriver_after_barrier_check",
        classmethod(lambda *a, **k: (participant, hold)),
    )
    monkeypatch.setattr(Experiment, "_next_stacked_barrier_checks", staticmethod(_next))
    monkeypatch.setattr(
        "psynet.sync._pending_checks_should_wait_for_claim", lambda ids: False
    )

    Experiment._finalize_barrier_arrivals(
        experiment=SimpleNamespace(),
        participant_id=1,
        checks=["first-id"],
        result=SimpleNamespace(page=None, payload={}),
    )
    assert n["i"] == 3


def test_barrier_walk_budget_observes_once_after_the_last_work_unit(monkeypatch):
    """The shared cap is N work units plus one terminal observation."""
    from psynet.sync import _barrier_walk_budget

    monkeypatch.setattr("psynet.sync._MAX_BARRIER_WALK_PASSES", 3)
    assert list(_barrier_walk_budget()) == [True, True, True, False]


def test_check_barriers_stops_after_max_passes(monkeypatch):
    """A sweep that mints a new visit each pass must not occupy the poller."""
    from psynet.sync import check_barriers

    n = {"i": 0}

    def _waiting():
        n["i"] += 1
        return {f"inst-{n['i']}": (None, None)}

    monkeypatch.setattr("psynet.sync._MAX_BARRIER_WALK_PASSES", 3)
    monkeypatch.setattr("psynet.sync._waiting_barrier_instance_ids", _waiting)
    monkeypatch.setattr("psynet.sync._process_barrier_instance", lambda *a, **k: False)
    monkeypatch.setattr("psynet.sync._time_out_overdue_waiters", lambda *a: None)
    monkeypatch.setattr("psynet.sync._finish_dissolving_groups", lambda: None)

    with pytest.raises(RuntimeError, match="poller sweep did not settle"):
        check_barriers()

    assert n["i"] == 4


def test_check_barriers_settles_on_the_last_allowed_pass(monkeypatch):
    """A sweep that empties on the cap pass must not raise."""
    from psynet.sync import check_barriers

    n = {"i": 0}

    def _waiting():
        n["i"] += 1
        if n["i"] <= 3:
            return {f"inst-{n['i']}": (None, None)}
        return {}

    monkeypatch.setattr("psynet.sync._MAX_BARRIER_WALK_PASSES", 3)
    monkeypatch.setattr("psynet.sync._waiting_barrier_instance_ids", _waiting)
    monkeypatch.setattr("psynet.sync._process_barrier_instance", lambda *a, **k: False)
    monkeypatch.setattr("psynet.sync._time_out_overdue_waiters", lambda *a: None)
    monkeypatch.setattr("psynet.sync._finish_dissolving_groups", lambda: None)
    monkeypatch.setattr("psynet.sync._report_divergences", lambda: None)

    check_barriers()
    assert n["i"] == 4


def test_timeline_hold_payload_warns_when_the_record_is_missing(caplog):
    """A hold page without a durable record must not fail silently."""
    from psynet.timeline_hold import _TimelineHoldPage

    page = _TimelineHoldPage(
        hold_id="barrier:missing",
        expected_wait=1,
        max_wait_time=None,
        fix_time_credit=False,
        check_interval=2,
    )
    page.get_hold_record = lambda _participant: None
    participant = SimpleNamespace(id=7, page_uuid="gone")

    with caplog.at_level("WARNING"):
        assert page.timeline_hold_payload(participant) is None
    assert "no durable record" in caplog.text
    assert "barrier:missing" in caplog.text


def test_advance_past_ready_holds_returns_a_waiting_hold_without_rereading():
    """Consecutive holds can share a hold_id, so the walk must not compare ids."""
    hold = MagicMock()
    hold.is_timeline_hold = True
    hold.hold_id = "wait_while"
    hold.prepare_resume_if_ready.return_value = False
    experiment = Experiment.__new__(Experiment)
    experiment.timeline = MagicMock()
    participant = SimpleNamespace()

    page = experiment._advance_past_ready_holds(participant, hold)

    assert page is hold
    experiment.timeline.get_current_elt.assert_not_called()
    hold.account_wait.assert_not_called()
    experiment.timeline.advance_page.assert_not_called()


def test_advance_past_ready_holds_stops_after_max_skip_steps():
    """A cursor that never settles must not loop until the hold times out."""
    n = {"i": 0}

    def _new_hold(*_args, **_kwargs):
        n["i"] += 1
        hold = MagicMock()
        hold.is_timeline_hold = True
        hold.hold_id = f"barrier:{n['i']}"
        hold.prepare_resume_if_ready.return_value = True
        hold.time_estimate = 1
        return hold

    from psynet.sync import _MAX_BARRIER_WALK_PASSES

    experiment = Experiment.__new__(Experiment)
    experiment.timeline = MagicMock()
    experiment.timeline.get_current_elt.side_effect = _new_hold
    participant = SimpleNamespace(inc_progress=MagicMock())

    with pytest.raises(RuntimeError, match="did not settle"):
        experiment._advance_past_ready_holds(participant, _new_hold())

    assert experiment.timeline.advance_page.call_count == _MAX_BARRIER_WALK_PASSES


def test_advance_past_ready_holds_settles_on_the_last_allowed_skip(monkeypatch):
    """Skipping exactly the cap number of ready holds must return the landing page."""
    monkeypatch.setattr("psynet.sync._MAX_BARRIER_WALK_PASSES", 3)
    landing = MagicMock()
    landing.is_timeline_hold = False
    n = {"i": 0}

    def _next_page(*_args, **_kwargs):
        n["i"] += 1
        if n["i"] < 3:
            hold = MagicMock()
            hold.is_timeline_hold = True
            hold.prepare_resume_if_ready.return_value = True
            hold.time_estimate = 1
            return hold
        return landing

    first = MagicMock()
    first.is_timeline_hold = True
    first.prepare_resume_if_ready.return_value = True
    first.time_estimate = 1
    experiment = Experiment.__new__(Experiment)
    experiment.timeline = MagicMock()
    experiment.timeline.get_current_elt.side_effect = _next_page
    participant = SimpleNamespace(inc_progress=MagicMock())

    page = experiment._advance_past_ready_holds(participant, first)

    assert page is landing
    assert experiment.timeline.advance_page.call_count == 3


def test_advance_past_ready_holds_settles_on_a_wait_after_the_last_skip(monkeypatch):
    """Landing on a still-waiting hold after the last skip must not raise."""
    monkeypatch.setattr("psynet.sync._MAX_BARRIER_WALK_PASSES", 3)
    waiting = MagicMock()
    waiting.is_timeline_hold = True
    waiting.hold_id = "barrier:catchup"
    waiting.prepare_resume_if_ready.return_value = False
    n = {"i": 0}

    def _next_page(*_args, **_kwargs):
        n["i"] += 1
        if n["i"] < 3:
            hold = MagicMock()
            hold.is_timeline_hold = True
            hold.prepare_resume_if_ready.return_value = True
            hold.time_estimate = 1
            return hold
        return waiting

    first = MagicMock()
    first.is_timeline_hold = True
    first.prepare_resume_if_ready.return_value = True
    first.time_estimate = 1
    experiment = Experiment.__new__(Experiment)
    experiment.timeline = MagicMock()
    experiment.timeline.get_current_elt.side_effect = _next_page
    participant = SimpleNamespace(inc_progress=MagicMock())

    page = experiment._advance_past_ready_holds(participant, first)

    assert page is waiting
    assert experiment.timeline.advance_page.call_count == 3


def test_finalize_pending_hold_without_checks_relocks_the_participant(monkeypatch):
    """A ready hold on GET /timeline must not advance without FOR UPDATE."""
    participant = SimpleNamespace(id=42)
    hold = SimpleNamespace(
        is_timeline_hold=True,
        is_ready_to_resume=lambda *_args: True,
        prepare_resume_if_ready=lambda *_args: True,
        pre_render=lambda: None,
        waiting_screen_page=lambda _participant: None,
        early_exit_available=lambda *_args: False,
    )
    query = MagicMock()
    query.with_for_update.return_value.populate_existing.return_value.get.return_value = participant
    experiment = Experiment.__new__(Experiment)
    experiment._participant_request_query = MagicMock(return_value=query)
    experiment.timeline = MagicMock()
    experiment.timeline.get_current_elt.return_value = hold
    experiment._advance_past_ready_holds = MagicMock(return_value=hold)
    monkeypatch.setattr("psynet.sync._take_pending_barrier_checks", lambda: [])
    monkeypatch.setattr(
        "psynet.experiment._set_transaction_lock_timeout",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        "psynet.experiment.get_config",
        lambda: SimpleNamespace(get=lambda _key: 5),
    )
    monkeypatch.setattr("psynet.experiment.db.session.commit", lambda: None)
    query.get.return_value = participant

    def boom(*_args, **_kwargs):
        raise AssertionError("unreleased holds must not re-run barrier checks")

    monkeypatch.setattr(Experiment, "_finalize_barrier_arrivals", boom)

    returned_participant, returned_page = (
        Experiment._finalize_pending_timeline_barriers(experiment, participant, hold)
    )

    query.with_for_update.assert_called_once_with(of=Participant, nowait=False)
    experiment._advance_past_ready_holds.assert_called_once_with(participant, hold)
    assert returned_participant is participant
    assert returned_page is hold


def test_finalize_pending_ready_hold_does_not_prepare_before_relock(monkeypatch):
    """Timeout side effects must not run until GET /timeline holds FOR UPDATE."""
    order = []
    hold = SimpleNamespace(
        is_timeline_hold=True,
        is_ready_to_resume=lambda *_args: order.append("ready") or True,
        prepare_resume_if_ready=lambda *_args: (
            order.append("prepare")
            or (_ for _ in ()).throw(
                AssertionError("prepare_resume_if_ready must wait for FOR UPDATE")
            )
        ),
        pre_render=lambda: None,
        waiting_screen_page=lambda _participant: None,
        early_exit_available=lambda *_args: False,
    )
    participant = SimpleNamespace(id=42)
    query = MagicMock()

    def _for_update(**_kwargs):
        order.append("lock")
        return query.with_for_update.return_value

    query.with_for_update.side_effect = _for_update
    query.with_for_update.return_value.populate_existing.return_value.get.return_value = participant
    experiment = Experiment.__new__(Experiment)
    experiment._participant_request_query = MagicMock(return_value=query)
    experiment.timeline = MagicMock()
    experiment.timeline.get_current_elt.return_value = hold
    experiment._advance_past_ready_holds = MagicMock(
        side_effect=lambda *_args: order.append("advance") or hold
    )
    monkeypatch.setattr("psynet.sync._take_pending_barrier_checks", lambda: [])
    monkeypatch.setattr(
        "psynet.experiment._set_transaction_lock_timeout",
        lambda *_args: order.append("timeout"),
    )
    monkeypatch.setattr(
        "psynet.experiment.get_config",
        lambda: SimpleNamespace(get=lambda _key: 5),
    )
    hold.pre_render = lambda: order.append("prepare")
    monkeypatch.setattr(
        "psynet.experiment.db.session.commit", lambda: order.append("commit")
    )
    query.get.return_value = participant

    Experiment._finalize_pending_timeline_barriers(experiment, participant, hold)

    assert order == [
        "ready",
        "timeout",
        "lock",
        "advance",
        "commit",
        "timeout",
        "prepare",
    ]
    query.with_for_update.assert_called_once_with(of=Participant, nowait=False)


def test_finalize_pending_skips_relock_when_the_page_is_not_a_hold(monkeypatch):
    """A GET /timeline page that is not a hold must not take the fallback lock."""
    page = SimpleNamespace(is_timeline_hold=False)
    experiment = Experiment.__new__(Experiment)
    experiment._participant_request_query = MagicMock()
    monkeypatch.setattr("psynet.sync._take_pending_barrier_checks", lambda: [])

    returned_participant, returned_page = (
        Experiment._finalize_pending_timeline_barriers(
            experiment, SimpleNamespace(id=1), page
        )
    )

    experiment._participant_request_query.assert_not_called()
    assert returned_page is page
    assert returned_participant.id == 1


def test_finalize_pending_unreleased_hold_rechecks_without_relock(monkeypatch):
    """Dropped last-arrival checks may rerun, but not while this waiter holds FOR UPDATE."""
    hold = SimpleNamespace(
        is_timeline_hold=True,
        is_ready_to_resume=lambda *_args: False,
        prepare_resume_if_ready=lambda *_args: False,
        barrier_id="main",
        pre_render=lambda: None,
        waiting_screen_page=lambda _participant: None,
        early_exit_available=lambda *_args: False,
    )
    participant = SimpleNamespace(id=1)
    experiment = Experiment.__new__(Experiment)
    experiment.timeline = MagicMock()
    experiment.timeline.get_current_elt.return_value = hold
    experiment._participant_request_query = MagicMock()
    monkeypatch.setattr("psynet.sync._take_pending_barrier_checks", lambda: [])
    monkeypatch.setattr(
        "psynet.sync._hold_instance_id_for_page", lambda *_args: "instance-1"
    )
    monkeypatch.setattr(
        "psynet.experiment._set_transaction_lock_timeout",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        "psynet.experiment.get_config",
        lambda: SimpleNamespace(get=lambda _key: 5),
    )
    captured = {}

    def fake_finalize(cls, _experiment, participant_id, checks, result, **_kwargs):
        captured["checks"] = checks
        captured["participant_id"] = participant_id
        result.page = hold
        return participant

    monkeypatch.setattr(
        Experiment, "_finalize_barrier_arrivals", classmethod(fake_finalize)
    )

    returned_participant, returned_page = (
        Experiment._finalize_pending_timeline_barriers(experiment, participant, hold)
    )

    experiment._participant_request_query.assert_not_called()
    assert captured["checks"] == ["instance-1"]
    assert captured["participant_id"] == 1
    assert returned_page is hold
    assert returned_participant is participant


def test_finalize_pending_hold_without_is_ready_does_not_prepare(monkeypatch):
    """GET must not run timeout/fail before lock when is_ready_to_resume is missing."""
    prepared = []
    hold = SimpleNamespace(
        is_timeline_hold=True,
        prepare_resume_if_ready=lambda *_args: prepared.append("prepare") or True,
        barrier_id="main",
        pre_render=lambda: None,
        waiting_screen_page=lambda _participant: None,
        early_exit_available=lambda *_args: False,
    )
    participant = SimpleNamespace(id=1)
    experiment = Experiment.__new__(Experiment)
    experiment.timeline = MagicMock()
    experiment.timeline.get_current_elt.return_value = hold
    experiment._participant_request_query = MagicMock()
    monkeypatch.setattr("psynet.sync._take_pending_barrier_checks", lambda: [])
    monkeypatch.setattr(
        "psynet.sync._hold_instance_id_for_page", lambda *_args: "instance-1"
    )
    monkeypatch.setattr(
        "psynet.experiment._set_transaction_lock_timeout",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        "psynet.experiment.get_config",
        lambda: SimpleNamespace(get=lambda _key: 5),
    )
    captured = {}

    def fake_finalize(cls, _experiment, participant_id, checks, result, **_kwargs):
        captured["checks"] = checks
        result.page = hold
        return participant

    monkeypatch.setattr(
        Experiment, "_finalize_barrier_arrivals", classmethod(fake_finalize)
    )

    Experiment._finalize_pending_timeline_barriers(experiment, participant, hold)

    assert prepared == []
    experiment._participant_request_query.assert_not_called()
    assert captured["checks"] == ["instance-1"]


def test_finalize_pending_prepares_the_page_after_skipping_a_ready_hold(monkeypatch):
    """GET /timeline must pre_render the page that will be shown after a skip."""
    participant = SimpleNamespace(id=42)
    nxt = SimpleNamespace(
        is_timeline_hold=False,
        pre_render=MagicMock(),
        early_exit_available=lambda *_args: False,
    )
    hold = SimpleNamespace(
        is_timeline_hold=True,
        is_ready_to_resume=lambda *_args: True,
        prepare_resume_if_ready=lambda *_args: True,
    )
    query = MagicMock()
    query.with_for_update.return_value.populate_existing.return_value.get.return_value = participant
    query.get.return_value = participant
    experiment = Experiment.__new__(Experiment)
    experiment._participant_request_query = MagicMock(return_value=query)
    experiment.timeline = MagicMock()
    experiment.timeline.get_current_elt.side_effect = [hold, hold, nxt]
    experiment._advance_past_ready_holds = MagicMock(return_value=nxt)
    monkeypatch.setattr("psynet.sync._take_pending_barrier_checks", lambda: [])
    monkeypatch.setattr(
        "psynet.experiment._set_transaction_lock_timeout",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        "psynet.experiment.get_config",
        lambda: SimpleNamespace(get=lambda _key: 5),
    )
    order = []
    nxt.pre_render = MagicMock(side_effect=lambda: order.append("prepare"))
    monkeypatch.setattr(
        "psynet.experiment.db.session.commit", lambda: order.append("commit")
    )
    monkeypatch.setattr(
        "psynet.experiment._set_transaction_lock_timeout",
        lambda *_args: order.append("timeout"),
    )

    returned_participant, returned_page = (
        Experiment._finalize_pending_timeline_barriers(experiment, participant, hold)
    )

    nxt.pre_render.assert_called_once()
    assert order == ["timeout", "commit", "timeout", "prepare"]
    assert returned_page is nxt
    assert returned_participant is participant


def test_finalize_pending_stale_hold_uses_the_live_cursor(monkeypatch):
    """GET /timeline must not resume a hold after a partner already advanced it."""
    nxt = SimpleNamespace(
        is_timeline_hold=False,
        pre_render=MagicMock(),
        early_exit_available=lambda *_args: False,
    )
    hold = SimpleNamespace(
        is_timeline_hold=True,
        prepare_resume_if_ready=lambda *_args: (_ for _ in ()).throw(
            AssertionError("stale hold must not be rechecked")
        ),
    )
    participant = SimpleNamespace(id=1)
    experiment = Experiment.__new__(Experiment)
    experiment.timeline = MagicMock()
    experiment.timeline.get_current_elt.return_value = nxt
    experiment._participant_request_query = MagicMock()
    timeouts = []
    monkeypatch.setattr("psynet.sync._take_pending_barrier_checks", lambda: [])
    monkeypatch.setattr(
        "psynet.experiment._set_transaction_lock_timeout",
        lambda *_args: timeouts.append("timeout"),
    )
    monkeypatch.setattr(
        "psynet.experiment.get_config",
        lambda: SimpleNamespace(get=lambda _key: 5),
    )

    returned_participant, returned_page = (
        Experiment._finalize_pending_timeline_barriers(experiment, participant, hold)
    )

    experiment._participant_request_query.assert_not_called()
    nxt.pre_render.assert_called_once()
    assert timeouts == ["timeout"]
    assert returned_page is nxt
    assert returned_participant is participant


def test_finalize_pending_ready_hold_commits_before_arrival_checks(monkeypatch):
    """Skipping a ready hold must drop FOR UPDATE before stacked last-arrival checks."""
    take_calls = []

    def take():
        take_calls.append(1)
        return [] if len(take_calls) == 1 else ["instance-1"]

    commits = []
    nxt = SimpleNamespace(
        is_timeline_hold=False,
        pre_render=MagicMock(),
        early_exit_available=lambda *_args: False,
    )
    hold = SimpleNamespace(
        is_timeline_hold=True,
        is_ready_to_resume=lambda *_args: True,
        prepare_resume_if_ready=lambda *_args: True,
    )
    participant = SimpleNamespace(id=42)
    query = MagicMock()
    query.with_for_update.return_value.populate_existing.return_value.get.return_value = participant
    query.get.return_value = participant
    experiment = Experiment.__new__(Experiment)
    experiment._participant_request_query = MagicMock(return_value=query)
    experiment.timeline = MagicMock()
    experiment.timeline.get_current_elt.side_effect = [hold, hold, nxt]
    experiment._advance_past_ready_holds = MagicMock(return_value=nxt)
    monkeypatch.setattr("psynet.sync._take_pending_barrier_checks", take)
    timeouts = []
    monkeypatch.setattr(
        "psynet.experiment._set_transaction_lock_timeout",
        lambda *_args: timeouts.append("timeout"),
    )
    monkeypatch.setattr(
        "psynet.experiment.get_config",
        lambda: SimpleNamespace(get=lambda _key: 5),
    )
    monkeypatch.setattr(
        "psynet.experiment.db.session.commit", lambda: commits.append("commit")
    )
    captured = {}

    def fake_finalize(cls, _experiment, participant_id, checks, result, **_kwargs):
        captured["checks"] = list(checks)
        captured["commits_before"] = list(commits)
        captured["timeouts_before"] = list(timeouts)
        captured["pre_render_before"] = nxt.pre_render.call_count
        result.page = nxt
        return participant

    monkeypatch.setattr(
        Experiment, "_finalize_barrier_arrivals", classmethod(fake_finalize)
    )

    Experiment._finalize_pending_timeline_barriers(experiment, participant, hold)

    query.with_for_update.assert_called_once_with(of=Participant, nowait=False)
    assert captured["checks"] == ["instance-1"]
    assert captured["commits_before"] == ["commit"]
    assert captured["pre_render_before"] == 0
    nxt.pre_render.assert_called_once()
    assert timeouts[-1] == "timeout"
    assert len(timeouts) > len(captured["timeouts_before"])


def test_process_response_unready_hold_resume_does_not_lock_or_recheck(monkeypatch):
    """A still-waiting overlay check must not take FOR UPDATE or settle the hold."""
    from flask import Flask

    hold = MagicMock()
    hold.is_timeline_hold = True
    hold.is_ready_to_resume.return_value = False
    hold.participant_timed_out.return_value = False
    hold.time_estimate = 1.5
    participant = SimpleNamespace(
        id=1,
        page_uuid="hold-uuid",
        client_ip_address=None,
        current_trial=None,
        pending_redirect=None,
        failed=False,
    )
    query = MagicMock()
    query.populate_existing.return_value.get.return_value = participant
    experiment = Experiment.__new__(Experiment)
    experiment._participant_request_query = MagicMock(return_value=query)
    experiment.timeline = MagicMock()
    experiment.timeline.get_current_elt.return_value = hold
    experiment._advance_past_ready_holds = MagicMock()
    experiment._approved_payload = lambda _participant, page: {
        "submission": "approved",
        "page": page,
    }
    monkeypatch.setattr(
        Experiment,
        "_skipped_error_recovery_should_render_error_page",
        classmethod(lambda *_args, **_kwargs: False),
    )

    with Flask(__name__).test_request_context("/response"):
        result = experiment.process_response(
            1,
            None,
            {},
            {},
            "hold-uuid",
            "127.0.0.1",
            timeline_hold_resume=True,
        )

    query.with_for_update.assert_not_called()
    hold.is_ready_to_resume.assert_called_once_with(experiment, participant)
    hold.prepare_resume_if_ready.assert_not_called()
    hold.account_wait.assert_not_called()
    experiment._advance_past_ready_holds.assert_not_called()
    assert participant.client_ip_address is None
    assert result.page is hold
    assert result.skip_write is True


def test_process_response_ready_hold_resume_locks_with_nowait(monkeypatch):
    """A hold that can resume must still take ``FOR UPDATE NOWAIT`` and settle."""
    from flask import Flask

    monkeypatch.setattr(
        "psynet.media_upload._expire_participant_recordings", lambda _id: None
    )

    hold = MagicMock()
    hold.is_timeline_hold = True
    hold.is_ready_to_resume.return_value = True
    hold.participant_timed_out.return_value = False
    hold.prepare_resume_if_ready.return_value = True
    hold.time_estimate = 1.5
    next_page = MagicMock()
    next_page.is_timeline_hold = False
    participant = SimpleNamespace(
        id=1,
        page_uuid="hold-uuid",
        client_ip_address=None,
        current_trial=None,
        inc_progress=MagicMock(),
        pending_redirect=None,
        failed=False,
    )
    query = MagicMock()
    query.populate_existing.return_value.get.return_value = participant
    query.with_for_update.return_value.populate_existing.return_value.get.return_value = participant
    experiment = Experiment.__new__(Experiment)
    experiment._participant_request_query = MagicMock(return_value=query)
    experiment.timeline = MagicMock()
    experiment.timeline.get_current_elt.return_value = hold
    experiment._advance_past_ready_holds = MagicMock(return_value=next_page)
    experiment._approved_payload = lambda _participant, page: {
        "submission": "approved",
        "page": page,
    }
    monkeypatch.setattr(
        Experiment,
        "_skipped_error_recovery_should_render_error_page",
        classmethod(lambda *_args, **_kwargs: False),
    )

    with Flask(__name__).test_request_context("/response"):
        result = experiment.process_response(
            1,
            None,
            {},
            {},
            "hold-uuid",
            "127.0.0.1",
            timeline_hold_resume=True,
        )

    query.with_for_update.assert_called_once_with(of=Participant, nowait=True)
    hold.prepare_resume_if_ready.assert_called_once_with(experiment, participant)
    hold.account_wait.assert_called_once_with(participant, settle=True)
    participant.inc_progress.assert_called_once_with(1.5)
    experiment.timeline.advance_page.assert_called_once_with(experiment, participant)
    experiment._advance_past_ready_holds.assert_called_once()
    assert participant.client_ip_address == "127.0.0.1"
    assert result.page is next_page
    assert result.skip_write is False


def test_template_fragment_input_wraps_main_body_content():
    page = Page(template_fragment_str="<p id='fragment-only'>Fragment content</p>")

    assert page.template_kind == "fragment"
    assert '{% extends "timeline-page.html" %}' in page.template_str
    assert "{% block main_body %}" in page.template_str
    assert "fragment-only" in page.template_str


def test_inplace_transitions_reject_complete_custom_templates():
    page = Page(template_str='{% extends "timeline-page.html" %}')

    with pytest.raises(
        ValueError,
        match=r"(?s)uses HTML/JS that needs a full browser reload between pages \(error codes: complete_template\).*Update this page to support in-place loading:.*upgrading_to_psynet_14\.html.*upgrade-to-psynet-14.*requires_full_page_reload=True",
    ):
        page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_requires_full_page_reload_skips_spa_contract_error():
    page = Page(
        template_str='{% extends "timeline-page.html" %}',
        requires_full_page_reload=True,
    )

    assert page.requires_full_page_reload
    assert page._spa_contract_opt_out
    page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_expect_scrolling_constructor_overrides_class_default():
    assert InfoPage("short", time_estimate=1).expect_scrolling is False
    assert InfoPage("long", time_estimate=1, expect_scrolling=True).expect_scrolling

    class LongPage(InfoPage):
        expect_scrolling = True

    assert LongPage("long", time_estimate=1).expect_scrolling is True
    assert (
        LongPage("short", time_estimate=1, expect_scrolling=False).expect_scrolling
        is False
    )


def test_named_progress_colours_follow_the_theme():
    assert ProgressStage(1, "x", "red")["color"] == "var(--psynet-danger)"
    assert ProgressStage(1, "x", "Green")["color"] == "var(--psynet-success)"
    assert ProgressStage(1, "x", "blue")["color"] == "var(--psynet-accent)"
    assert ProgressStage(1, "x", "orange")["color"] == "var(--psynet-warning)"
    assert ProgressStage(1, "x", "grey")["color"] == "var(--psynet-text-muted)"
    assert ProgressStage(1, "x", "gray")["color"] == "var(--psynet-text-muted)"
    assert ProgressStage(1, "x", "black")["color"] == "var(--psynet-text)"
    assert ProgressStage(1, "x", "white")["color"] == "white"
    assert ProgressStage(1, "x", "#ff00aa")["color"] == "#ff00aa"
    assert (
        ProgressStage(1, "x", "var(--psynet-accent)")["color"] == "var(--psynet-accent)"
    )


def test_named_event_message_colours_follow_the_theme():
    event = Event(is_triggered_by="trialStart", message="Hi", message_color="red")
    assert event["message_color"] == "var(--psynet-danger)"
    default = Event(is_triggered_by="trialStart", message="Hi")
    assert default["message_color"] == "var(--psynet-text)"
    white = Event(is_triggered_by="trialStart", message="Hi", message_color="white")
    assert white["message_color"] == "white"


def test_named_participant_colours_match_javascript():
    from psynet.timeline import _PARTICIPANT_NAMED_COLORS

    js = (resources.files("psynet") / "resources/scripts/psynet.js").read_text(
        encoding="utf-8"
    )
    block = re.search(r"namedColors:\s*\{([^}]+)\}", js, re.S).group(1)
    js_colors = dict(re.findall(r'(\w+):\s*"([^"]+)"', block))
    assert js_colors == _PARTICIPANT_NAMED_COLORS
    assert "white" not in js_colors


def test_js_vars_window_collisions_warn_at_construction():
    with pytest.warns(UserWarning, match=r"page_config keys collide.*'status'"):
        page = Page(
            template_fragment_str="<p>ok</p>",
            page_config={"status": "in-progress", "color": "blue"},
        )

    assert page.page_config["status"] == "in-progress"


def test_js_vars_without_window_collisions_do_not_warn():
    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)
        Page(
            template_fragment_str="<p>ok</p>",
            page_config={"color": "blue", "trial_index": 1},
        )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        page = Page(
            template_fragment_str="<p>ok</p>",
            js_links=["/static/helper.js"],
            scripts=["document.addEventListener('DOMContentLoaded', function () {});"],
        )

    assert page.requires_full_page_reload
    assert not page._spa_contract_opt_out
    with pytest.raises(
        ValueError,
        match=r"error codes: legacy_js_links, legacy_scripts, dom_content_loaded",
    ):
        page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_legacy_js_args_with_explicit_opt_out_skip_spa_error():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        page = Page(
            template_fragment_str="<p>ok</p>",
            js_links=["/static/helper.js"],
            requires_full_page_reload=True,
        )

    assert page._spa_contract_opt_out
    page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_js_page_code_allows_arrow_cleanup_and_ignores_html_like_strings():
    page = Page(
        template_fragment_str="<p>ok</p>",
        js_page_code=[
            """
            window.addEventListener('resize', onResize);
            const label = '<script src="/static/x.js"></script>';
            return () => window.removeEventListener('resize', onResize);
            """
        ],
    )

    page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_js_page_code_allows_named_cleanup_function():
    page = Page(
        template_fragment_str="<p>ok</p>",
        js_page_code=[
            """
            window.addEventListener('resize', onResize);
            return function cleanup() {
                window.removeEventListener('resize', onResize);
            };
            """
        ],
    )

    page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_js_page_code_rejects_non_cleanup_arrow_return_as_cleanup_evidence():
    page = Page(
        template_fragment_str="<p>ok</p>",
        js_page_code=[
            """
            window.addEventListener('resize', onResize);
            return (event) => onResize(event);
            """
        ],
    )

    with pytest.raises(ValueError, match=r"error codes: window_listener_no_cleanup"):
        page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_js_page_code_rejects_window_listener_without_cleanup():
    page = Page(
        template_fragment_str="<p>ok</p>",
        js_page_code=["window.addEventListener('resize', onResize);"],
    )

    with pytest.raises(
        ValueError,
        match=r"(?s)error codes: window_listener_no_cleanup.*"
        r"return \(\) => \{ \.\.\. \}.*"
        r"psynet\.addPageCleanupCallback",
    ):
        page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_js_page_code_allows_add_page_cleanup_callback():
    page = Page(
        template_fragment_str="<p>ok</p>",
        js_page_code=[
            """
            window.addEventListener('resize', onResize);
            psynet.addPageCleanupCallback(function () {
                window.removeEventListener('resize', onResize);
            });
            """
        ],
    )

    page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_legacy_transitions_warn_on_complete_custom_templates():
    page = Page(template_str='{% extends "timeline-page.html" %}')

    with pytest.warns(UserWarning, match=r"error codes: complete_template"):
        page._check_spa_template_contract(inplace_timeline_transitions=False)


def test_inplace_transitions_allow_framework_owned_complete_templates():
    page = Page(
        template_str='{% extends "timeline-page.html" %}',
        framework_owned_template=True,
    )

    page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_inplace_transitions_reject_dom_content_loaded_in_custom_templates():
    page = Page(
        template_fragment_str="""
        <div
            data-script="
                document.addEventListener('DOMContentLoaded', function () {});
            "
        ></div>
        """
    )

    with pytest.raises(
        ValueError,
        match=r"error codes: dom_content_loaded",
    ):
        page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_inplace_transitions_allow_dom_content_loaded_text_in_custom_templates():
    page = Page(template_fragment_str='<div data-hook="DOMContentLoaded"></div>')

    page._check_spa_template_contract(inplace_timeline_transitions=True)


@pytest.mark.parametrize(
    "template_fragment, code",
    [
        (
            "<script>psynet.trial.onEvent('trialConstruct', function () {});</script>",
            "embedded_script",
        ),
        ('<script src="/static/example.js"></script>', "embedded_script"),
        ("<style>.example { color: red; }</style>", "style_tag"),
        ('<link rel="stylesheet" href="/static/example.css">', "stylesheet_link"),
        (
            "<script>window.addEventListener('resize', function () {});</script>",
            "window_listener_no_cleanup",
        ),
    ],
)
def test_inplace_transitions_reject_forbidden_custom_template_content(
    template_fragment, code
):
    page = Page(template_fragment_str=template_fragment)

    with pytest.raises(ValueError, match=rf"error codes: .*{code}"):
        page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_legacy_transitions_warn_on_forbidden_custom_template_content():
    page = Page(template_fragment_str="<style>.example { color: red; }</style>")

    with pytest.warns(UserWarning, match=r"error codes: style_tag"):
        page._check_spa_template_contract(inplace_timeline_transitions=False)


def test_window_event_listener_with_cleanup_evidence_is_allowed():
    page = Page(
        template_fragment_str="""
        <div
            data-script="
                window.addEventListener('resize', onResize);
                psynet.addPageCleanupCallback(function () {});
            "
        ></div>
        """
    )

    page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_managed_page_asset_arguments_are_not_forbidden_template_content():
    page = Page(
        template_fragment_str="<p>Page content</p>",
        css=[".example { color: red; }"],
        css_links=["/static/example.css"],
        js_dependencies=["/static/example-library.js"],
        js_page_modules=["/static/example-page.js"],
    )

    page._check_spa_template_contract(inplace_timeline_transitions=True)


@pytest.mark.parametrize(
    "content, code",
    [
        (
            "<p>Page content</p><style>.example { color: red; }</style>",
            "style_tag",
        ),
        (
            '<p>Page content</p><link rel="stylesheet" href="/static/example.css">',
            "stylesheet_link",
        ),
    ],
)
def test_inplace_transitions_reject_prompt_markup_stylesheets(content, code):
    page = InfoPage(Markup(content))

    with pytest.raises(ValueError, match=rf"error codes: {code}"):
        page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_legacy_transitions_warn_on_prompt_markup_stylesheets():
    page = InfoPage(
        Markup("<p>Page content</p><style>.example { color: red; }</style>")
    )

    with pytest.warns(UserWarning, match=r"error codes: style_tag"):
        page._check_spa_template_contract(inplace_timeline_transitions=False)


def test_inplace_transitions_allow_safe_prompt_markup():
    page = InfoPage(
        Markup('<p><span style="font-weight: bold;">Page content</span></p>')
    )

    page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_framework_owned_templates_skip_forbidden_content_validation():
    page = Page(
        template_str="""
        {% extends "timeline-page.html" %}
        <script>document.addEventListener("DOMContentLoaded", function () {});</script>
        """,
        framework_owned_template=True,
    )

    page._check_spa_template_contract(inplace_timeline_transitions=True)


class CustomTrial(ChainTrial):
    time_estimate = 5


def new_trial_maker(**kwarg):
    args = dict(
        id_="test_trial_maker",
        node_class=ChainNode,
        trial_class=CustomTrial,
        chain_type="across",
        max_nodes_per_chain=10,
        expected_trials_per_participant=5,
        max_trials_per_participant=5,
        chains_per_participant=None,
        chains_per_experiment=5,
        trials_per_node=1,
        chain_order="balanced",
        check_performance_at_end=False,
        check_performance_every_trial=False,
        recruit_mode="n_trials",
        target_n_participants=None,
    )
    all_args = {**args, **kwarg}
    return ChainTrialMaker(**all_args)


def test_get_trial_maker():
    tm_1 = new_trial_maker(id_="tm-1")
    tm_2 = new_trial_maker(id_="tm-2")
    timeline = Timeline(
        InfoPage("Hello", time_estimate=5),
        tm_1,
        tm_2,
    )
    assert timeline.get_trial_maker("tm-1") == tm_1
    assert timeline.get_trial_maker("tm-2") == tm_2
    assert tm_1 != tm_2


def test_two_sync_trial_makers_keep_distinct_barrier_ids():
    tm_1 = new_trial_maker(id_="tm-1", sync_group_type="main")
    tm_2 = new_trial_maker(id_="tm-2", sync_group_type="main")
    timeline = Timeline(tm_1, tm_2)
    ids = {
        elt.links["barrier"].id
        for elt in timeline.all_elts
        if elt.links.get("barrier") is not None
    }
    assert ids == {
        tm_1.with_namespace("prepare_trial"),
        tm_2.with_namespace("prepare_trial"),
    }


def test_a_group_admitting_at_admission_points_needs_one():
    from psynet.sync import GroupBarrier, SimpleGrouper

    def grouper():
        return SimpleGrouper(
            "main",
            initial_group_size=2,
            max_group_size=3,
            target_group_size=2,
            join_existing_groups=True,
            use_admission_points=True,
            below_quorum="continue_without_group",
        )

    with pytest.warns(UserWarning, match="no admission point"):
        Timeline(grouper(), InfoPage("x", time_estimate=1))
    with pytest.raises(ValueError, match="sync_group_newcomer_max_wait"):
        Timeline(grouper(), new_trial_maker(sync_group_type="main"))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        Timeline(
            grouper(),
            GroupBarrier("start", "main", admission_point=True, newcomer_max_wait=60),
        )


def test_estimate_credit__simple():
    e = [
        InfoPage("", time_estimate=5),
        InfoPage("", time_estimate=2),
        InfoPage("", time_estimate=1),
    ]
    assert CreditEstimate(e).get_max("time") == 8


def test_estimate_credit__switch__bound_reward_true():
    e = switch(
        lambda experiment, participant: participant.var.switch,
        {
            "a": InfoPage("", time_estimate=3),
            "b": InfoPage("", time_estimate=7),
            "c": InfoPage("", time_estimate=4),
        },
    )
    assert CreditEstimate(e).get_max("time") == 7


def test_estimate_credit__switch__bound_reward_false():
    e = switch(
        lambda experiment, participant: participant.var.switch,
        {
            "a": InfoPage("", time_estimate=3),
            "b": InfoPage("", time_estimate=10),
            "c": InfoPage("", time_estimate=4),
        },
        fix_time_credit=False,
    )
    assert CreditEstimate(e).get_max("time") == 10


def test_estimate_credit__while_loop__switch__bound_reward_true():
    e = while_loop(
        lambda experiment, participant: experiment.var.not_ready,
        switch(
            lambda experiment, participant: participant.var.switch,
            {
                "a": InfoPage("", time_estimate=3),
                "b": InfoPage("", time_estimate=7),
                "c": InfoPage("", time_estimate=4),
            },
        ),
        expected_repetitions=3,
    )
    assert CreditEstimate(e).get_max("time") == 21


def test_estimate_credit__while_loop__switch__bound_reward_false():
    e = while_loop(
        lambda experiment, participant: experiment.var.not_ready,
        switch(
            lambda experiment, participant: participant.var.switch,
            {
                "a": InfoPage("", time_estimate=3),
                "b": InfoPage("", time_estimate=10),
                "c": InfoPage("", time_estimate=4),
            },
            fix_time_credit=False,
        ),
        expected_repetitions=5,
    )
    assert CreditEstimate(e).get_max("time") == 50


def test_while_loop_on_timeout_runs_before_failure():
    def on_timeout(participant):
        participant.var.timeout_callback_ran = True

    e = while_loop(
        lambda: True,
        InfoPage("", time_estimate=1),
        expected_repetitions=1,
        max_loop_time=1,
        fail_on_timeout=True,
        on_timeout=on_timeout,
    )

    assert any(
        isinstance(elt, CodeBlock) and isinstance(next_elt, UnsuccessfulEndPage)
        for elt, next_elt in zip(e, e[1:])
    )


def test_deprecated_label_arguments_warn_and_are_ignored():
    page = InfoPage("", time_estimate=1)
    with pytest.warns(FutureWarning, match="conditional\\(\\) no longer takes a label"):
        legacy = conditional("is_adult", lambda: True, page)
    assert len(legacy) == len(conditional(lambda: True, page))
    # Dallinger shows one warning per line, so one warning names both.
    with pytest.warns(FutureWarning) as record:
        conditional("x", lambda: True, page, log_chosen_branch=False)
    assert len(record) == 1
    assert (
        "a label (positional argument 1, 'x') or log_chosen_branch=; delete both"
        in str(record[0].message)
    )
    # The old positional log_chosen_branch must not become time_estimate,
    # with or without the label in front of it.
    for legacy, time, number in [
        (lambda: conditional("l", lambda: True, page, None, False, True, False), 1, 7),
        (lambda: conditional(lambda: True, page, None, True, True, False), 1, 6),
        (lambda: switch("s", lambda: "a", {"a": page}, False, True, False, 3), 3, 6),
        (lambda: switch(lambda: "a", {"a": page}, True, True, False), 1, 5),
    ]:
        message = f"log_chosen_branch \\(positional argument {number}, False\\)"
        with pytest.warns(FutureWarning, match=message):
            elts = legacy()
        assert CreditEstimate(elts).get_max("time") == time
    for construct, kwargs in [
        (for_loop, {"iterate_over": ["a"]}),
        (sequence, {"function": lambda: [0]}),
        (randomize, {}),
    ]:
        with pytest.warns(FutureWarning, match="no longer takes label="):
            construct(label="x", logic=[page], **kwargs)
    with pytest.warns(FutureWarning, match="pass it as while_loop"):
        loop = while_loop("rounds", lambda: True, page, expected_repetitions=1)
    assert any(isinstance(elt, StartWhile) and elt.label == "rounds" for elt in loop)


def test_while_loop_default_label_names_the_condition():
    def ready():
        return False

    def label(condition):
        loop = while_loop(condition, InfoPage("", time_estimate=1), 1)
        return next(elt.label for elt in loop if isinstance(elt, StartWhile))

    assert label(ready) == "ready"
    assert label(lambda: False).startswith("lambda@test_timeline.py:")


def test_switch_with_trial_maker():
    tm_1 = new_trial_maker(id_="tm-1")
    tm_2 = new_trial_maker(id_="tm-2")
    timeline = Timeline(
        switch(
            lambda experiment, participant: participant.var.switch,
            {
                "a": tm_1,
                "b": tm_2,
            },
            fix_time_credit=False,
        ),
    )
    assert timeline.get_trial_maker("tm-1") == tm_1
    assert timeline.get_trial_maker("tm-2") == tm_2


def test_join_1():
    page = InfoPage("Test")
    x = join(None, page, None)
    assert isinstance(x, list)
    assert len(x) == 1
    assert x[0] == page


def test_join_accepts_list_input_with_collections():
    def background_task(participant):
        return None

    page = InfoPage("Test")
    async_block = AsyncCodeBlock(background_task, wait=False, cpu_heavy=False)
    joined = join([page, async_block, background_task, None])
    assert isinstance(joined, list)
    assert all(isinstance(elt, Elt) for elt in joined)
    assert not any(isinstance(elt, AsyncCodeBlock) for elt in joined)
    assert any(isinstance(elt, CodeBlock) for elt in joined)


def test_lambda_compiles_as_code_block_in_timeline():
    def my_function(participant):
        participant.var.apples = 3

    timeline = Timeline(
        my_function,
    )
    found_lambda = None
    for elt in timeline.all_elts:
        if isinstance(elt, CodeBlock):
            found_lambda = elt
            break
    assert found_lambda is not None
    assert found_lambda.function == my_function


# ---------------------------------------------------------------------------
# Timeline branch tests
# ---------------------------------------------------------------------------


def _make_mock_participant(elt_id=None):
    p = SimpleNamespace(
        elt_id=elt_id if elt_id is not None else ["main", -1],
        elt_id_max=[],
        _in_advance_page=False,
    )
    return p


class TestTimelineBranches:
    def test_default_branches_exist(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        assert "main" in t.elts
        assert "successful_end" in t.elts
        assert "unsuccessful_end" in t.elts
        assert "rejected_consent" in t.elts

    def test_main_branch_ends_with_successful_end_page(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        assert isinstance(t.elts["main"][-1], SuccessfulEndPage)

    def test_successful_end_branch_has_five_elements(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        assert len(t.elts["successful_end"]) == 5

    def test_unsuccessful_end_branch_has_five_elements(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        assert len(t.elts["unsuccessful_end"]) == 5

    def test_successful_end_branch_structure(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        branch = t.elts["successful_end"]
        assert isinstance(branch[0], CodeBlock)
        assert isinstance(branch[1], PageMaker)
        assert isinstance(branch[2], CodeBlock)
        assert isinstance(branch[3], CodeBlock)
        assert isinstance(branch[4], PageMaker)

    def test_custom_branch_override(self):
        custom = UnsuccessfulEndLogic()
        t = Timeline(
            InfoPage("hello", time_estimate=5),
            unsuccessful_end=custom,
        )
        assert "unsuccessful_end" in t.elts

    def test_get_participant_branch_initial(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        p = _make_mock_participant(elt_id=["main", -1])
        assert t.get_participant_branch(p) == "main"

    def test_get_participant_branch_main(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        p = _make_mock_participant(elt_id=["main", 0])
        assert t.get_participant_branch(p) == "main"

    def test_get_participant_branch_successful_end(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        p = _make_mock_participant(elt_id=["successful_end", 0])
        assert t.get_participant_branch(p) == "successful_end"

    def test_get_participant_branch_unsuccessful_end(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        p = _make_mock_participant(elt_id=["unsuccessful_end", 0])
        assert t.get_participant_branch(p) == "unsuccessful_end"

    def test_participant_is_in_end_logic_false_for_main(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        p = _make_mock_participant(elt_id=["main", 0])
        assert not t.participant_is_in_end_logic(p)

    def test_participant_is_in_end_logic_false_for_initial(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        p = _make_mock_participant(elt_id=["main", -1])
        assert not t.participant_is_in_end_logic(p)

    def test_participant_is_in_end_logic_true_for_successful_end(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        p = _make_mock_participant(elt_id=["successful_end", 0])
        assert t.participant_is_in_end_logic(p)

    def test_participant_is_in_end_logic_true_for_unsuccessful_end(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        p = _make_mock_participant(elt_id=["unsuccessful_end", 0])
        assert t.participant_is_in_end_logic(p)

    def test_redirect_to_branch_sets_elt_id(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        p = _make_mock_participant(elt_id=["main", 0])
        t.redirect_to_branch(None, p, "unsuccessful_end")
        assert p.elt_id == ["unsuccessful_end", -1]

    def test_redirect_to_unknown_branch_raises(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        p = _make_mock_participant(elt_id=["main", 0])
        with pytest.raises(ValueError, match="Unknown timeline branch"):
            t.redirect_to_branch(None, p, "nonexistent")

    def test_pending_redirect_sets_branch(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        p = _make_mock_participant(elt_id=["main", 0])
        p.pending_redirect = "unsuccessful_end"
        # Simulate the pending redirect check at the top of advance_page
        # (full advance_page requires a real experiment context).
        pending = p.pending_redirect
        p.pending_redirect = None
        t.redirect_to_branch(None, p, pending)
        assert p.pending_redirect is None
        assert p.elt_id == ["unsuccessful_end", -1]

    def test_getitem_by_branch_name(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        assert t["main"] is t.elts["main"]
        assert t["successful_end"] is t.elts["successful_end"]

    def test_elt_ids_include_branch_name(self):
        t = Timeline(InfoPage("hello", time_estimate=5))
        first_main = t.elts["main"][0]
        assert first_main.id == ["main", 0]
        first_end = t.elts["successful_end"][0]
        assert first_end.id == ["successful_end", 0]


def _async_target(participant):
    return None


def _other_async_target(participant):
    return None


def _make_participant(stale_job=None):
    participant = MagicMock()
    participant.id = 42
    participant.awaited_async_code_block_job = stale_job
    return participant


def _new_job():
    job = MagicMock(name="new_job")
    job.enqueue.return_value = job
    return job


def test_async_code_block_initiate__no_stale_job():
    block = AsyncCodeBlock(_async_target, wait=False, cpu_heavy=False)
    code_block = MagicMock(id=["main", 3])
    participant = _make_participant(stale_job=None)
    new_job = _new_job()

    with patch("psynet.async_job.WorkerAsyncJob", return_value=new_job) as ctor:
        block.initiate(participant, code_block=code_block)

    ctor.assert_called_once()
    new_job.enqueue.assert_called_once()
    assert ctor.call_args.kwargs["arguments"]["code_block_id"] == ["main", 3]
    assert participant.awaited_async_code_block_job is new_job


def test_async_code_block_initiate__stores_generated_code_block_id_from_timeline():
    timeline = Timeline(AsyncCodeBlock(_async_target, wait=False, cpu_heavy=False))
    code_block = next(
        elt for elt in timeline.elts["main"] if isinstance(elt, CodeBlock)
    )
    participant = _make_participant(stale_job=None)
    new_job = _new_job()

    assert code_block.id == ["main", timeline.elts["main"].index(code_block)]

    with patch("psynet.async_job.WorkerAsyncJob", return_value=new_job) as ctor:
        code_block.consume(MagicMock(), participant)

    ctor.assert_called_once()
    new_job.enqueue.assert_called_once()
    assert ctor.call_args.kwargs["arguments"]["code_block_id"] == code_block.id
    assert participant.awaited_async_code_block_job is new_job


def test_async_code_block_initiate__raises_when_previous_job_still_pending():
    block = AsyncCodeBlock(_async_target, wait=False, cpu_heavy=False)
    code_block = MagicMock(id=["main", 3])
    stale = MagicMock(name="stale_job")
    stale.pending = True
    stale.failed = False
    stale.finished = False
    participant = _make_participant(stale_job=stale)

    with patch("psynet.async_job.WorkerAsyncJob") as ctor:
        with pytest.raises(RuntimeError, match="already has an async code block"):
            block.initiate(participant, code_block=code_block)

    ctor.assert_not_called()
    assert participant.awaited_async_code_block_job is stale


def test_async_code_block_initiate__waits_for_pending_job_when_waiting(caplog):
    block = AsyncCodeBlock(_async_target, wait=True, expected_wait=1, cpu_heavy=False)
    code_block = MagicMock(id=["main", 3])
    stale = MagicMock(name="stale_job")
    stale.id = 99
    stale.pending = True
    stale.failed = False
    stale.finished = False
    stale.arguments = {
        "function": _async_target,
        "code_block_id": ["main", 3],
    }
    participant = _make_participant(stale_job=stale)

    with patch("psynet.async_job.WorkerAsyncJob") as ctor:
        with caplog.at_level("WARNING"):
            block.initiate(participant, code_block=code_block)

    ctor.assert_not_called()
    assert participant.awaited_async_code_block_job is stale
    assert any(
        "waiting for the existing job" in record.message for record in caplog.records
    ), f"Expected a duplicate-job warning, got: {[r.message for r in caplog.records]}"


def test_async_code_block_initiate__raises_for_different_pending_waited_job():
    block = AsyncCodeBlock(_async_target, wait=True, expected_wait=1, cpu_heavy=False)
    code_block = MagicMock(id=["main", 3])
    stale = MagicMock(name="stale_job")
    stale.pending = True
    stale.failed = False
    stale.finished = False
    stale.arguments = {
        "function": _other_async_target,
        "code_block_id": ["main", 3],
    }
    participant = _make_participant(stale_job=stale)

    with patch("psynet.async_job.WorkerAsyncJob") as ctor:
        with pytest.raises(RuntimeError, match="already has an async code block"):
            block.initiate(participant, code_block=code_block)

    ctor.assert_not_called()
    assert participant.awaited_async_code_block_job is stale


def test_async_code_block_initiate__raises_for_same_function_different_waited_job():
    block = AsyncCodeBlock(_async_target, wait=True, expected_wait=1, cpu_heavy=False)
    code_block = MagicMock(id=["main", 3])
    stale = MagicMock(name="stale_job")
    stale.pending = True
    stale.failed = False
    stale.finished = False
    stale.arguments = {
        "function": _async_target,
        "code_block_id": ["main", 4],
    }
    participant = _make_participant(stale_job=stale)

    with patch("psynet.async_job.WorkerAsyncJob") as ctor:
        with pytest.raises(RuntimeError, match="already has an async code block"):
            block.initiate(participant, code_block=code_block)

    ctor.assert_not_called()
    assert participant.awaited_async_code_block_job is stale


@pytest.mark.parametrize(
    "stale_state",
    [
        {"pending": False, "finished": True, "failed": False},
        {"pending": False, "finished": False, "failed": True},
    ],
    ids=["finished", "failed"],
)
def test_async_code_block_initiate__clears_stale_finished_or_failed_job(
    stale_state, caplog
):
    block = AsyncCodeBlock(_async_target, wait=False, cpu_heavy=False)
    code_block = MagicMock(id=["main", 3])
    stale = MagicMock(name="stale_job", id=99, **stale_state)
    participant = _make_participant(stale_job=stale)
    new_job = _new_job()

    with patch("psynet.async_job.WorkerAsyncJob", return_value=new_job) as ctor:
        with caplog.at_level("WARNING"):
            block.initiate(participant, code_block=code_block)

    ctor.assert_called_once()
    new_job.enqueue.assert_called_once()
    assert participant.awaited_async_code_block_job is new_job
    assert any("stale reference" in record.message for record in caplog.records), (
        f"Expected a stale-reference warning, got: {[r.message for r in caplog.records]}"
    )


def test_page_show_abort_button_is_a_deprecated_alias():
    with pytest.warns(FutureWarning, match="show_early_exit_button"):
        page = InfoPage("Hello", time_estimate=1, show_abort_button=True)
    assert page.show_early_exit_button is True
    assert page.show_abort_button is True


def test_page_show_termination_button_is_a_deprecated_alias():
    with pytest.warns(FutureWarning, match="show_early_exit_button"):
        page = InfoPage("Hello", time_estimate=1, show_termination_button=True)
    assert page.show_early_exit_button is True
    assert page.show_termination_button is True


def test_page_rejects_conflicting_abort_and_termination_flags():
    with pytest.warns(FutureWarning, match="show_early_exit_button"):
        with pytest.raises(ValueError, match="disagree"):
            InfoPage(
                "Hello",
                time_estimate=1,
                show_early_exit_button=True,
                show_termination_button=False,
            )


def test_experiment_reuses_a_voluntary_exit_plan_for_one_page():
    experiment = object.__new__(Experiment)
    experiment.recruiter = MagicMock()
    first = ExitPlan.create(
        context=ExitContext.VOLUNTARY,
        path=ExitPath.END_SESSION,
        payment=None,
        payment_state=PaymentState.NOT_APPLICABLE,
        confirmation=EarlyExitConfirmation("Leave?", "Saved.", "Leave", "Cancel"),
    )
    second = ExitPlan.create(
        context=ExitContext.VOLUNTARY,
        path=ExitPath.END_SESSION,
        payment=None,
        payment_state=PaymentState.NOT_APPLICABLE,
        confirmation=EarlyExitConfirmation("Leave?", "Saved.", "Leave", "Cancel"),
    )
    experiment.recruiter.plan_exit.side_effect = [first, second]
    participant = SimpleNamespace(exit_plan=None, page_uuid="page-1")

    first_prepared = experiment.prepare_voluntary_exit_plan(participant)
    same_page = experiment.prepare_voluntary_exit_plan(participant)
    participant.page_uuid = "page-2"
    next_page = experiment.prepare_voluntary_exit_plan(participant)

    assert same_page == first_prepared
    assert first_prepared.source_page_uuid == "page-1"
    assert next_page.source_page_uuid == "page-2"
    assert first_prepared.plan_id != next_page.plan_id
    assert experiment.recruiter.plan_exit.call_count == 2
    experiment.recruiter.plan_exit.assert_called_with(
        experiment,
        participant,
        ExitContext.VOLUNTARY,
    )


def test_prepared_voluntary_exit_plan_is_a_read_only_lookup():
    experiment = object.__new__(Experiment)
    plan = ExitPlan.create(
        context=ExitContext.VOLUNTARY,
        path=ExitPath.END_SESSION,
        payment=None,
        payment_state=PaymentState.NOT_APPLICABLE,
        confirmation=EarlyExitConfirmation("Leave?", "Saved.", "Leave", "Cancel"),
        source_page_uuid="page-1",
    )
    participant = SimpleNamespace(exit_plan=plan.to_dict(), page_uuid="page-1")

    assert experiment.prepared_voluntary_exit_plan(participant) == plan
    assert participant.exit_plan == plan.to_dict()


@pytest.mark.parametrize(
    "logic,context",
    [
        (SuccessfulEndLogic(), ExitContext.SUCCESSFUL),
        (UnsuccessfulEndLogic(), ExitContext.UNSUCCESSFUL),
        (RejectedConsentLogic(), ExitContext.REJECTED_CONSENT),
    ],
)
def test_end_logic_stores_a_committed_exit_plan(logic, context):
    participant = SimpleNamespace(exit_plan=None)
    experiment = MagicMock()
    plan = ExitPlan.create(
        context=context,
        path=ExitPath.END_SESSION,
        payment=PaymentDecision(
            status="approved",
            platform_base=1.0,
            bonus=0.5,
        ),
        currency="$",
    )
    experiment.plan_exit.return_value = plan

    logic.prepare_exit(experiment, participant)

    experiment.plan_exit.assert_called_once_with(
        participant,
        context,
    )
    assert ExitPlan.from_dict(participant.exit_plan) == plan.mark_committed()


def test_page_show_early_exit_button_does_not_warn():
    with warnings.catch_warnings():
        warnings.simplefilter("error", FutureWarning)
        page = InfoPage("Hello", time_estimate=1, show_early_exit_button=False)
    assert page.show_early_exit_button is False
    assert page.show_termination_button is False


def test_consent_pages_hide_footer_exit_by_default():
    from psynet.consent import MainConsent

    page = MainConsent.MainConsentPage(time_estimate=1)
    assert page.show_early_exit_button is False


def _experiment_offering_early_exit(in_end_logic):
    experiment = MagicMock()
    experiment.recruiter_class.show_early_exit_button = True
    experiment.timeline.participant_is_in_end_logic.return_value = in_end_logic
    return experiment


@pytest.mark.parametrize(
    "in_end_logic,complete,early_exited,expected",
    [
        (False, False, False, True),
        (True, False, False, False),
        (False, True, False, False),
        (False, False, True, False),
    ],
)
def test_early_exit_is_not_offered_once_the_participant_is_finishing(
    in_end_logic, complete, early_exited, expected
):
    page = InfoPage("Hello", time_estimate=1)
    participant = MagicMock(complete=complete, early_exited=early_exited)

    assert (
        page.early_exit_available(
            _experiment_offering_early_exit(in_end_logic), participant
        )
        is expected
    )


def test_page_level_early_exit_setting_overrides_the_recruiter_and_config():
    participant = MagicMock(complete=False, early_exited=False)
    experiment = _experiment_offering_early_exit(in_end_logic=False)

    hidden = InfoPage("Hello", time_estimate=1, show_early_exit_button=False)
    assert hidden.early_exit_available(experiment, participant) is False

    experiment.recruiter_class.show_early_exit_button = False
    shown = InfoPage("Hello", time_estimate=1, show_early_exit_button=True)
    assert shown.early_exit_available(experiment, participant) is True


@pytest.mark.parametrize("next_html,kept", [("<div>task</div>", True), ("<p/>", False)])
def test_a_jspage_shows_the_next_timeline_jspage_with_its_layout_itself(
    next_html, kept
):
    current = JSPage("a", "<div>task</div>", "/static/task.js", time_estimate=1)
    following = JSPage("b", next_html, "/static/task.js", time_estimate=1)
    following._rendered_in_advance = True
    following._page_key = "main.1"
    experiment = MagicMock()
    experiment.timeline._pages_rendered_in_advance.return_value = [following]
    participant = SimpleNamespace(
        id=1,
        unique_id="u",
        page_count=3,
        progress=0.0,
        _progress_after=lambda time_estimate, progress: progress,
    )

    with (
        patch.object(JSPage, "render", lambda self, *args, **kwargs: self.html),
        patch.object(JSPage, "layout_key", lambda self, html, *args: str(html)),
    ):
        [upcoming] = current._upcoming_pages_payload(experiment, participant)

    assert ("html" not in upcoming) is kept


def test_pages_not_rendered_in_advance_keep_the_back_button():
    timeline = Timeline(
        InfoPage("A", time_estimate=1),
        InfoPage("B", time_estimate=1, render_in_advance=False),
        InfoPage("C", time_estimate=1),
    )
    assert timeline._can_go_back("main", 1)
    assert timeline._can_go_back("main", 2)


def test_back_never_returns_to_a_page_without_a_next_button():
    timeline = Timeline(
        InfoPage("Moves on by itself", time_estimate=1, show_next_button=False),
        InfoPage("B", time_estimate=1),
    )
    assert not timeline._can_go_back("main", 1)
