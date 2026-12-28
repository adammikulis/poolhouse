"""Reaching a screen the way a person does: the workspace rail (or Settings), then the page links beside it."""

#: the rail group each screen belongs to (fleet-nav.html); the settings group is reached by the Settings button
GROUP_OF = {
    "chat": "conversations",
    "board": "jobs", "jobs": "jobs", "agent-jobs": "jobs", "schedule": "jobs",
    "pool": "pool", "models": "pool", "fit": "pool",
    "studio": "studio", "data": "studio", "knowledge": "studio", "training": "studio", "benchmarks": "studio", "gym": "studio",
    "settings": "settings", "projects": "settings", "tools": "settings", "history": "settings",
}


def reach(page, route):
    """Click through to ``route``: its group's rail button (Settings for the settings group), then its page link."""
    group = GROUP_OF[route]
    page.click("#nav-settings" if group == "settings" else f'#nav-tabs a[data-workspace="{group}"]')
    context = page.locator(f'#nav-context a[href="#{route}"]')
    if context.count() and context.get_attribute("aria-current") != "page":
        context.click()
    page.wait_for_function(f"() => window.fleetModel.route === '{route}'")
