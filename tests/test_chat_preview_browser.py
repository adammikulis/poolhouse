"""The preview runs generated HTML in an opaque frame with no app or network access."""
from __future__ import annotations

import base64
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from poolhouse.fleet.page_security import PAGE_HEADERS


@pytest.mark.slow
def test_preview_runs_local_scripts_and_blocks_escaping_requests(browser_owner):
    source = (Path(__file__).resolve().parents[1] / 'src/poolhouse/fleet/web/components/chat-preview.html').read_text()
    html = '''<!doctype html><select id="preview-output"><option value="public">public</option></select><div id="html-preview"></div><button id="preview-toggle"></button>
        <button id="preview-refresh"></button><span id="preview-status"></span>
        <iframe id="preview-frame" sandbox="allow-scripts" referrerpolicy="no-referrer"></iframe>
        <script>window.fleetModel = {api: async () => ({ok:false}), uuid: () => crypto.randomUUID(), sessionContext: () => 0}</script>''' + source
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            for name, value in PAGE_HEADERS.items():
                self.send_header(name, value)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.end_headers()
            self.wfile.write(html.encode())

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with browser_owner.pages() as page:
            page.goto(f'http://127.0.0.1:{server.server_port}/')
            asset = base64.b64encode(b'document.body.dataset.external="yes"; window.CONFIG="harmless-test-value"').decode()
            level = base64.b64encode(b'{"level":7}').decode()
            page.evaluate('''data => {
                const chat = {querySelector: selector => document.querySelector(selector)};
                window.preview = new ChatPreview(chat); preview.render(data);
            }''', {'html': '''<html><body><script src="app.js"></script>
                <img src="/ui/secret"><script>document.body.dataset.inline="yes";
                fetch('/ui/secret', {credentials:'include'}).catch(()=>{});
                fetch('level.json').then(r=>r.json()).then(v=>document.body.dataset.level=v.level);</script></body></html>''',
                   'assets': [{'path': 'app.js', 'type': 'text/javascript', 'data': asset}, {'path': 'level.json', 'type': 'application/json', 'data': level}]})
            frame = page.frame_locator('#preview-frame')
            from playwright.sync_api import expect
            expect(frame.locator('body')).to_have_attribute('data-external', 'yes')
            expect(frame.locator('body')).to_have_attribute('data-inline', 'yes')
            expect(frame.locator('body')).to_have_attribute('data-level', '7')
            frame.locator('body').evaluate("() => { location.href = '/leak?value=harmless-test-value' }")
            page.wait_for_timeout(200)
            assert '/ui/secret' not in seen and not any(path.startswith('/leak') for path in seen)
            assert page.locator('#preview-frame').get_attribute('sandbox') == 'allow-scripts'
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_output_change_discards_an_old_response(browser_owner):
    source = (Path(__file__).resolve().parents[1] / 'src/poolhouse/fleet/web/components/chat-preview.html').read_text()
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
