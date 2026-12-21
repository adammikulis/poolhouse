"""The page draws the join code another device scans: its QR symbols match a reference encoder's, and a join link reads back."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMPONENTS = ROOT / 'src/poolhouse/fleet/web/components'
VECTORS = json.loads((ROOT / 'tests/fixtures/qr-vectors.json').read_text(encoding='utf-8'))['symbols']

pytestmark = pytest.mark.slow


def _script(name):
    return (COMPONENTS / f'{name}.html').read_text(encoding='utf-8').split('<script>', 1)[1].rsplit('</script>', 1)[0]


@pytest.fixture
def page(browser_owner):
    with browser_owner.pages() as page:
        page.set_content('<body></body>')
        page.evaluate("window.fleetModel={el:(t,a={},...k)=>{const n=document.createElement(t);for(const[x,v]of Object.entries(a))n.setAttribute(x,v);n.append(...k.flat().filter(Boolean));return n;}}")
        page.add_script_tag(content=_script('qr-code'))
        yield page


@pytest.mark.parametrize('vector', VECTORS, ids=lambda v: f"v{v['version']}-mask{v['mask']}")
def test_symbol_matches_the_reference_encoder(page, vector):
    rows = page.evaluate('([t, m]) => fleetModel.qrSymbol(t, m).map(r => r.map(c => c ? "1" : "0").join(""))',
                         [vector['text'], vector['mask']])
    assert rows == vector['rows']


def test_the_chosen_mask_is_one_of_the_eight_valid_symbols(page):
    text = VECTORS[0]['text']
    chosen = page.evaluate('t => JSON.stringify(fleetModel.qrSymbol(t))', text)
    assert chosen in page.evaluate('t => [0,1,2,3,4,5,6,7].map(m => JSON.stringify(fleetModel.qrSymbol(t, m)))', text)
    svg = page.evaluate('t => { const s = fleetModel.qrCode(t, "Join code"); document.body.append(s); return [s.getAttribute("aria-label"), s.getAttribute("viewBox")]; }', text)
    assert svg == ['Join code', '-4 -4 41 41']


def test_too_long_a_text_is_refused_with_a_sentence(page):
    said = page.evaluate('() => { try { fleetModel.qrSymbol("x".repeat(400)); return ""; } catch (e) { return e.message; } }')
    assert said == 'That text is too long for a QR code here.'


def test_a_join_link_and_a_typed_line_read_back(page):
    page.add_script_tag(content=_script('pool-actions'))
    link = page.evaluate('() => fleetModel.joinLink("192.0.2.20:8771", {code: "K7Q2 M9XD"})')
    assert link == 'poolhouse://join?address=192.0.2.20%3A8771&code=K7Q2%20M9XD'
    assert page.evaluate('l => fleetModel.readJoin(l)', link) == {'address': '192.0.2.20:8771', 'code': 'K7Q2 M9XD', 'fingerprint': ''}
    assert page.evaluate('() => fleetModel.readJoin("192.0.2.20 K7Q2-M9XD")') == {'address': '192.0.2.20', 'code': 'K7Q2-M9XD', 'fingerprint': ''}
    open_pool = page.evaluate('() => fleetModel.readJoin(fleetModel.joinLink("192.0.2.20", {fingerprint: "ab".repeat(32)}))')
    assert open_pool == {'address': '192.0.2.20', 'code': '', 'fingerprint': 'ab' * 32}
    assert page.evaluate('() => [fleetModel.readJoin("hello"), fleetModel.readJoin("https://example.com/?address=x")]') == [None, None]
