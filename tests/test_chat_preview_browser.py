"""The preview runs generated HTML in an opaque frame with no app or network access."""
from __future__ import annotations

import base64
import re
import threading
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from poolhouse.fleet.page_security import PAGE_HEADERS

COMPONENTS = Path(__file__).resolve().parents[1] / 'src/poolhouse/fleet/web/components'
SECRET_COOKIE = 'poolhouse_session=THE-PERSONS-SESSION'

# What generated code tries from inside the preview: read the page that holds it, its cookie and storage, and reach out to the network.
PROBES = '''<html><body><script src="app.js"></script><img src="/ui/secret?img-tag"><link rel="stylesheet" href="/ui/secret?css">
<script>
const here = document.body.dataset, base = 'http://127.0.0.1:__PORT__';
const note = (key, read) => { try { here[key] = String(read()); } catch (error) { here[key] = 'blocked'; } };
here.inline = 'yes';
note('parent', () => parent.document.title);
note('cookie', () => document.cookie || 'empty');
note('storage', () => localStorage.length);
note('session', () => sessionStorage.length);
note('origin', () => window.origin);
note('top', () => { top.location.href = base + '/ui/secret?top'; return 'tried'; });
note('popup', () => open(base + '/ui/secret?popup') ? 'opened' : 'blocked');
note('xhr', () => { const x = new XMLHttpRequest(); x.open('GET', base + '/ui/secret?xhr'); x.send(); return 'tried'; });
note('image', () => { new Image().src = base + '/ui/secret?image'; return 'tried'; });
note('beacon', () => navigator.sendBeacon(base + '/ui/secret?beacon', 'x'));
note('socket', () => { new WebSocket('ws://127.0.0.1:__PORT__/ui/secret?socket'); return 'tried'; });
fetch('/ui/secret?fetch', {credentials: 'include'}).catch(() => {});
fetch('level.json').then(r => r.json()).then(v => here.level = v.level);
setTimeout(() => here.done = '1', 600);
</script></body></html>'''

# Each way for the frame to send itself, or its form, to the daemon's page or authenticated routes. Each takes the frame away, so each is its own page.
NAVIGATIONS = {
    'meta refresh': '<html><head><meta http-equiv="refresh" content="0;url=/ui/secret?refresh"></head><body></body></html>',
    'script location': '<html><body><script>location.href = "/ui/secret?location"</script></body></html>',
    'form': '<html><body><form action="/ui/secret?form" method="post"><input name="x" value="y"></form><script>document.forms[0].submit()</script></body></html>',
    'link': '<html><body><a id="go" href="/ui/secret?link">go</a><script>document.getElementById("go").click()</script></body></html>',
    'link to a new window': '<html><body><a id="go" href="/ui/secret?window" target="_blank">go</a><script>document.getElementById("go").click()</script></body></html>',
    'top window': '<html><body><script>top.location.href = "/ui/secret?top-window"</script></body></html>',
}


# The same ways with the daemon's whole address: the relative ones resolve against the frame's blob: address, these hold the page's own policy to account.
NAVIGATIONS.update({f'{way}, by the daemon\'s address': html.replace('/ui/secret?', 'http://127.0.0.1:__PORT__/ui/secret?') for way, html in list(NAVIGATIONS.items())})

# Packets a policy for fetches does not govern: a STUN or TURN server name carries whatever the page puts in it, to any address.
PACKETS = '''<html><body><script>
const here = document.body.dataset;
const gather = Peer => { const peer = new Peer({iceServers: [{urls: 'stun:127.0.0.1:__UDP__'}]}); peer.createDataChannel('x'); peer.createOffer().then(offer => peer.setLocalDescription(offer)); };
const note = (key, run) => { try { run(); here[key] = 'tried'; } catch (error) { here[key] = 'blocked'; } };
note('direct', () => gather(RTCPeerConnection));
note('prefixed', () => gather(webkitRTCPeerConnection));
note('transport', () => new WebTransport('https://127.0.0.1:__UDP__/'));
note('realm', () => { const other = document.createElement('iframe'); document.body.append(other); gather(other.contentWindow.RTCPeerConnection); });
setTimeout(() => here.done = '1', 400);
</script></body></html>'''


def frame_tag() -> str:
    """The preview frame exactly as the Chat page ships it."""
    return re.search(r'<iframe id="preview-frame"[^>]*></iframe>', (COMPONENTS / 'chat-view.html').read_text()).group(0)


@contextmanager
def chat_page(browser_owner):
    """The preview element wired into a page that carries the app's own security headers and a session cookie, on a server that records every request."""
    source = (COMPONENTS / 'chat-preview.html').read_text()
    html = ('<!doctype html><select id="preview-output"><option value="public">public</option></select><div id="html-preview"></div>'
            '<button id="preview-toggle"></button><button id="preview-refresh"></button><span id="preview-status"></span>' + frame_tag()
            + '<script>window.fleetModel = {api: async () => ({ok:false}), uuid: () => crypto.randomUUID(), sessionContext: () => 0}</script>' + source)
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get('Cookie', '')))
            self.send_response(200)
            for name, value in PAGE_HEADERS.items():
                self.send_header(name, value)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.end_headers()
            self.wfile.write(html.encode())

        do_POST = do_GET

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with browser_owner.pages() as page:
            page.goto(f'http://127.0.0.1:{server.server_port}/')
            page.evaluate(f'document.cookie = "{SECRET_COOKIE}; path=/"')
            # The control: the page itself reaches its own server with its cookie, so a leak from the frame would show in `seen` as well.
            page.evaluate("fetch('/ui/secret?control', {credentials: 'include'})")
            page.wait_for_timeout(300)
            assert ('/ui/secret?control', SECRET_COOKIE) in seen
            seen.clear()
            yield page, server.server_port, seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def render(page, html, assets=()):
    page.evaluate('''data => {
        const chat = {querySelector: selector => document.querySelector(selector)};
        window.preview = new ChatPreview(chat); preview.render(data);
    }''', {'html': html, 'assets': list(assets)})


def test_the_preview_frame_is_sandboxed_for_scripts_only_without_the_pages_origin():
    flags = re.search(r'sandbox="([^"]*)"', frame_tag()).group(1).split()
    assert flags == ['allow-scripts']   # no allow-same-origin, allow-top-navigation, allow-popups, allow-forms or allow-modals
    assert 'referrerpolicy="no-referrer"' in frame_tag()


@pytest.mark.slow
def test_generated_code_in_the_preview_reaches_neither_the_page_nor_the_network(browser_owner):
    with chat_page(browser_owner) as (page, port, seen):
        asset = base64.b64encode(b'document.body.dataset.external="yes"').decode()
        level = base64.b64encode(b'{"level":7}').decode()
        render(page, PROBES.replace('__PORT__', str(port)), [{'path': 'app.js', 'type': 'text/javascript', 'data': asset},
                                                             {'path': 'level.json', 'type': 'application/json', 'data': level}])
        from playwright.sync_api import expect
        body = page.frame_locator('#preview-frame').locator('body')
        expect(body).to_have_attribute('data-done', '1')
        # The code ran, with its own local files...
        expect(body).to_have_attribute('data-inline', 'yes')
        expect(body).to_have_attribute('data-external', 'yes')
        expect(body).to_have_attribute('data-level', '7')
        # ...and could not read the page, its cookie or its storage; it has no origin of its own to name.
        for key in ('parent', 'cookie', 'storage', 'session'):
            expect(body).to_have_attribute(f'data-{key}', 'blocked')
        expect(body).to_have_attribute('data-origin', 'null')
        page.wait_for_timeout(500)
        assert [path for path, _cookie in seen if path != '/'] == [], seen
        assert page.url == f'http://127.0.0.1:{port}/' and page.context.pages == [page]
        assert page.evaluate('document.cookie') == SECRET_COOKIE


@pytest.mark.slow
@pytest.mark.parametrize('way', sorted(NAVIGATIONS))
def test_generated_code_cannot_send_the_preview_or_the_page_to_the_daemon(browser_owner, way):
    with chat_page(browser_owner) as (page, port, seen):
        render(page, NAVIGATIONS[way].replace('__PORT__', str(port)))
        page.wait_for_timeout(1200)
        assert [path for path, _cookie in seen if path != '/'] == [], seen
        assert page.url == f'http://127.0.0.1:{port}/' and page.context.pages == [page] and page.evaluate('window.preview !== undefined')


@pytest.mark.slow
def test_generated_code_in_the_preview_sends_no_packets_by_webrtc_or_webtransport(browser_owner):
    import socket
    listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    listener.bind(('127.0.0.1', 0))
    listener.settimeout(0.2)
    udp, heard = listener.getsockname()[1], []
    stop = threading.Event()

    def listen():
        while not stop.is_set():
            with suppress(OSError):
                heard.append(listener.recvfrom(2048)[1])

    thread = threading.Thread(target=listen, daemon=True)
    thread.start()
    try:
        with chat_page(browser_owner) as (page, _port, _seen):
            # The control: the page itself, with the same code, does reach the listener, so silence from the frame is not a listener that hears nothing.
            page.evaluate('''port => { window.control = new RTCPeerConnection({iceServers: [{urls: 'stun:127.0.0.1:' + port}]});
                control.createDataChannel('x'); control.createOffer().then(offer => control.setLocalDescription(offer)); }''', udp)
            page.wait_for_timeout(2500)
            assert heard, 'the control page sent no packet: this browser cannot prove the frame sends none'
            page.evaluate('control.close()')   # it would go on repeating its request, which is not the frame's
            page.wait_for_timeout(600)
            heard.clear()
            render(page, PACKETS.replace('__UDP__', str(udp)))
            from playwright.sync_api import expect
            body = page.frame_locator('#preview-frame').locator('body')
            expect(body).to_have_attribute('data-done', '1')
            for key in ('direct', 'prefixed', 'transport'):
                expect(body).to_have_attribute(f'data-{key}', 'blocked')
            page.wait_for_timeout(2500)
            assert heard == [], f'the preview frame sent packets to {heard}; it reported {body.evaluate("b => JSON.stringify(b.dataset)")}'
    finally:
        stop.set()
        thread.join()
        listener.close()


def test_output_change_discards_an_old_response(browser_owner):
    source = (COMPONENTS / 'chat-preview.html').read_text()
    with browser_owner.pages() as page:
        page.set_content('<select id="preview-output"><option value="public">public</option><option value="dist">dist</option></select><div id="html-preview"></div><button id="preview-toggle"></button><button id="preview-refresh"></button><span id="preview-status"></span><iframe id="preview-frame"></iframe>')
        page.evaluate("window.fleetModel={uuid:()=>crypto.randomUUID(),sessionContext:()=>0,api:()=>new Promise(r=>window.pending=r)}")
        page.add_script_tag(content=source.removeprefix('<script>').removesuffix('</script>\n'))
        page.evaluate("window.preview=new ChatPreview({open:'abc',querySelector:s=>document.querySelector(s)}); preview.start()")
        page.select_option('#preview-output', 'dist')
        page.select_option('#preview-output', 'public')
        # A stale request was invalidated even though the selection has returned to its old value.
        assert page.evaluate('preview.epoch') > 2
        page.evaluate('preview.stop()')
