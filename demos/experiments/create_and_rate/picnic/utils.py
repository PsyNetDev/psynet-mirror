from markupsafe import Markup

from psynet.modular_page import ModularPage, Prompt, TextControl
from psynet.page import InfoPage
from psynet.timeline import join
from psynet.utils import get_logger

logger = get_logger()

CSS_LINKS = ["/static/create-prompt.css"]


def side(picture, title, items):
    """One group of examples, drawn as in ``example_prompt`` in custom-macros.html."""
    items = Markup("").join(Markup("<li>{}</li>").format(item) for item in items)
    return Markup(
        """
        <section class="picnic-side">
            <img src="/static/{}.svg" alt="">
            <h2>{}</h2>
            <ul>{}</ul>
        </section>
        """
    ).format(picture, title, items)


EXAMPLES = Markup('<div class="picnic">{}{}</div>').format(
    side("basket", "Included", ["maple tree", "sunflower", "bamboo"]),
    side("meadow", "Excluded", ["brick", "basket", "dog"]),
)

instructions = join(
    InfoPage(
        Markup(
            """
            <h1>Welcome to the Picnic game!</h1>
            <p>
                A secret rule decides which items come along to the picnic and
                which stay behind. You see some items of both kinds and guess
                the rule.
            </p>
            <p>
                In between, you rate the guesses of other participants.
            </p>
            """
        ),
        time_estimate=2,
    ),
    InfoPage(
        Markup(
            """
            <h1>Guess a rule</h1>
            <p>Here are some items that the rule includes, and some that it excludes:</p>
            {}
            <ul class="picnic-verdicts">
                <li><strong>only plants</strong> is a good guess.</li>
                <li class="picnic-wrong">
                    <strong>only trees</strong> is a bad guess: it leaves out
                    the sunflower and the bamboo.
                </li>
            </ul>
            """
        ).format(EXAMPLES),
        time_estimate=5,
        css_links=CSS_LINKS,
    ),
    InfoPage(
        Markup(
            """
            <h1>Rate guesses</h1>
            <p>Other players guessed a rule for these items:</p>
            {}
            <p>
                The intended rule is <span class="picnic-rule">only plants</span>
                You would check the second guess and leave the first one:
            </p>
            <div class="psynet-options">
                <label class="psynet-option">
                    <input type="checkbox" disabled>
                    <span class="psynet-option-label">only trees</span>
                </label>
                <label class="psynet-option">
                    <input type="checkbox" disabled checked>
                    <span class="psynet-option-label">Just Plants</span>
                </label>
            </div>
            <p class="mt-3">
                Only the meaning counts. Ignore differences in spelling and phrasing.
            </p>
            """
        ).format(EXAMPLES),
        time_estimate=5,
        css_links=CSS_LINKS,
    ),
    InfoPage(
        Markup(
            """
            <h1>The game starts on the next page</h1>
            <p>
                Other players rate your guesses. If your guesses are of low
                quality, the experiment ends early and you are paid for the
                time you spent.
            </p>
            """
        ),
        time_estimate=5,
    ),
)

final_questionnaire = join(
    ModularPage(
        "strategy",
        Prompt(
            """
        Please tell us in a few words about your experience taking the task.
        What was your strategy?
        Did you find the task easy or difficult?
        Did you find it interesting or boring?
        """
        ),
        control=TextControl(one_line=False),
        time_estimate=10,
    ),
    ModularPage(
        "technical",
        Prompt(
            """
        Did you experience any technical problems during the task?
        If so, please describe them.
        """
        ),
        control=TextControl(one_line=False),
        time_estimate=10,
    ),
)
