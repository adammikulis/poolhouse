"""Reaching a screen the way a person does: the workspace rail, then the page links beside it."""

#: the rail group each screen belongs to (fleet-nav.html)
GROUP_OF = {
    "chat": "conversations", "board": "conversations", "tasks": "conversations", "projects": "conversations", "tools": "conversations",
    "knowledge": "conversations", "history": "conversations",
    "models": "studio", "training": "studio", "gym": "studio", "benchmarks": "studio", "data": "studio",
    "pool": "pool", "fit": "pool",
}


def reach(page, route):
    """Click through to ``route``: Settings has a rail button of its own, every other screen is a
    page link under its group's rail button."""
    if route == "settings":
        page.click("#nav-settings")
    else:
        page.click(f'#nav-tabs a[data-workspace="{GROUP_OF[route]}"]')
        context = page.locator(f'#nav-context a[href="#{route}"]')
        if context.count() and context.get_attribute("aria-current") != "page":
            # Chat and Team channels have no page bar of their own: the other pages of their group are linked beside their controls
            (context if context.is_visible() else page.locator(f'.conversation-pages a[href="#{route}"]')).click()
    page.wait_for_function(f"() => window.fleetModel.route === '{route}'")
