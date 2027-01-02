"""
Long pages that change in every way a page can, to check which changes move
the participant back to the top.
"""

import time

from markupsafe import Markup

import psynet.experiment
from psynet.modular_page import ModularPage, RadioButtonControl
from psynet.page import InfoPage, JSPage, WaitPage
from psynet.timeline import AsyncCodeBlock, FailedValidation, Timeline


def long_html(title):
    return Markup(
        "<div><h1 id='title'>{title}</h1><a id='jump' href='#target'>Skip ahead</a>"
        "{filler}<h2 id='target'>Further down</h2>{filler}</div>"
    ).format(title=title, filler=Markup("<p>Filler paragraph.</p>") * 30)


def long_page(title, **kwargs):
    return InfoPage(long_html(title), time_estimate=1, expect_scrolling=True, **kwargs)


def trial(title):
    return JSPage(
        "trial",
        html=long_html("Loading") + Markup("<button id='answer'>Answer</button>"),
        module="/static/trials.js",
        contents={"title": title},
        time_estimate=1,
        expect_scrolling=True,
    )


def work_in_background():
    time.sleep(3)


def check_choice(answer):
    if answer == "wrong":
        return FailedValidation("Please choose the other option.")


class Exp(psynet.experiment.Experiment):
    label = "Scroll position"

    timeline = Timeline(
        long_page("First page"),
        long_page("Second page"),
        AsyncCodeBlock(
            work_in_background,
            wait=True,
            expected_wait=3,
            check_interval=1.0,
            cpu_heavy=False,
        ),
        long_page("Page after the wait"),
        ModularPage(
            "choice",
            prompt=long_html("Choice page"),
            control=RadioButtonControl(["wrong", "right"], ["Wrong", "Right"]),
            time_estimate=1,
            validate=check_choice,
            expect_scrolling=True,
        ),
        long_page(
            "Page that scrolls itself",
            js_page_code="document.getElementById('target').scrollIntoView();",
        ),
        trial("Trial one"),
        trial("Trial two"),
        long_page("Page before the waiting pages"),
        # As when a loop shows a waiting page again until something is ready.
        WaitPage(6, content=long_html("Waiting page")),
        WaitPage(6, content=long_html("Next waiting page")),
        long_page("Last page"),
    )
