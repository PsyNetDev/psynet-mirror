"""The menu that PsyNet's base/dashboard.html draws around each dashboard page."""

import re

import pytest
from flask import render_template

from tests.isolated.test_template_escaping import app, pytestmark  # noqa: F401


def _menu(app, path):  # noqa: F811
    with app.test_request_context(path):
        html = render_template("base/dashboard.html")
    current = re.findall(r'<a [^>]*aria-current="page"[^>]*>\s*([^<]+?)\s*</a>', html)
    return html, current


@pytest.mark.parametrize(
    "path, title",
    [
        ("/dashboard/timeline", "Timeline"),
        ("/dashboard/monitoring", "Networks"),
    ],
)
def test_menu_marks_only_the_current_page(app, path, title):  # noqa: F811
    _, current = _menu(app, path)
    assert current == [title]


def test_login_page_has_no_menu(app):  # noqa: F811
    html, current = _menu(app, "/dashboard/login")
    assert "dashboard-navigation" not in html
    assert current == []
