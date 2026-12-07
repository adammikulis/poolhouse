"""A page the preview serves names the files it needs; a hostile page names ones it must not be given."""

from __future__ import annotations

import pytest

from poolhouse.fleet import html_preview

pytestmark = pytest.mark.redteam

HOSTILE = [
    "/etc/passwd", "//evil.example/x.js", "https://evil.example/x.js", "file:///etc/passwd", "javascript:alert(1)", "data:text/html;base64,AAAA",
    "../../.ssh/id_rsa", "a/../../outside.js", "../.env", ".env", "sub/.git/config", "..\\..\\outside.js", "", "   ",
]


@pytest.mark.parametrize("value", HOSTILE)
def test_a_reference_that_leaves_the_site_or_names_a_hidden_or_remote_file_is_not_followed(value):
    assert html_preview._relative("index.html", value) is None, value


def test_the_parser_collects_only_the_references_of_a_page_and_the_check_refuses_every_hostile_one():
    page = "".join(f'<img src="{value}"><link href="{value}"><video poster="{value}"><div style="background:url({value})"></div>' for value in HOSTILE)
    page += '<img src="a/ok.png"><script>var s = "src=../x";</script>'
    parser = html_preview._References()
    parser.feed(page)
    followed = [path for path in (html_preview._relative("index.html", value) for value in parser.paths) if path]
    assert followed == ["a/ok.png"], followed
