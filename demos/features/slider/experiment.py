import json

from markupsafe import Markup

import psynet.experiment
from psynet.modular_page import ModularPage, SliderControl
from psynet.page import DebugResponsePage
from psynet.timeline import Timeline, join


def show_settings(settings):
    return Markup(
        "<details class='psynet-details'><summary>Settings</summary><pre>{}</pre></details>"
    ).format(json.dumps(settings, indent=4))


def make_example(title, args):
    prompt = Markup(
        """
        <h3>{title}</h3>
        <dl class="slider-demo-values">
            <div><dt>Slider position</dt><dd id="slider-raw-value">–</dd></div>
            <div><dt>Answer</dt><dd id="slider-output-value">–</dd></div>
            <div><dt>Phase</dt><dd id="phase">–</dd></div>
            <div><dt>Random wrap</dt><dd id="random-wrap">–</dd></div>
        </dl>
        {settings}
        """
    ).format(title=title, settings=show_settings(args))

    return join(
        ModularPage(
            "slider_page",
            prompt,
            control=SliderControl(**args),
            time_estimate=5,
            js_page_modules=["/static/slider-debug.js"],
            css_links=["/static/slider-debug.css"],
        ),
        DebugResponsePage(),
    )


example_1 = {
    "start_value": 15,
    "min_value": 10,
    "max_value": 20,
    "n_steps": 11,
    "snap_values": None,
    "minimal_interactions": 3,
    "random_wrap": False,
}

example_2 = {
    "start_value": 15,
    "min_value": 10,
    "max_value": 20,
    "n_steps": 11,
    "snap_values": None,
    "minimal_interactions": 3,
    "random_wrap": True,
}
# TODO reverse direction

example_3 = {
    "start_value": 10,
    "min_value": 5,
    "max_value": 15,
    "n_steps": 100,
    "snap_values": None,
    "minimal_interactions": 3,
    "input_type": "circular_slider",
    "random_wrap": False,
}

example_4 = {
    "start_value": 10,
    "min_value": 5,
    "max_value": 15,
    "n_steps": 100,
    "snap_values": None,
    "minimal_interactions": 3,
    "input_type": "circular_slider",
    "random_wrap": True,
}

example_5 = {
    "start_value": 0.5,
    "min_value": 0.1,
    "max_value": 0.9,
    "n_steps": 48,
    "snap_values": None,
    "minimal_interactions": 5,
    "input_type": "circular_slider",
    "random_wrap": True,
}

example_6 = {
    "start_value": 15,
    "min_value": 10,
    "max_value": 20,
    "n_steps": 1000,
    "snap_values": [10, 11, 12, 13, 14, 15, 20],
    "minimal_interactions": 0,
}


class CustomExp(psynet.experiment.Experiment):
    label = "Slider demo"
    timeline = Timeline(
        make_example("A slider from 10 to 20 with 11 steps", example_1),
        make_example("The same slider, wrapped at a random point", example_2),
        make_example("A circular slider", example_3),
        make_example("A circular slider, wrapped at a random point", example_4),
        make_example("A finer circular slider, wrapped at a random point", example_5),
        make_example("A slider that snaps to chosen values", example_6),
    )
