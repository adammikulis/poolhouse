"""The phone's own page wears the web UI's colours: each token `app/phone/phone.css` declares is read out of the web UI's own files
and compared, for the light theme and the dark one.

The phone shows the computer's pages themselves once it is linked; only the page it shows without a computer (linking, the model
on the phone) is the app's own, and it repeats the tokens because it cannot load the computer's files. This test keeps the two the
same: a theme change on the web fails here until the phone's page has it too.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "poolhouse" / "fleet" / "web"
PAGE = ROOT / "app" / "phone" / "phone.css"


def block(css: str, selector: str) -> dict[str, str]:
    """The custom properties of the first rule whose selector list is exactly ``selector`` (at any indentation)."""
    match = re.search(r"(?m)^\s*" + re.escape(selector) + r"\s*\{(.*?)\}", css, re.S)
    assert match, f"no rule {selector!r}"
    return {name: value.strip() for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", match.group(1))}


def web_themes() -> dict[str, dict[str, str]]:
    css = (WEB / "foundation.css").read_text(encoding="utf-8")
    light = block(css, ':root, :root[data-theme="light"]')
    return {"light": light, "dark": {**light, **block(css, ':root[data-theme="dark"]')}}


def page_themes() -> dict[str, dict[str, str]]:
    css = PAGE.read_text(encoding="utf-8")
    light = block(css, ":root")
    dark_rule = re.search(r"@media \(prefers-color-scheme: dark\)\s*\{(.*?)\n\}", css, re.S)
    assert dark_rule, "the phone's page has no dark theme"
    return {"light": light, "dark": {**light, **block(dark_rule.group(1), ":root")}}


def test_every_colour_of_both_themes_is_the_web_ui_colour_of_the_same_token():
    web, page = web_themes(), page_themes()
    for theme in ("light", "dark"):
        declared = {name: value for name, value in page[theme].items() if name.startswith("--poolhouse-")}
        assert len(declared) >= 15, f"{theme}: the page declares too few of the web's tokens"
        wrong = {name: (value, web[theme].get(name)) for name, value in declared.items() if value.lower() != (web[theme].get(name) or "").lower()}
        assert not wrong, f"{theme}: (page, web) differ for {wrong}"


def test_the_page_uses_no_colour_it_did_not_take_from_the_web():
    """A colour written into a rule, not a token, would drift from the web UI unnoticed."""
    css = PAGE.read_text(encoding="utf-8")
    rules = re.sub(r"(?s):root\s*\{.*?\}", "", css)
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b", rules), "a rule of the phone's page names a colour of its own"
