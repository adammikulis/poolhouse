"""Operational pages share spacing, readable navigation and accessible route headings."""
import pytest
from browser_expect import expect
from test_studio_canvas_browser import studio_browser  # noqa: F401 (fixture)

from poolhouse.fleet.themes import PRESETS
from tests.kit.daemon import Serving

pytestmark = pytest.mark.slow


@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('width', [1600, 390])
def test_operational_pages_share_shell_without_redundant_titles(tmp_path, studio_browser, theme, width):  # noqa: F811
    served = Serving(tmp_path)
    served.ui.settings.setup_done = True
    with studio_browser() as page:
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        try:
            page.set_viewport_size({'width': width, 'height': 1000})
            page.goto(f'http://127.0.0.1:{served.port}/ui/#tools')
            page.wait_for_function('() => !!fleetModel.preferences.resolved_theme')
            page.evaluate('theme => fleetModel.setPreferences({...fleetModel.preferences,resolved_theme:theme})', PRESETS[theme])
            nav = page.get_by_role('navigation', name='Main navigation')
            gaps = []
            for group, route, label, heading in [('#nav-settings', 'tools', 'Tools', 'Tools'), ('#nav-tabs a[data-workspace=studio]', 'knowledge', 'Graph', 'Graph inspector'),
                                                 ('#nav-settings', 'history', 'Activity', 'Activity'), ('#nav-settings', 'projects', 'Projects', 'Projects'),
                                                 ('#nav-tabs a[data-workspace=jobs]', 'jobs', 'Jobs', 'Jobs')]:
                page.click(group)
                page.get_by_role('navigation', name='Workspace pages').get_by_role('link', name=label, exact=True).click()
                shell = page.locator(f'{route}-view .page-shell')
                expect(shell).to_be_visible()
                expect(page.get_by_role('heading', name=heading, exact=True, level=1)).to_have_count(1)
                title = shell.locator('.page-heading h1')
                assert title.evaluate('node => getComputedStyle(node).clipPath') == 'inset(50%)'
                assert title.bounding_box()['height'] == 1
                gaps.append(shell.evaluate('node => getComputedStyle(node).paddingLeft'))
                assert page.locator('#workspace').evaluate('node => getComputedStyle(node).paddingLeft') == '0px'
                assert shell.locator('h2').count() > 0
                if route in {'tools', 'knowledge', 'projects'}:
                    assert shell.locator(':is(.workspace-card, .panel) > h2').first.evaluate('node => getComputedStyle(node).fontSize') == '17px'
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                if route == 'knowledge':
                    page.screenshot(path=str(tmp_path / f'action-graph-{theme}-{width}.png'))
            nav.get_by_role('link', name='Pool', exact=True).click()
            pool = page.locator('pool-view .page-shell')
            expect(pool).to_be_visible()
            gaps.append(pool.evaluate('node => getComputedStyle(node).paddingLeft'))
            assert len(set(gaps)) == 1
            page.wait_for_function('''() => { const label = document.querySelector('.rail-link span');
                return label && parseFloat(getComputedStyle(label).fontSize) >= 11; }''')
            page.wait_for_function('''() => { const link = document.querySelector('.context-link');
                return link && parseFloat(getComputedStyle(link).fontSize) >= 13; }''')
            assert page.locator('.rail-link').evaluate_all('''nodes => nodes.every(node => {
                const box = node.getBoundingClientRect();
                return [...node.querySelectorAll('span')].every(label => {
                    const text = label.getBoundingClientRect();
                    return !text.width || text.left >= box.left && text.right <= box.right;
                });
            })''')
            assert not errors
        finally:
            served.close()


def test_navigation_labels_and_short_window_keyboard_reachability(tmp_path, studio_browser):  # noqa: F811
    served = Serving(tmp_path)
    served.ui.settings.setup_done = True
    with studio_browser() as page:
        try:
            page.set_viewport_size({'width': 780, 'height': 420})
            page.goto(f'http://127.0.0.1:{served.port}/ui/#tools')
            nav = page.get_by_role('navigation', name='Main navigation')
            nav.get_by_role('link', name='Studio', exact=True).click()
            pages = page.get_by_role('navigation', name='Workspace pages')
            for label in ['Training', 'Worlds', 'Evaluation', 'Datasets']:
                expect(pages.get_by_role('link', name=label, exact=True)).to_be_visible()
            expect(page.locator('#nav-jobs')).to_have_attribute('aria-label', 'Training runs: 0 running · 0 queued')
            first = nav.get_by_role('link', name='Chat', exact=True)
            first.focus()
            page.evaluate('''() => { const focused=document.activeElement;
                document.querySelector('fleet-nav').paint(fleetModel.route);
                if (document.activeElement !== focused) throw Error('Navigation refresh lost focus'); }''')
            for _ in range(20):
                if page.locator('#nav-settings').evaluate('node => node === document.activeElement'):
                    break
                page.keyboard.press('Tab')
            expect(page.locator('#nav-settings')).to_be_focused()
            bounds = page.locator('#nav-settings').bounding_box()
            assert bounds['y'] >= 0 and bounds['y'] + bounds['height'] <= 420
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        finally:
            served.close()

@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('size', [(1440, 900), (390, 844), (1024, 420)])
def test_operational_action_controls_share_geometry_and_keyboard_focus(tmp_path, studio_browser, theme, size):  # noqa: F811
    served = Serving(tmp_path)
    served.ui.settings.setup_done = True
    with studio_browser() as page:
        try:
            page.set_viewport_size({'width': size[0], 'height': size[1]})
            page.goto(f'http://127.0.0.1:{served.port}/ui/#tools')
            page.wait_for_function('() => !!fleetModel.preferences.resolved_theme')
            page.evaluate('theme => fleetModel.setPreferences({...fleetModel.preferences,resolved_theme:theme})', PRESETS[theme])
            for route, selector in [('tools', '#decision .workspace-actions button'),
                                    ('projects', '#project-share'), ('history', '#history-refresh'),
                                    ('jobs', '.job-refresh'), ('pool', '#pool-device-settings')]:
                page.evaluate('route => fleetModel.go(route)', route)
                control = page.locator(f'{route}-view {selector}').first
                expect(control).to_be_visible()
                appearance = control.evaluate('''node => { const s=getComputedStyle(node); return {
                    font:s.fontSize, line:s.lineHeight, radius:s.borderRadius,
                    height:node.getBoundingClientRect().height}; }''')
                assert appearance == {'font': '13px', 'line': '20px', 'radius': '8px', 'height': 36}, route
                if control.is_enabled():
                    control.focus()
                    expect(control).to_be_focused()
                    assert control.evaluate('node => getComputedStyle(node).outlineStyle') == 'solid'
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.screenshot(path=str(tmp_path / f'action-{route}-{theme}-{size[0]}-{size[1]}.png'))
            page.screenshot(path=str(tmp_path / f'shared-actions-{theme}-{size[0]}-{size[1]}.png'))
        finally:
            served.close()


@pytest.mark.parametrize('width', [1440, 390])
def test_pool_availability_fields_are_labelled_and_use_sidebar_width(tmp_path, studio_browser, width):  # noqa: F811
    served = Serving(tmp_path)
    served.ui.settings.setup_done = True
    with studio_browser() as page:
        try:
            page.set_viewport_size({'width': width, 'height': 900})
            page.goto(f'http://127.0.0.1:{served.port}/ui/#pool')
            duration = page.get_by_label('Pause duration', exact=True)
            reason = page.get_by_label('Reason (optional)', exact=True)
            expect(duration).to_be_visible()
            expect(reason).to_be_visible()
            assert reason.bounding_box()['width'] == pytest.approx(duration.bounding_box()['width'], abs=1)
            assert reason.bounding_box()['width'] >= 230
            reason.scroll_into_view_if_needed()
            page.screenshot(path=str(tmp_path / f'pause-{width}-initial.png'))
            reason.fill('Preparing a local task')
            duration.select_option('30m')
            expect(reason).to_have_value('Preparing a local task')
            expect(duration).to_have_value('30m')
            reason.focus()
            page.screenshot(path=str(tmp_path / f'pause-{width}-typed.png'))
            page.evaluate("document.querySelector('pool-view').drawPause(2, 1)")
            expect(reason).to_be_focused()
            expect(reason).to_have_value('Preparing a local task')
            expect(page.locator('#pause-state')).to_contain_text('1 of 2 machines is paused')
            page.screenshot(path=str(tmp_path / f'pause-{width}-polled.png'))
            reason.clear()
            duration.select_option('2h')
            page.screenshot(path=str(tmp_path / f'pause-{width}-cleared.png'))
            actions = page.locator('#pool-pause .pause-actions')
            assert actions.bounding_box()['y'] >= reason.bounding_box()['y'] + reason.bounding_box()['height']
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        finally:
            served.close()
