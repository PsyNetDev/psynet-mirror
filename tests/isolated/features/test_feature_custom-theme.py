import time

import pytest
from selenium.webdriver.common.by import By

from psynet.pytest_psynet import (
    bot_class,
    click_finish_button,
    next_page,
    path_to_demo_feature,
)

PYTEST_BOT_CLASS = bot_class()


@pytest.mark.parametrize(
    "experiment_directory", [path_to_demo_feature("custom_theme")], indirect=True
)
@pytest.mark.usefixtures("launched_experiment")
class TestExp(object):
    def test_exp(self, bot_recruits, db_session):
        for i, bot in enumerate(bot_recruits):
            driver = bot.driver

            # Page 0
            time.sleep(1)

            # Content emitted before <!doctype html> would silently put every
            # participant page into quirks mode.
            assert driver.execute_script("return document.compatMode") == "CSS1Compat"

            # The default theme ships as a cacheable stylesheet.
            assert driver.execute_script(
                "return [...document.styleSheets].some("
                "  (s) => (s.href || '').includes('participant.css'))"
            )

            # Experiment-supplied CSS must still win over the defaults.
            # The button takes its color from a token set in static/theme.css.
            button = driver.find_element(By.ID, "next-button")
            accent = "rgba(31, 107, 79, 1)"
            assert button.value_of_css_property("background-color") == accent

            body = driver.find_element(By.TAG_NAME, "body")
            pale_green = "rgba(238, 245, 241, 1)"
            assert body.value_of_css_property("background-color") == pale_green

            next_page(driver, "next-button")
            click_finish_button(driver)
