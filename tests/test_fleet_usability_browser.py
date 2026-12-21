"""Training and Settings controls exercised through a real browser."""

import pytest

from tests.kit.daemon import Serving

pytestmark = pytest.mark.slow


@pytest.fixture
def usability_page(tmp_path, browser_owner):
    served = Serving(tmp_path)
    served.ui.root = tmp_path / "traind"
    served.ui.settings.setup_done = True
    errors = []
    try:
        with browser_owner.pages(viewport={'width': 1280, 'height': 900}) as page:
            page.on('pageerror', lambda error: errors.append(str(error)))
            yield served, page, errors
    finally:
        try:
            if engine := getattr(served.ui, "studio", None):
                engine.close()
                engine.store.close()
        finally:
            served.close()


def test_training_environment_catalogue_drafts_and_pending_submission(usability_page, tmp_path):
    import json

    from playwright.sync_api import expect
    served, page, errors = usability_page
    page.route('**/ui/gym/catalogue', lambda route: route.fulfill(json={
        'environments': [{'id': 'drone', 'title': 'Forest search drones', 'available': True, 'library': 'PyFlyt'},
                         {'id': 'car', 'title': 'Smart car', 'available': False,
                          'library': 'MetaDrive', 'missing': ['metadrive']}]}))
    page.goto(f'http://127.0.0.1:{served.port}/ui/#training')
    workflow = page.get_by_label('Workflow', exact=True)
    expect(page.get_by_role('button', name='Continue to model & recipe →', exact=True)).to_be_enabled()
    workflow.select_option('rl')
    environment = page.locator('training-view').get_by_label('Environment', exact=True)
    expect(environment).to_have_value('drone')
    page.get_by_label('Training timesteps', exact=True).fill('123')
    environment.select_option('car')
    page.get_by_role('button', name='Review this run →', exact=True).click()
    expect(page.get_by_role('button', name='Start training', exact=True)).to_be_disabled()
    expect(page.locator('training-view #training-runtime')).to_contain_text('Install MetaDrive')
    page.get_by_role('button', name='Back', exact=True).click()
    environment.select_option('drone')
    expect(page.get_by_label('Training timesteps', exact=True)).to_have_value('123')
    assert not page.get_by_label('Environment configuration (JSON)', exact=True).is_visible()
    page.locator('training-view .training-form details summary').first.click()
    page.get_by_label('Environment configuration (JSON)', exact=True).fill('{"world":{"trees":4}}')
    spec = page.evaluate("document.querySelector('training-view').spec()")
    assert spec['args'][1] == 'drone' and '--dry-run' not in spec['args']
    assert json.loads(spec['args'][spec['args'].index('--config') + 1]) == {'world': {'trees': 4}}
    page.evaluate("""() => {
      const original = window.fleetModel.api;
      window.fleetModel.api = (path, options) => path === '/ui/workspace/jobs' && options?.method === 'POST'
        ? new Promise(resolve => { window.finishTrainingRequest = resolve; }) : original(path, options);
    }""")
    page.get_by_role('button', name='Review this run →', exact=True).click()
    page.get_by_role('button', name='Start training', exact=True).click()
    expect(page.get_by_role('button', name='Working…', exact=True)).to_be_disabled()
    expect(page.get_by_role('button', name='Review command', exact=True)).to_be_disabled()
    page.evaluate("window.finishTrainingRequest({ok:false,status:400,error:'Training capacity unavailable'})")
    expect(page.locator('training-view .training-form .status')).to_contain_text('Training capacity unavailable')
    expect(page.get_by_role('button', name='Start training', exact=True)).to_be_enabled()
    page.set_viewport_size({'width': 390, 'height': 844})
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.screenshot(path=str(tmp_path / 'training-audit-mobile.png'), full_page=True)
    assert not errors


def test_settings_failure_is_visible_and_only_selected_libraries_install(usability_page, tmp_path):
    from playwright.sync_api import expect
    served, page, errors = usability_page
    payload = {'ready': False, 'libraries': [
        {'name': 'core', 'title': 'Training essentials', 'blurb': 'Common training libraries',
         'default': True, 'installed': False, 'size_mb': 40},
        {'name': 'gym-drone', 'title': 'Forest search drones', 'blurb': 'PyFlyt drone simulator',
         'default': False, 'installed': False, 'size_mb': 400, 'python_version': '3.12'}]}
    posts = []

    def libraries(route):
        if route.request.method == 'POST':
            posts.append(route.request.post_data_json)
            route.fulfill(status=400, json={'error': 'Could not download the selected library'})
        else:
            route.fulfill(json=payload)

    page.route('**/ui/libraries', libraries)
    page.route('**/ui/settings', lambda route: route.fulfill(status=400, json={'error': 'Preferences are read-only'})
               if route.request.method == 'POST' else route.continue_())
    page.goto(f'http://127.0.0.1:{served.port}/ui/#settings')
    expect(page.locator('#settings-save')).to_be_enabled()
    page.locator('#settings-save').click()
    expect(page.locator('#settings-note .err')).to_contain_text('Preferences are read-only')
    expect(page.locator('#settings-save')).to_be_enabled()
    expect(page.locator('[data-pane="libraries"]')).not_to_be_visible()
    page.get_by_role('tab', name='Libraries & simulators', exact=True).click()
    expect(page.locator('#lib-core')).not_to_be_checked()
    page.locator('#lib-gym-drone').check()
    page.get_by_role('button', name='Apply library changes', exact=True).click()
    expect(page.locator('#settings-libs .err')).to_contain_text('Could not download the selected library')
    assert posts == [{'install': ['gym-drone'], 'remove': []}]
    expect(page.get_by_role('button', name='Apply library changes', exact=True)).to_be_enabled()
    page.screenshot(path=str(tmp_path / 'settings-audit.png'), full_page=True)
    page.set_viewport_size({'width': 390, 'height': 844})
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert not errors


def _assert_workspace_pages(page, primary, expect):
    headings = {'Models': ('models-view', 'Models'), 'Training': ('training-view', 'Fine-tuning'),
                'Worlds': ('gym-view', 'Reinforcement learning'), 'Evaluation': ('benchmarks-view', 'Benchmarks'),
                'Projects': ('projects-view', 'Projects'),
                'Tools': ('tools-view', 'Tools'), 'Graph': ('knowledge-view', 'Graph inspector'),
                'Activity': ('history-view', 'Activity'), 'Devices': ('pool-view', 'Devices')}
    for group, titles in [('Studio', ['Canvas', 'Datasets', 'Graph', 'Training', 'Evaluation', 'Worlds']),
                          ('Jobs', ['Jobs', 'Messages']),
                          ('Pool', ['Devices', 'Models', 'What fits']),
                          ('Settings', ['Settings', 'Projects', 'Tools', 'Activity'])]:
        # Settings is the button below the four places, not one of them
        (page.locator('#nav-settings') if group == 'Settings' else primary.get_by_role('link', name=group, exact=True)).click()
        context = page.get_by_role('navigation', name='Workspace pages')
        expect(context).to_be_visible()
        assert context.locator('a').all_text_contents() == titles
        for title in titles:
            context.get_by_role('link', name=title, exact=True).click()
            expect(context.get_by_role('link', name=title, exact=True)).to_have_attribute('aria-current', 'page')
            if title in headings:
                component, heading = headings[title]
                expect(page.locator(component).get_by_role('heading', level=1)).to_have_text(heading)
            if title == 'Datasets':
                expect(page.locator('data-view h1')).to_have_count(0)
                expect(page.locator('data-view > section')).to_have_attribute('aria-label', 'Datasets')
                expect(page.get_by_role('tab', name='Local datasets', exact=True)).to_be_visible()
                expect(page.get_by_role('tab', name='Discover Hugging Face', exact=True)).to_be_visible()
            if title == 'What fits':
                expect(page.locator('fit-view').get_by_role('heading', level=1)).to_have_count(1)
        assert primary.evaluate('(nav)=>nav.scrollHeight <= nav.clientHeight')
    # the place named Jobs opens on the jobs, and its kinds (agent jobs, schedules) are a row under the Jobs section
    primary.get_by_role('link', name='Chat', exact=True).click()
    primary.get_by_role('link', name='Jobs', exact=True).click()
    expect(page.locator('#nav-context a[aria-current=page]')).to_have_text('Jobs')
    expect(page.locator('jobs-view').get_by_role('heading', level=1)).to_have_text('Jobs')
    kinds = page.get_by_role('navigation', name='Kinds of job')
    assert kinds.locator('a').all_text_contents() == ['Project jobs', 'Agent jobs', 'Schedules']
    for kind, component, heading in [('Agent jobs', 'agent-jobs-view', 'Agent jobs'), ('Schedules', 'schedule-view', 'Jobs with a schedule')]:
        kinds.get_by_role('link', name=kind, exact=True).click()
        expect(kinds.get_by_role('link', name=kind, exact=True)).to_have_attribute('aria-current', 'page')
        expect(page.locator('#nav-context a[aria-current=page]')).to_have_text('Jobs')
        expect(page.locator(component).get_by_role('heading', level=1)).to_have_text(heading)
    page.get_by_role('navigation', name='Workspace pages').get_by_role('link', name='Messages', exact=True).click()
    expect(kinds).to_be_hidden()


def test_primary_workspaces_context_pages_and_theme_navigation(usability_page, tmp_path):
    from playwright.sync_api import expect
    served, page, errors = usability_page
    page.goto(f'http://127.0.0.1:{served.port}/ui/')
    expect(page.locator('#app')).to_have_attribute('data-workspace', 'studio')
    assert page.locator('fleet-nav header').count() == 0
    assert page.locator('#nav-title, #nav-section, #nav-group').count() == 0
    context_box = page.locator('#nav-context').bounding_box()
    assert page.locator('#workspace').bounding_box()['y'] == context_box['y'] + context_box['height']
    primary = page.get_by_role('navigation', name='Main navigation')
    expect(primary.locator('a')).to_have_count(4)
    assert page.get_by_role('searchbox', name='Find a page').count() == 0
    _assert_workspace_pages(page, primary, expect)
    primary.get_by_role('link', name='Chat', exact=True).click()
    expect(page.locator('#app')).to_have_attribute('data-workspace', 'conversations')
    # Chat is one page: no page bar, and the conversation reaches the top of the window
    expect(page.get_by_role('navigation', name='Workspace pages', include_hidden=True)).to_be_hidden()
    assert page.locator('#workspace').bounding_box()['y'] == 0
    page.evaluate("location.hash = 'board'")
    expect(page.locator('#app')).to_have_attribute('data-workspace', 'jobs')
    expect(page.get_by_role('navigation', name='Workspace pages')).to_be_visible()
    expect(page.locator('#nav-context a[aria-current=page]')).to_have_text('Messages')
    page.get_by_role('button', name='Explore Poolhouse', exact=True).click()
    expect(page.locator('.demo-slice')).to_have_count(10)
    page.locator('.demo-slice').filter(has_text='Fine-tune a model').click()
    assert page.url.endswith('#training')
    expect(page.get_by_role('button', name='Training runs:', exact=False)).to_be_visible()
    primary.get_by_role('link', name='Chat', exact=True).click()
    for theme in ('light', 'dark'):
        page.evaluate('(theme)=>window.fleetModel.setPreferences({...window.fleetModel.preferences,resolved_theme:{base:theme}})', theme)
        expect(page.locator('html')).to_have_attribute('data-theme', theme)
        assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--poolhouse-pink').trim()") == '#ff5fa2'
        page.screenshot(path=str(tmp_path / f'rebuild-shell-{theme}.png'), full_page=True)
    page.evaluate("""()=>window.fleetModel.setPreferences({...window.fleetModel.preferences,
      resolved_theme:{base:'dark', colors:{background:'#112233', pink:'#aa77cc',yellow:'#111111'},font_size:18,density:'compact'}})""")
    assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--poolhouse-ui-bg').trim()") == '#112233'
    assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--poolhouse-pink').trim()") == '#aa77cc'
    assert page.evaluate("getComputedStyle(document.body).fontSize") == '18px'
    expect(page.locator('html')).to_have_attribute('data-density', 'compact')
    assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--poolhouse-yellow-ink').trim()") == '#ffffff'
    page.evaluate("()=>window.fleetModel.setPreferences({...window.fleetModel.preferences,resolved_theme:{base:'light'}})")
    assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--poolhouse-ui-bg').trim()") == '#f4f5f7'
    assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--poolhouse-pink').trim()") == '#ff5fa2'
    assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--poolhouse-yellow-ink').trim()") == '#1b1f3a'
    page.set_viewport_size({'width': 390, 'height': 844})
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    expect(primary.locator('a')).to_have_count(4)
    page.screenshot(path=str(tmp_path / 'rebuild-shell-narrow.png'), full_page=True)
    assert not errors


def test_settings_queued_install_keeps_navigation_usable_until_ready(usability_page):
    from playwright.sync_api import expect
    served, page, errors = usability_page
    installed = False
    posts = []
    job = {'id': 'setup-core', 'state': 'queued', 'note': 'Waiting to install', 'result': {}}
    def libraries(route):
        if route.request.method == 'POST':
            posts.append(route.request.post_data_json)
            route.fulfill(status=202, json={'ok': True, 'job': job})
        else:
            route.fulfill(json={'libraries': [{'name': 'core', 'title': 'Training essentials', 'blurb': 'Training tools', 'installed': installed, 'size_mb': 40}]})
    page.route('**/ui/libraries', libraries)
    page.route('**/ui/setup/jobs', lambda route: route.fulfill(json={'jobs': [job]}))
    page.goto(f'http://127.0.0.1:{served.port}/ui/#settings')
    page.get_by_label('Studio undo steps', exact=True).fill('44')
    page.get_by_role('tab', name='Libraries & simulators', exact=True).click()
    page.locator('#lib-core').check()
    apply = page.get_by_role('button', name='Apply library changes', exact=True)
    apply.click()
    expect(apply).to_be_enabled()
    expect(page.locator('#settings-libs')).to_contain_text('Waiting to install')
    page.evaluate("location.hash = '#chat'")
    expect(page.locator('chat-view')).to_be_visible()
    job.update(state='installing', note='Downloading training tools')
    page.evaluate("location.hash = '#settings'")
    page.get_by_role('tab', name='Libraries & simulators', exact=True).click()
    expect(page.locator('#lib-core')).to_be_checked()
    expect(page.locator('#lib-core')).to_be_disabled()
    expect(page.locator('#settings-libs')).to_contain_text('Queued to install')
    apply.click()
    apply.focus()
    page.keyboard.press('Enter')
    assert posts == [{'install': ['core'], 'remove': []}]
    page.get_by_role('tab', name='Appearance & advanced', exact=True).click()
    expect(page.get_by_label('Studio undo steps', exact=True)).to_have_value('44')
    expect(page.locator('#settings-dirty')).to_have_text('Unsaved preferences')
    page.get_by_role('tab', name='Libraries & simulators', exact=True).click()
    installed = True
    job.update(state='done', result={'changed': {'core': {'ok': True}}})
    expect(page.locator('#lib-core')).to_be_checked(timeout=5000)
    expect(page.locator('#settings-libs')).to_contain_text('Library changes applied')
    expect(page.locator('#lib-core')).to_be_enabled()
    assert posts == [{'install': ['core'], 'remove': []}]
    assert not errors



def test_settings_library_failure_preserves_explicit_retry_and_ignores_old_ack(usability_page):
    from playwright.sync_api import expect

    served, page, errors = usability_page
    job = {'id': 'setup-core', 'state': 'queued', 'note': 'Waiting to install', 'result': {}}
    posts, held = [], []

    def libraries(route):
        if route.request.method == 'POST':
            posts.append(route.request.post_data_json)
            if len(posts) == 2:
                held.append(route)
            else:
                route.fulfill(status=202, json={'ok': True, 'job': job})
        else:
            route.fulfill(json={'libraries': [{'name': 'core', 'title': 'Training essentials',
                'blurb': 'Training tools', 'installed': False, 'size_mb': 40}]})

    page.route('**/ui/libraries', libraries)
    page.route('**/ui/setup/jobs', lambda route: route.fulfill(json={'jobs': [job]}))
    page.goto(f'http://127.0.0.1:{served.port}/ui/#settings')
    page.get_by_role('tab', name='Libraries & simulators', exact=True).click()
    page.locator('#lib-core').check()
    apply = page.get_by_role('button', name='Apply library changes', exact=True)
    apply.click()
    expect(page.locator('#lib-core')).to_be_disabled()
    job.update(state='failed', error='Download unavailable')
    expect(page.locator('#settings-libs')).to_contain_text('Download unavailable')
    expect(page.locator('#lib-core')).to_be_enabled()
    expect(page.locator('#lib-core')).to_be_checked()
    expect(page.locator('#settings-libs .library-kind')).to_have_text('Available to install')
    assert posts == [{'install': ['core'], 'remove': []}]
    apply.focus()
    page.keyboard.press('Enter')
    expect(page.get_by_role('button', name='Installing libraries…', exact=True)).to_be_disabled()
    page.get_by_role('button', name='Sign out', exact=True).click()
    page.wait_for_function("() => ['sign-in','launch-needed'].includes(fleetModel.route)")
    assert len(held) == 1
    held[0].fulfill(status=202, json={'ok': True, 'job': {'id': 'setup-retry', 'state': 'done', 'result': {}}})
    page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
    assert page.locator('settings-view').evaluate('e => e.savedPick') is None
    assert posts == [{'install': ['core'], 'remove': []}] * 2
    assert not errors

@pytest.mark.parametrize("theme", ["light", "dark"])
def test_workspace_tools_and_utilities_at_all_sizes(usability_page, theme, tmp_path):
    from playwright.sync_api import expect

    served, page, errors = usability_page
    served.ui.settings.appearance = {'active_theme': theme, 'saved_themes': []}
    page.route('**/ui/workspace/jobs', lambda route: route.fulfill(status=503, json={'error': 'Job status unavailable'}))
    page.goto(f'http://127.0.0.1:{served.port}/ui/')
    from poolhouse.fleet.themes import PRESETS

    page.wait_for_function('() => !!fleetModel.preferences.resolved_theme')
    page.evaluate('theme => fleetModel.setPreferences({...fleetModel.preferences,resolved_theme:theme})', PRESETS[theme])
    for width, height in [(1440, 900), (1280, 768), (1280, 640), (1024, 420), (390, 844)]:
        page.set_viewport_size({'width': width, 'height': height})
        tools = page.get_by_role('group', name='Workspace tools', exact=True)
        utilities = page.locator('.rail-utilities')
        explore = utilities.get_by_role('button', name='Explore Poolhouse', exact=True)
        training = tools.get_by_role('button', name='Training runs:', exact=False)
        settings = page.get_by_role('link', name='Settings', exact=True)
        assert page.locator('.connection-dot').count() == 0
        assert utilities.locator('.rail-link').evaluate_all('nodes => nodes.map(node => node.id)') == ['nav-guide', 'nav-settings']
        if width <= 760:
            # a phone: the four places and Settings along the bottom, within reach; the guide is in Settings
            bar = page.locator('.workspace-rail').bounding_box()
            assert bar['y'] + bar['height'] <= height and bar['y'] > height / 2
            expect(explore).to_be_hidden()
            expect(training).to_be_hidden()
            links = page.locator('#nav-tabs a, #nav-settings')
            expect(links).to_have_count(5)
            boxes = [links.nth(i).bounding_box() for i in range(5)]
            assert all(box['y'] == boxes[0]['y'] for box in boxes)
            assert [box['x'] for box in boxes] == sorted(box['x'] for box in boxes)
            assert all(box['height'] >= 44 for box in boxes)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            if width == 390:
                page.screenshot(path=str(tmp_path / f'explore-{theme}-{width}-bar.png'))
            settings.click()
            page.get_by_role('button', name='Explore Poolhouse', exact=True).click()
        else:
            expect(explore).to_be_visible()
            expect(training).to_be_visible()
            expect(explore.locator('span')).to_have_text('Explore')
            expect(training.locator('span').first).to_have_text('Training')
            reference = page.locator('#nav-tabs a').first.bounding_box()
            for button in (explore, training, settings):
                bounds = button.bounding_box()
                assert (bounds['width'], bounds['height']) == pytest.approx((reference['width'], reference['height']), abs=0.001)
                assert button.locator('svg').bounding_box()['width'] == page.locator('#nav-tabs a svg').first.bounding_box()['width']
            assert tools.bounding_box()['y'] > page.locator('#nav-tabs').bounding_box()['y']
            main = page.locator('.rail-main').bounding_box()
            assert page.locator('.rail-utilities').bounding_box()['y'] >= main['y'] + main['height']
            expect(settings).to_be_in_viewport()
            assert page.locator('.workspace-rail').evaluate('node => getComputedStyle(node).overflowY') == 'auto'
            assert page.locator('.workspace-rail').evaluate('''node => {
                const rail=node.getBoundingClientRect();
                return getComputedStyle(node).overflowX === 'hidden' &&
                  [...node.querySelectorAll('.rail-link')].every(link => {
                    const bounds=link.getBoundingClientRect();
                    return bounds.left >= rail.left && bounds.right <= rail.right;
                  });
            }''')
            expect(explore).to_be_in_viewport()
            if width == 1440:
                expect(page.locator('html')).to_have_attribute('data-theme', theme)
                page.screenshot(path=str(tmp_path / f'explore-{theme}-{width}-rail.png'))
            explore.focus()
            explore.press('Enter')
        expect(page.locator('.demo-slice')).to_have_count(10)
        if width in (1440, 390):
            page.screenshot(path=str(tmp_path / f'explore-{theme}-{width}-guide.png'))
        page.locator('.demo-slice').filter(has_text='Find the right model').click()
        expect(page.locator('#models')).to_be_visible()
        if width in (1440, 390):
            page.screenshot(path=str(tmp_path / f'explore-{theme}-{width}-return.png'))
        if width > 760:
            training.click()
            expect(page.locator('training-view > section.workspace')).to_be_visible()
        page.screenshot(path=str(tmp_path / f'nav-controls-{width}-{height}.png'))
    assert not errors
