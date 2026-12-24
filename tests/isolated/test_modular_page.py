import json
from types import SimpleNamespace

import numpy as np
import pytest
from flask import Flask
from jinja2 import DictLoader
from markupsafe import Markup

from psynet.bot import Bot, BotResponse
from psynet.db import transaction
from psynet.demography.general import CountryOfBirth, MotherTongue
from psynet.experiment import get_experiment
from psynet.graphics import Circle, Frame, GraphicControl
from psynet.modular_page import (  # AudioPrompt,; VideoSliderControl,
    AudioMeterControl,
    CheckboxControl,
    Control,
    DropdownControl,
    FrameSliderControl,
    KeyboardPushButtonControl,
    ModularPage,
    MonitorControl,
    MultiRatingControl,
    MusicNotationPrompt,
    NumberControl,
    Prompt,
    PushButtonControl,
    RadioButtonControl,
    RatingControl,
    RatingScale,
    SliderControl,
    SurveyJSControl,
    TextControl,
    TimedPushButtonControl,
)
from psynet.page import InfoPage
from psynet.pytest_psynet import path_to_test_experiment
from psynet.redis import redis_vars
from psynet.timeline import Response, Timeline
from psynet.utils import NoArgumentProvided

# from importlib import resources


def test_audio_meter_without_calibration_has_no_sliders():
    assert AudioMeterControl(calibrate=False).sliders is None


def test_import_templates():
    page_1 = ModularPage("test", Prompt("Hi!"))
    assert page_1.import_external_templates == ""

    class CustomPrompt(Prompt):
        external_template = "my-prompt.html"
        macro = "prompt"

    class CustomControl(Control):
        external_template = "my-control.html"
        macro = "control"

    page_2 = ModularPage("test", CustomPrompt("Hi!"), CustomControl())
    assert (
        page_2.import_external_templates
        == '{% import "my-prompt.html" as custom_prompt with context %} {% import "my-control.html" as custom_control with context %}'
    )


def test_inplace_transitions_reject_forbidden_external_control_template():
    app = Flask(__name__)
    app.jinja_loader = DictLoader(
        {
            "custom-control.html": """
            {% macro control(config) %}
                <button>Continue</button>
                <script>psynet.nextPage();</script>
            {% endmacro %}
            """,
        }
    )

    class CustomControl(Control):
        external_template = "custom-control.html"
        macro = "control"

    page = ModularPage("test", Prompt("Hi!"), CustomControl())

    with app.app_context():
        with pytest.raises(ValueError, match=r"error codes: embedded_script"):
            page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_modular_page_requires_full_page_reload_skips_external_template_errors():
    app = Flask(__name__)
    app.jinja_loader = DictLoader(
        {
            "custom-control.html": """
            {% macro control(config) %}
                <button>Continue</button>
                <script>psynet.nextPage();</script>
            {% endmacro %}
            """,
        }
    )

    class CustomControl(Control):
        external_template = "custom-control.html"
        macro = "control"

    page = ModularPage(
        "test",
        Prompt("Hi!"),
        CustomControl(),
        requires_full_page_reload=True,
    )

    assert page.requires_full_page_reload
    assert page._spa_contract_opt_out
    with app.app_context():
        page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_legacy_transitions_warn_on_forbidden_external_control_template():
    app = Flask(__name__)
    app.jinja_loader = DictLoader(
        {
            "custom-control.html": """
            {% macro control(config) %}
                <style>.control { color: red; }</style>
            {% endmacro %}
            """,
        }
    )

    class CustomControl(Control):
        external_template = "custom-control.html"
        macro = "control"

    page = ModularPage("test", Prompt("Hi!"), CustomControl())

    with app.app_context():
        with pytest.warns(UserWarning, match=r"error codes: style_tag"):
            page._check_spa_template_contract(inplace_timeline_transitions=False)


def test_inplace_transitions_allow_clean_external_templates():
    app = Flask(__name__)
    app.jinja_loader = DictLoader(
        {
            "custom-prompt.html": """
            {% macro prompt(config) %}
                <p>Hello</p>
            {% endmacro %}
            """,
            "custom-control.html": """
            {% macro control(config) %}
                <button>Continue</button>
            {% endmacro %}
            """,
        }
    )

    class CustomPrompt(Prompt):
        external_template = "custom-prompt.html"
        macro = "prompt"

    class CustomControl(Control):
        external_template = "custom-control.html"
        macro = "control"

    page = ModularPage("test", CustomPrompt("Hi!"), CustomControl())

    with app.app_context():
        page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_inplace_transitions_allow_scripts_in_page_content():
    # Page content/prompt Markup may embed <script> tags: PsyNet defers and
    # replays them across in-place transitions (see deferred_page_scripts test
    # experiment). The raw-<script> prohibition applies to author templates, not
    # to page content.
    page = ModularPage(
        "test",
        Prompt(
            Markup(
                "<p>Hi</p>"
                '<script src="/static/example.js"></script>'
                "<script>window.__x = 1;</script>"
            )
        ),
    )

    page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_inplace_transitions_still_reject_style_in_page_content():
    # <style>/<link> in content are still forbidden: unlike scripts, they are
    # not managed by the deferral machinery.
    page = ModularPage("test", Prompt(Markup("<style>.x { color: red; }</style>")))

    with pytest.raises(ValueError, match=r"error codes: style_tag"):
        page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_components_contribute_javascript_assets_and_variables_to_page():
    # Reusable components ship lifecycle-managed modules through component
    # hooks rather than inlining <script> in a template.
    class ScriptedPrompt(Prompt):
        def get_js_page_modules(self):
            return ["/static/prompt-page.js"]

        def get_js_page_code(self):
            return ["window.promptReady = true;"]

        def get_page_config(self):
            return {"prompt_config": {"colour": "blue"}}

    class ScriptedControl(Control):
        macro = "control"

        def get_js_page_modules(self):
            return ["/static/control-page.js"]

        def get_js_page_code(self):
            return ["window.controlReady = true;"]

        def get_page_config(self):
            return {"control_config": {"maximum": 10}}

    page = ModularPage(
        "test",
        ScriptedPrompt("Hi!"),
        ScriptedControl(),
        page_config={"own_config": {"enabled": True}},
    )

    assert page.js_page_modules == [
        "/static/prompt-page.js",
        "/static/control-page.js",
    ]
    assert page.js_page_code == [
        "window.promptReady = true;",
        "window.controlReady = true;",
    ]
    assert page.page_config["prompt_config"] == {"colour": "blue"}
    assert page.page_config["control_config"] == {"maximum": 10}
    assert page.page_config["own_config"] == {"enabled": True}


def test_js_vars_names_still_work_with_a_deprecation_warning():
    class OldPrompt(Prompt):
        def get_js_vars(self):
            return {"prompt_config": 1}

    with pytest.warns(FutureWarning) as caught:
        page = ModularPage("test", OldPrompt("Hi!"), js_vars={"own_config": 2})

    assert {str(w.message) for w in caught} >= {
        "OldPrompt.get_js_vars has been renamed to get_page_config.",
        "js_vars has been renamed to page_config.",
    }
    assert page.page_config == {
        **page.page_config,
        "prompt_config": 1,
        "own_config": 2,
    }
    # Shown by default, pointing at the experiment's code.
    assert {w.filename for w in caught} == {__file__}
    with pytest.warns(FutureWarning, match="Page.js_vars"):
        assert page.js_vars is page.page_config


def test_get_js_vars_overrides_still_work_on_components_using_the_new_name():
    class BuiltInPrompt(Prompt):
        def get_page_config(self):
            return {"built_in": 1}

    class OldPrompt(BuiltInPrompt):
        def get_js_vars(self):
            return {**super().get_js_vars(), "old": 2}

    class NewerPrompt(OldPrompt):
        def get_page_config(self):
            return {**super().get_page_config(), "newer": 3}

    with pytest.warns(FutureWarning, match="OldPrompt.get_js_vars"):
        config = NewerPrompt("Hi!").get_page_config()

    assert config == {"built_in": 1, "old": 2, "newer": 3}

    class OldMixin:
        def get_js_vars(self):
            return {**super().get_js_vars(), "mixin": 4}

    class MixedPrompt(OldMixin, BuiltInPrompt):
        pass

    with pytest.warns(FutureWarning, match="OldMixin.get_js_vars"):
        assert MixedPrompt("Hi!").get_page_config() == {"built_in": 1, "mixin": 4}


def test_components_contribute_managed_javascript_lifecycle_resources():
    class ManagedPrompt(Prompt):
        def get_js_dependencies(self):
            return ["/static/prompt-library.js"]

        def get_js_page_modules(self):
            return ["/static/prompt-page.js"]

    class ManagedControl(Control):
        macro = "control"

        def get_js_dependencies(self):
            return ["/static/control-library.js"]

        def get_js_page_modules(self):
            return ["/static/control-page.js"]

    page = ModularPage(
        "test",
        ManagedPrompt("Hi!"),
        ManagedControl(),
        js_dependencies=["/static/page-library.js"],
        js_page_modules=["/static/page.js"],
    )

    assert page.js_dependencies == [
        "/static/prompt-library.js",
        "/static/control-library.js",
        "/static/page-library.js",
    ]
    assert page.js_page_modules == [
        "/static/prompt-page.js",
        "/static/control-page.js",
        "/static/page.js",
    ]


def test_modular_page_accepts_tuple_javascript_resources():
    page = ModularPage(
        "test",
        Prompt("Hi!"),
        js_dependencies=("/static/first-library.js", "/static/second-library.js"),
        js_page_modules=("/static/first-page.js", "/static/second-page.js"),
        js_page_code=("window.first = true;", "window.second = true;"),
    )

    assert page.js_dependencies == [
        "/static/first-library.js",
        "/static/second-library.js",
    ]
    assert page.js_page_modules == [
        "/static/first-page.js",
        "/static/second-page.js",
    ]
    assert page.js_page_code == [
        "window.first = true;",
        "window.second = true;",
    ]


def test_duplicate_component_js_vars_raise():
    class CollidingPrompt(Prompt):
        def get_page_config(self):
            return {"shared_config": "prompt"}

    class CollidingControl(Control):
        macro = "control"

        def get_page_config(self):
            return {"shared_config": "control"}

    with pytest.raises(
        ValueError,
        match=("shared_config.*prompt CollidingPrompt.*control CollidingControl"),
    ):
        ModularPage("test", CollidingPrompt("Hi!"), CollidingControl())


def test_page_js_vars_cannot_override_component_js_vars():
    class ConfiguredPrompt(Prompt):
        def get_page_config(self):
            return {"shared_config": "prompt"}

    with pytest.raises(
        ValueError,
        match="shared_config.*prompt ConfiguredPrompt.*ModularPage page_config",
    ):
        ModularPage(
            "test",
            ConfiguredPrompt("Hi!"),
            page_config={"shared_config": "page"},
        )


def test_chatroom_contributes_managed_resources_not_inline_markup():
    from psynet.chatroom import ChatRoom

    page = ModularPage(
        "test",
        Prompt("Hi!"),
        chatroom=ChatRoom(room_id="room-42", show_history=True),
    )

    assert any("#chatroom-widget" in str(c) for c in page.css)
    assert {
        "room_id": "room-42",
        "channel": "modular_page_chat",
        "show_participants": False,
        "show_history": True,
        "you_label": "You",
        "you_in_list_label": "{NAME} (you)",
    }.items() <= page.page_config["chatroom_config"].items()
    assert page.js_page_modules == [
        "/static/packages/psynet/scripts/chatroom-widget.js"
    ]
    # The macro itself must be markup-only (no inline <script>/<style>) so it
    # stays contract-compliant.
    from importlib import resources

    macro = (
        resources.files("psynet")
        .joinpath("templates/macros/chatroom.html")
        .read_text(encoding="utf-8")
    )
    assert "<script" not in macro
    assert "<style" not in macro


def test_omitted_chatroom_does_not_contribute_managed_resources():
    from psynet.chatroom import ChatRoom

    page = ModularPage(
        "test",
        Prompt("Hi!"),
        chatroom=ChatRoom(room_id="room-42"),
        layout=["prompt"],
    )

    assert not any("#chatroom-widget" in str(c) for c in page.css)
    assert "chatroom_config" not in page.page_config
    assert (
        "/static/packages/psynet/scripts/chatroom-widget.js" not in page.js_page_modules
    )


def test_omitted_prompt_does_not_contribute_managed_resources():
    page = ModularPage(
        "test",
        MusicNotationPrompt("C D E F"),
        layout=["control", "buttons"],
    )

    assert page.js_dependencies == []
    assert page.js_page_modules == []
    assert page.page_config["modular_page_components"]["prompt"] is None


def test_omitted_prompt_skips_prompt_spa_markup_codes():
    page = ModularPage(
        "test",
        Prompt(Markup("<style>.hidden { color: red; }</style>")),
        layout=["control", "buttons"],
    )

    page._check_spa_template_contract(inplace_timeline_transitions=True)


def test_music_notation_prompt_uses_managed_javascript():
    page = ModularPage(
        "test",
        MusicNotationPrompt("C D E F"),
    )

    assert page.js_dependencies == [
        "/static/packages/psynet/libraries/abc-js/abcjs-basic.js"
    ]
    assert page.js_page_modules == [
        "/static/packages/psynet/scripts/music-notation-prompt.js"
    ]


def test_only_survey_js_pages_load_survey_js():
    survey_page = ModularPage(
        "test",
        Prompt("Survey"),
        SurveyJSControl({"elements": [{"type": "text", "name": "q1"}]}),
    )
    button_page = ModularPage("test", Prompt("Buttons"), PushButtonControl(["A"]))

    survey_js = "/static/scripts/survey-jquery/survey.jquery.min.js"
    assert survey_page.js_dependencies == [survey_js]
    assert survey_js not in button_page.js_dependencies


def test_modular_page_text():
    page = ModularPage("test", Prompt("Hi!"))
    assert page.plain_text == "Hi!"

    # User has provided unescaped HTML, this should be returned as is.
    page = ModularPage("test", Prompt("<strong>Hi!</strong>"))
    assert page.plain_text == "<strong>Hi!</strong>"

    page = ModularPage("test", Prompt(Markup("<strong>Hi!</strong>")))
    assert page.plain_text == "**Hi!**"

    page = ModularPage(
        "test",
        Prompt("Do you want to continue?"),
        PushButtonControl(
            choices=["Yes", "No"],
        ),
    )
    assert page.plain_text == "Do you want to continue?\n- Yes\n- No"


def test_modular_page_metadata():
    page = ModularPage(
        "test",
        Prompt("Hi!"),
        PushButtonControl(
            choices=["Yes", "No"],
        ),
    )
    metadata = page.metadata()
    assert metadata["prompt"] == page.prompt.metadata
    assert metadata["control"] == page.control.metadata


def test_unset_and_explicit_none_bot_responses():
    unset = ModularPage("test", "Hi!", PushButtonControl(["Yes"]))
    assert unset.call__get_bot_response(experiment=None, bot=None).raw_answer == "Yes"

    explicit_none = ModularPage(
        "test", "Hi!", PushButtonControl(["Yes"], bot_response=None)
    )
    response = explicit_none.call__get_bot_response(experiment=None, bot=None)
    assert response.__json__() == {"answer": None, "metadata": {}, "blobs": {}}


def test_bot_raw_answers_are_sent_like_browser_json():
    """Whole-number floats in raw answers become ints, as in the browser's JSON."""
    raw = {"flag": True, "values": (1.0, 1.5, [2.0, False]), "nested": {"x": 0.0}}
    sent = BotResponse(raw_answer=raw).__json__()["raw_answer"]
    assert sent == {"flag": True, "values": [1, 1.5, [2, False]], "nested": {"x": 0}}
    assert [type(x) for x in sent["values"][:2]] == [int, float]
    assert type(sent["flag"]) is bool and type(sent["nested"]["x"]) is int
    assert type(BotResponse(answer=1.0).__json__()["answer"]) is float


@pytest.mark.parametrize(
    "control, expected",
    [
        (PushButtonControl([3]), "3"),
        (DropdownControl([3]), "3"),
        (RadioButtonControl([3]), "3"),
        (CheckboxControl([3]), ["3"]),
    ],
)
def test_option_control_bots_answer_like_the_browser(control, expected):
    """Bots submit numeric choices as strings, as a browser does."""
    page = ModularPage("test", "Hi!", control)
    response = page.call__get_bot_response(experiment=None, bot=None)
    assert response.raw_answer == expected


@pytest.mark.parametrize(
    "control, raw_answer, answer",
    [
        (DropdownControl([1, 2, 3]), "3", 3),
        (PushButtonControl([1.5, 2]), "1.5", 1.5),
        (RadioButtonControl([1, 2]), "2", 2),
        (CheckboxControl([1, 2, 3]), ["1", "3"], [1, 3]),
        (DropdownControl([1, 2]), "", ""),
        (RadioButtonControl([1, 2]), None, None),
        (RadioButtonControl([1, 2], show_free_text_option=True), "abc", "abc"),
    ],
)
def test_option_controls_save_the_choice_the_browser_names(control, raw_answer, answer):
    """The browser's string becomes the matching choice; other answers pass through."""
    assert control.format_answer(raw_answer) == answer


@pytest.mark.parametrize(
    "raw_answer, answer",
    [
        ("78.5", 78.5),
        ("100", 100),
        ("-3", -3),
        ("2.0", 2),
        ("100.00", 100),
        ("abc", "abc"),
        ("", ""),
        ("nan", "nan"),
        ("inf", "inf"),
        ("12345678901234567890", 12345678901234567890),
        ("02139", 2139),
        ("1_000", "1_000"),
        (True, True),
    ],
)
def test_number_control_saves_numbers(raw_answer, answer):
    """A number from the browser is saved as an int or float; anything else fails validation."""
    control = NumberControl()
    saved = control.format_answer(raw_answer)
    assert saved == answer and type(saved) is type(answer)
    failed = control.validate(SimpleNamespace(answer=saved)) is not None
    assert failed == isinstance(answer, (str, bool))


@pytest.mark.parametrize(
    "answer, valid",
    [(np.int64(5), True), (np.float64(2.5), True), ("25", False), (True, False)]
    + [(float("nan"), False), (float("inf"), False)],
)
def test_number_control_validates_bot_answers(answer, valid):
    """Fixed bot answers skip ``format_answer``, so they must already be finite numbers."""
    failed = NumberControl().validate(SimpleNamespace(answer=answer)) is not None
    assert failed != valid


@pytest.mark.parametrize(
    "choices, raw_answer, answer",
    [(list(np.arange(1, 4)), "3", 3), ([np.float32(0.1)], "0.1", 0.1)],
)
def test_option_controls_save_numpy_choices_as_python_values(
    choices, raw_answer, answer
):
    control = DropdownControl(choices)
    saved = control.format_answer(raw_answer)
    assert saved == answer and type(saved) is type(answer)
    assert str(control.labels[-1]) == raw_answer


class _NoGreenControl(PushButtonControl):
    def validate(self, response, **kwargs):
        return "No green!" if response.answer == "green" else None


@pytest.fixture
def submit(db_session, monkeypatch):
    """Have a bot submit the formatted answer ``answer`` and return the outcome.

    Without ``answer``, the bot submits the page's default bot response.
    """
    experiment = get_experiment()
    redis_vars.set("launch_finished", True)

    def _submit(page, answer=NoArgumentProvided):
        timeline = Timeline(page, InfoPage("Done", time_estimate=1))
        monkeypatch.setattr(experiment, "timeline", timeline)
        bot = Bot()
        if answer is NoArgumentProvided:
            bot_response = page.call__get_bot_response(experiment, bot)
        else:
            bot_response = BotResponse(answer=answer)
        # Real bots receive the response as JSON from /participant_status and post it back.
        data = json.loads(bot_response.to_json())
        with transaction():
            result = experiment.process_response(
                participant_id=bot.id,
                raw_answer=data.get("raw_answer", NoArgumentProvided),
                answer=data.get("answer", NoArgumentProvided),
                blobs={},
                metadata={"time_taken": 0, **data["metadata"]},
                page_uuid=bot.page_uuid,
                client_ip_address="127.0.0.1",
            )
        return result.payload["submission"]

    return _submit


_CONSENTS = pytest.mark.parametrize(
    "experiment_directory", [path_to_test_experiment("consents")], indirect=True
)


@_CONSENTS
@pytest.mark.parametrize(
    "control, answer",
    [
        (PushButtonControl([0, 10]), 11),
        (PushButtonControl([1, 2]), "1"),
        (PushButtonControl([1]), True),
        (KeyboardPushButtonControl(["a"], keys=["KeyA"]), "b"),
        (_NoGreenControl(["red"]), "blue"),
        (DropdownControl(["a"]), "b"),
        (RadioButtonControl(["a"]), "free text"),
        (CheckboxControl(["a", "b"]), ["a", "c"]),
        (CheckboxControl(["a"]), "a"),
        (CheckboxControl(["a"], force_selection=True), None),
        (DropdownControl(["a"], force_selection=True), None),
    ],
)
def test_option_controls_reject_answers_outside_their_choices(submit, control, answer):
    page = ModularPage("test", "Hi!", control, time_estimate=1)
    assert submit(page, answer) == "rejected"


@_CONSENTS
def test_rejecting_an_answer_outside_the_choices_logs_a_warning(submit, caplog):
    page = ModularPage("pick", "Hi!", PushButtonControl(["a", "b"]), time_estimate=1)
    submit(page, "c")
    [record] = [r for r in caplog.records if "restrict_to_choices" in r.getMessage()]
    assert record.levelname == "WARNING"
    assert all(s in record.getMessage() for s in ["'pick'", "'c'", "['a', 'b']"])


@_CONSENTS
@pytest.mark.parametrize(
    "control, answer",
    [
        (PushButtonControl([1, 2]), 2),
        (PushButtonControl([1, 2]), None),
        (DropdownControl(["a"], force_selection=False), ""),
        (CheckboxControl(["a", "b"]), ["b"]),
        (CheckboxControl(["a"]), []),
        (RadioButtonControl(["a"], show_free_text_option=True), "free text"),
        (PushButtonControl([0, 10], restrict_to_choices=False), 11),
        (TimedPushButtonControl(["A"]), [{"eventType": "trialStart"}]),
    ],
)
def test_option_controls_accept_their_choices_and_empty_answers(
    submit, control, answer
):
    page = ModularPage("test", "Hi!", control, time_estimate=1)
    assert submit(page, answer) == "approved"


@_CONSENTS
@pytest.mark.parametrize(
    "make_page",
    [
        # CountryOfBirth overrides ModularPage.validate without calling super().
        CountryOfBirth,
        lambda: ModularPage(
            "test",
            "Hi!",
            DropdownControl(["GB", "US"]),
            validate=lambda answer: None,
            time_estimate=1,
        ),
    ],
)
def test_page_validation_cannot_accept_answers_outside_the_choices(submit, make_page):
    assert submit(make_page(), "XX") == "rejected"
    assert submit(make_page(), "GB") == "approved"


def _is_int(answer):
    return type(answer) is int


class _ShoutingPage(ModularPage):
    def format_answer(self, raw_answer, **kwargs):
        return raw_answer.upper()


class _TextOnlyPage(ModularPage):
    def format_answer(self, raw_answer, **kwargs):
        assert isinstance(raw_answer, str), "The browser submits text."
        return super().format_answer(raw_answer, **kwargs)


def _graphic(**kwargs):
    circle = Circle("dot", 50, 50, radius=5, click_to_answer=True)
    return GraphicControl(
        dimensions=[100, 100], frames=[Frame([circle], duration=1)], **kwargs
    )


@_CONSENTS
@pytest.mark.parametrize(
    "control, is_expected",
    [
        (NumberControl(), _is_int),
        (RatingControl(5), _is_int),
        (RatingControl({"low": 0.0, "high": 1.0}), _is_int),
        (SliderControl(1, 1, 3, snap_values=[1, 2, 3]), _is_int),
        (
            MultiRatingControl(RatingScale("a", 3, required=False)),
            lambda answer: answer.keys() == {"a"} and answer["a"] in {1, 2, 3, None},
        ),
        (_graphic(), lambda answer: answer["clicked_object"] == "dot"),
        (
            _graphic(auto_advance_after=1),
            lambda answer: (
                answer == {"clicked_object": None, "click_coordinates": None}
            ),
        ),
        (MonitorControl(), lambda answer: "currentScreen" in answer),
        (
            FrameSliderControl(url="x.mp4", file_type="mp4", width="1", height="1"),
            lambda answer: 0 <= answer <= 1,
        ),
    ],
)
def test_default_bot_answers_are_formatted_like_browser_answers(
    submit, control, is_expected
):
    page = ModularPage("test", "Hi!", control, time_estimate=1)
    assert submit(page) == "approved"
    assert is_expected(Response.query.one().answer)


@_CONSENTS
@pytest.mark.parametrize(
    "page_class, control, is_expected",
    [
        (_ShoutingPage, TextControl(), str.isupper),
        (_TextOnlyPage, NumberControl(), _is_int),
    ],
)
def test_default_bot_answers_go_through_page_format_answer(
    submit, page_class, control, is_expected
):
    page = page_class("test", "Hi!", control, time_estimate=1)
    assert submit(page) == "approved"
    assert is_expected(Response.query.one().answer)


@_CONSENTS
@pytest.mark.parametrize("page_class", [CountryOfBirth, MotherTongue])
def test_demography_dropdown_pages_require_an_answer(submit, page_class):
    assert submit(page_class(), None) == "rejected"


def test_option_controls_reject_choices_with_the_same_text():
    with pytest.raises(ValueError, match="same text"):
        RadioButtonControl([1, "1"])


@pytest.mark.parametrize(
    "control, answer, response",
    [
        (PushButtonControl([1, 2]), 2, None),
        (
            TimedPushButtonControl([1, 2]),
            [0.5],  # Subclasses may save press times instead of the event log.
            SimpleNamespace(
                metadata={
                    "event_log": [
                        {"eventType": "trialStart", "info": None},
                        {"eventType": "pushButtonClicked", "info": {"buttonId": "2"}},
                    ]
                }
            ),
        ),
    ],
)
def test_push_button_visualization_highlights_a_numeric_answer(
    control, answer, response
):
    html = control.visualize_response(answer=answer, response=response, trial=None)
    assert html.count("btn-success") == 1
    assert html.index("btn-success") > html.index('id="1"')


@pytest.mark.parametrize("control_class", [CheckboxControl, RadioButtonControl])
def test_choice_visualization_separates_each_input_from_its_label(control_class):
    control = control_class(choices=["a", "b"], labels=["A", "B"])
    html = control.visualize_response(answer="a", response=None, trial=None)
    assert "> <span>A</span>" in html
    assert "> <span>B</span>" in html


def test_modular_page_accepts_page_css_list():
    page = ModularPage(
        "test",
        Prompt("Hi!"),
        css=[
            "#first-marker { color: rgb(1, 2, 3); }",
            "#second-marker { color: rgb(4, 5, 6); }",
        ],
    )

    assert page.css == [
        "#first-marker { color: rgb(1, 2, 3); }",
        "#second-marker { color: rgb(4, 5, 6); }",
    ]


def test_modular_page_collects_component_css_links():
    class LinkedPrompt(Prompt):
        def get_css_links(self):
            return ["/static/prompt.css"]

    class LinkedControl(PushButtonControl):
        def get_css_links(self):
            return ["/static/control.css"]

    page = ModularPage(
        "test",
        LinkedPrompt("Hi!"),
        LinkedControl(choices=["Yes", "No"]),
        css_links=["/static/page.css"],
    )

    assert page.css_links == [
        "/static/prompt.css",
        "/static/control.css",
        "/static/page.css",
    ]


def test_get_values_and_labels():
    # int input
    values, labels = RatingScale.get_values_and_labels(5)
    assert values == [1, 2, 3, 4, 5]
    assert labels == ["1", "2", "3", "4", "5"]

    # list of floats
    values, labels = RatingScale.get_values_and_labels([0.1, 0.5, 0.9])
    assert values == [0.1, 0.5, 0.9]
    assert labels == ["0.1", "0.5", "0.9"]

    # list of strings
    values, labels = RatingScale.get_values_and_labels(["bad", "neutral", "good"])
    assert values == [1, 2, 3]
    assert labels == ["bad", "neutral", "good"]

    # dict input
    values, labels = RatingScale.get_values_and_labels({"bad": 1, "good": 2})
    assert list(values) == [1, 2]
    assert list(labels) == ["bad", "good"]


def test_push_button_renders_only_valid_attributes():
    from html.parser import HTMLParser
    from pathlib import Path

    import jinja2

    import psynet
    from psynet.modular_page import PushButton

    templates = Path(psynet.__file__).parent / "templates"
    macros = (
        jinja2.Environment(loader=jinja2.FileSystemLoader(templates))
        .get_template("macros/control.html")
        .module
    )
    button = PushButton(
        "yes", label="Yes", style="min-width: 100px", arrange_vertically=False
    )

    attributes = []

    class _Parser(HTMLParser):
        def handle_starttag(self, tag, attrs):
            attributes.extend(name for name, _ in attrs)

    _Parser().feed(str(macros.push_button(button)))
    assert attributes == ["type", "class", "id", "style", "disabled"]


def test_optional_rating_scale_bot_leaves_values_unchanged():
    scale = RatingScale("rating", 3, required=False)
    values = list(scale.values)
    for _ in range(2):
        scale.get_bot_response(experiment=None, bot=None, page=None, prompt=None)
    assert scale.values == values


def test_rating_scales_with_words_get_wider_buttons():
    assert not RatingScale("rating", 10).has_word_labels
    assert not RatingScale("rating", [0.1, 0.5]).has_word_labels
    assert RatingScale("rating", ["bad", "neutral", "good"]).has_word_labels


def test_rating_controls_mark_and_format_answers():
    both = MultiRatingControl(RatingScale("a", 3), RatingScale("b", 3, required=False))
    assert both.show_required_marks
    assert not RatingControl(3).show_required_marks
    # An empty optional scale is missing from what the browser submits.
    assert both.format_answer('{"a": 2}') == {"a": 2, "b": None}
    assert RatingControl(3).format_answer('{"rating": 1}') == 1
    # A time limit can end the page before anything was chosen.
    assert RatingControl(3).format_answer(None) is None


def test_rating_pages_do_not_load_survey_js():
    page = ModularPage("rate", "Rate this.", RatingControl(5), time_estimate=1)
    assert not any("survey" in url for url in page.js_dependencies)


def test_prompt_metadata_excludes_text():
    prompt = Prompt("Hi!")
    assert "text" not in prompt.metadata


# The following tests have been disabled because they rely on the iterated singing demo,
# but it has proved tricky to maintain compatibility between the tests and the demo.
# Long-term we should rewrite these.

# @pytest.mark.parametrize("experiment_directory", [path_to_demo("singing_iterated")], indirect=True)
# @pytest.mark.usefixtures("in_experiment_directory")
# def test_visualize_audio_prompt(trial):
#     prompt = AudioPrompt("test.url", "This is the prompt.", play_window=[1, 10])
#     assert (
#         prompt.visualize(trial)
#         == '<p>This is the prompt.</p>\n<audio controls="controls" id="visualize-audio-prompt">\n  <source src="test.url#t=1,10">\n</audio>'
#     )
#
#
# @pytest.mark.parametrize("experiment_directory", [path_to_demo("singing_iterated")], indirect=True)
# @pytest.mark.usefixtures("in_experiment_directory")
# def test_visualize_trial(trial):
#     import psynet.media
#
#     psynet.media.upload_to_local_s3(
#         local_path=resources.files("psynet") / "resources/logo.png",
#         bucket_name="s3-bucket",
#         key="key.png",
#         public_read=True,
#         create_new_bucket=True,
#     )
#     trial.origin.target_url = "target_url"
#     trial.answer = {"s3_bucket": "s3-bucket", "key": "key", "url": "url"}
#     assert (
#         trial.visualization_html
#         == '<div id="trial-visualization">\n  <h3>Prompt</h3>\n  <div id="prompt-visualization" style="background-color: white; padding: 10px; margin-top: 10px; margin-bottom: 10px; border-style: solid; border-width: 1px;"><p>Please sing back the melody to the syllable \'Ta\'.</p>\n<audio controls="controls" id="visualize-audio-prompt">\n  <source src="target_url#t=,">\n</audio></div><br>\n  <h3>Response</h3>\n  <div id="response-visualization" style="background-color: white; padding: 10px; margin-top: 10px; margin-bottom: 10px; border-style: solid; border-width: 1px;"><audio controls="controls" id="visualize-audio-response">\n  <source src="url">\n</audio></div>\n</div><div style="border-style: solid; border-width: 1px;">\n  <img src="/static/s3/s3-bucket/key.png" style="max-width: 100%;">\n</div>'
#     )
#
#     trial.answer = 0.5
#     video_slider_page = ModularPage(
#         "video_slider",
#         prompt="This is an example of a video slider page.",
#         control=VideoSliderControl(
#             url="https://psynet.s3.amazonaws.com/video-slider.mp4",
#             file_type="mp4",
#             width="400px",
#             height="400px",
#             reverse_scale=True,
#             directional=False,
#         ),
#         time_estimate=5,
#     )
#
#     assert (
#         video_slider_page.visualize(trial)
#         == '<div id="trial-visualization">\n  <h3>Prompt</h3>\n  <div id="prompt-visualization" style="background-color: white; padding: 10px; margin-top: 10px; margin-bottom: 10px; border-style: solid; border-width: 1px;"><p>This is an example of a video slider page.</p></div><br>\n  <h3>Response</h3>\n  <div id="response-visualization" style="background-color: white; padding: 10px; margin-top: 10px; margin-bottom: 10px; border-style: solid; border-width: 1px;">\n<div>\n  <p>Answer = 0.5</p>\n  <video controls="controls" id="visualize-video-slider" style="max-width: 400px;">\n    <source src="https://psynet.s3.amazonaws.com/video-slider.mp4">\n  </video>\n</div></div>\n</div>'
#     )
