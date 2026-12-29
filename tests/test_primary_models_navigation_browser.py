"""Static branding, and Models in the Pool group (the models are the pool's), keep workspace defaults."""
import pytest
from browser_expect import expect
from test_studio_canvas_browser import studio_browser  # noqa: F401 (fixture)

from tests.kit.daemon import Serving

pytestmark = pytest.mark.slow


@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('width', [1440, 390])
@pytest.mark.parametrize('height', [844, 400])
def test_static_brand_and_models_under_pool(studio_browser, tmp_path, theme, width, height):  # noqa: F811
    served = Serving(tmp_path)
    served.ui.settings.setup_done = True
    served.ui.settings.appearance = {'active_theme': theme, 'saved_themes': []}
    with studio_browser() as page:
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        try:
            page.set_viewport_size({'width': width, 'height': height})
            page.goto(f'http://127.0.0.1:{served.port}/ui/')
            expect(page.locator('studio-view')).to_be_visible()
            expect(page.locator('#app')).to_have_attribute('data-workspace', 'studio')
            expect(page.locator('html')).to_have_attribute('data-theme', theme)
            brand = page.locator('.poolhouse-mark')
            if width > 760:
                expect(brand).to_contain_text('Poolhouse')
                expect(brand.locator('svg')).to_be_visible()
                plain = {'background': 'rgba(0, 0, 0, 0)', 'radius': '0px',
                         'border': '0px', 'shadow': 'none', 'cursor': 'auto'}
                appearance = """node => { const style = getComputedStyle(node); return {
                    background: style.backgroundColor, radius: style.borderRadius,
                    border: style.borderTopWidth, shadow: style.boxShadow, cursor: style.cursor}; }"""
                assert brand.evaluate(appearance) == plain
                brand.hover()
                assert brand.evaluate(appearance) == plain
            else:
                expect(brand).to_be_hidden()  # a phone's bottom bar has room for the places alone
            assert brand.evaluate("node => node.tagName === 'DIV' && !node.hasAttribute('tabindex') && !node.hasAttribute('role') && !node.hasAttribute('onclick')")
            assert page.get_by_role('link', name='Poolhouse home', exact=True).count() == 0
            primary = page.get_by_role('navigation', name='Main navigation')
            assert primary.get_by_role('link', name='Models', exact=True).count() == 0, 'Models is reached in one place: Pool'
            pool = primary.get_by_role('link', name='Pool', exact=True)
            pool.focus()
            pool.press('Enter')
            context = page.get_by_role('navigation', name='Workspace pages')
            models = context.get_by_role('link', name='Models', exact=True)
            models.click()
            expect(page.locator('models-view')).to_be_visible()
            expect(models).to_have_attribute('aria-current', 'page')
            expect(pool).to_have_attribute('aria-current', 'page')
            assert page.url.endswith('#models')
            primary.get_by_role('link', name='Studio', exact=True).click()
            expect(page.locator('studio-view')).to_be_visible()
            assert page.locator('#nav-context a[href="#models"]').count() == 0
            pool.click()
            expect(page.locator('models-view')).to_be_visible()  # the group opens on the page last shown in it
            page.reload()
            expect(primary.get_by_role('link', name='Pool', exact=True)).to_have_attribute('aria-current', 'page')
            expect(page.locator('models-view')).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert not errors
        finally:
            served.close()


@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('width', [1440, 390])
def test_embedding_family_labels_in_fixture_library(studio_browser, tmp_path, theme, width):  # noqa: F811
    from poolhouse.fleet.catalogue import family_of

    served = Serving(tmp_path)
    served.ui.settings.setup_done = True
    served.ui.settings.appearance = {'active_theme': theme, 'saved_themes': []}
    names = ['all-MiniLM-L6-v2', 'all-mpnet-base-v2']
    rows = [{'id': name, 'name': name, 'path': str(tmp_path / name), 'family': family_of(name),
             'format': 'safetensors', 'kind': 'embedding', 'status': 'ready', 'servable': False,
             'shards': 1, 'is_complete': True, 'files': [], 'size_bytes': 90_000_000, 'mtime': 0}
            for name in names]
    with studio_browser() as page:
        try:
            page.set_viewport_size({'width': width, 'height': 900})
            page.route('**/ui/models', lambda route: route.fulfill(json={'ok': True, 'library': rows, 'getting': [], 'unfinished': []}))
            page.goto(f'http://127.0.0.1:{served.port}/ui/#models')
            expect(page.locator('html')).to_have_attribute('data-theme', theme)
            library = page.locator('models-library')
            expect(library.get_by_role('heading', name='MiniLM', exact=True)).to_be_visible()
            expect(library.get_by_role('heading', name='MPNet', exact=True)).to_be_visible()
            expect(library.get_by_role('heading', name='All', exact=True)).to_have_count(0)
            for button in library.get_by_role('button', name='Serve model', exact=True).all():
                expect(button).to_be_disabled()
            library.locator('[data-family=MiniLM]').scroll_into_view_if_needed()
            page.screenshot(path=str(tmp_path / f'embedding-family-fixture-{theme}-{width}.png'))
        finally:
            served.close()


@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('width, height', [(1440, 900), (390, 844)])
def test_a_screen_that_fills_the_window_never_scrolls_the_page(studio_browser, tmp_path, width, height, theme):  # noqa: F811
    """These screens scroll inside themselves: on a phone they end above the bottom bar, not under it."""
    served = Serving(tmp_path)
    served.ui.settings.setup_done = True
    served.ui.settings.appearance = {'active_theme': theme, 'saved_themes': []}
    screens = {'studio': 'studio-view > section', 'chat': '#chat', 'board': '#chat', 'data': 'data-view > section', 'models': '#models'}
    with studio_browser() as page:
        try:
            page.set_viewport_size({'width': width, 'height': height})
            page.goto(f'http://127.0.0.1:{served.port}/ui/')
            expect(page.locator(screens['studio'])).to_be_visible()
            expect(page.locator('html')).to_have_attribute('data-theme', theme)
            beyond = {}
            for route, selector in screens.items():
                page.evaluate('route => window.fleetModel.go(route)', route)
                expect(page.locator(selector)).to_be_visible()
                page.wait_for_timeout(250)
                beyond[route] = page.evaluate('document.documentElement.scrollHeight - innerHeight')
            assert beyond == dict.fromkeys(screens, 0), beyond
        finally:
            served.close()
