"""The graph the page draws, driven in headless Chromium: the 2D and 3D views, routes, the map, the layout and the labels.

Each test drives the page the way a person does -- load it, click the buttons, select a
node, ask a question -- and each one is matched with a one-line edit to graph.html that
makes it fail. The match is named in the test's docstring.

Everything skips when Playwright, Chromium, or the vendored libraries are unavailable.
The graph under test is invented; no test reads any data file.
"""

from __future__ import annotations

import time

import pytest
from extras import optional

from tests.kit.page import at_rest, box_at_rest, needs_webgl, sample_graph, settle

pw = optional("playwright.sync_api")

#: Every test here launches headless Chromium and drives a real page. Nothing in
#: the module is under a second, so the whole of it is what `-m "not slow"` drops.
pytest_plugins = ["extras"]
pytestmark = [pytest.mark.slow, pytest.mark.needs("playwright.sync_api", reason="poolhouse[scrape]")]


def in_3d(open_page):
    """The page in its three-dimensional view, its labels drawn."""
    page, errors = open_page(view="3d")
    page.wait_for_selector("#graph3d canvas", state="attached")
    needs_webgl(page)
    page.wait_for_selector("#labels3d span:not([hidden])")
    return page, errors


def test_arrange_and_recenter_still_respond(open_page):
    """Fails when the two addEventListener lines for #arrange/#recenter are deleted."""
    page, errors = open_page()
    settle(page)
    root = "document.querySelector('#graph > g').getAttribute('transform')"
    box = page.locator("#graph").bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    before = page.evaluate(root)
    page.mouse.wheel(0, -240)
    page.wait_for_function(f"v => {root} !== v", arg=before)
    zoomed = page.evaluate(root)
    page.click("#display-btn")
    page.click("#recenter")
    page.wait_for_function(f"v => {root} !== v", arg=zoomed)
    placed = "document.querySelector('#graph g.node').getAttribute('transform')"
    at = page.evaluate(placed)
    page.click("#arrange")
    page.wait_for_function(f"v => {placed} !== v", arg=at)
    assert errors == []


def test_a_modifier_click_in_3d_does_not_throw(open_page):
    """Fails when the capture-phase modifier-click loop on the wrap is deleted."""
    page, errors = open_page(view="3d")
    needs_webgl(page)
    try:
        page.wait_for_selector("#graph3d canvas")
    except pw.TimeoutError:
        pytest.skip("the 3D canvas never appeared")
    page.wait_for_selector("#labels3d span:not([hidden])", state="attached")
    box = page.locator(".graph-wrap").bounding_box()
    errors.clear()
    picked = page.locator("#picked button")
    deadline = time.monotonic() + 10
    page.keyboard.down("Shift")
    # a label sits just off its node, so clicks around each label cross the node itself
    while not errors and picked.count() == 0 and time.monotonic() < deadline:
        labels = page.eval_on_selector_all(
            "#labels3d span:not([hidden])",
            "els => els.map(e => ({x: parseFloat(e.style.left),"
            " y: parseFloat(e.style.top)}))")
        for lab in labels:
            for dy in range(-26, 27, 6):
                page.mouse.click(box["x"] + lab["x"], box["y"] + lab["y"] + dy)
                if errors or picked.count():
                    break
            else:
                continue
            break
    page.keyboard.up("Shift")
    assert errors == []
    assert picked.count() > 0


def test_gathering_a_node_looks_like_something_in_3d(open_page):
    """Fails when picked nodes are not accent-coloured in the three-dimensional view.

    The 2D view outlines a gathered node; before this the same click in 3D changed
    nothing anyone could see, and the feature read as broken.
    """
    page, errors = in_3d(open_page)
    label = page.locator("#labels3d span:not([hidden])").first
    box = label.bounding_box()
    page.keyboard.down("Shift")
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] - 8)
    page.keyboard.up("Shift")
    # the colour on screen, not a class name: a class proves nothing a person can see.
    # A probe painted with the token gives the same rgb() string the browser computes
    accent = page.evaluate(
        "() => { const p = document.createElement('i'); p.style.color = 'var(--accent)';"
        " document.body.appendChild(p); const c = getComputedStyle(p).color;"
        " p.remove(); return c; }")
    page.wait_for_function(
        "a => [...document.querySelectorAll('#labels3d span')]"
        ".some(e => getComputedStyle(e).color === a)", arg=accent)
    lit = page.evaluate(
        "a => [...document.querySelectorAll('#labels3d span')]"
        ".filter(e => getComputedStyle(e).color === a).length", arg=accent)
    assert lit == 1
    # and the count is readable without opening anything: the panel is an overlay and
    # opening it would take the clicks meant for the graph, so the graph's hint line says it
    assert "1 gathered" in page.text_content(".tools .hint")
    assert errors == []


def test_a_plain_click_drops_what_was_gathered(open_page):
    """Shift gathers; a plain click starts again, and still selects what it hit."""
    page, errors = open_page()
    settle(page)
    at_rest(page)
    nodes = page.locator("#graph g.node")
    nodes.nth(0).click(modifiers=["Shift"])
    nodes.nth(1).click(modifiers=["Shift"])
    assert page.locator("#graph g.node.picked").count() == 2
    nodes.nth(2).click()
    assert page.locator("#graph g.node.picked").count() == 0
    assert page.locator("#graph g.node.on").count() == 1
    assert errors == []


def test_gathering_a_second_node_in_3d_keeps_the_labels_moving(open_page):
    """Fails when a label freezes on screen while the graph turns under it.

    Gathering two nodes and turning the view left one name pinned to a screen position, and
    find paths did nothing — both of which are what a dead label loop looks like: the render
    loop keeps drawing spheres, and the names, which are DOM, stop where they were.
    """
    page, errors = in_3d(open_page)
    for i in range(2):
        label = page.locator("#labels3d span:not([hidden])").nth(i)
        box = label.bounding_box()
        page.keyboard.down("Shift")
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] - 8)
        page.keyboard.up("Shift")
    # the loop is alive if the placement pass keeps running: it stamps a frame counter
    page.evaluate("() => { window.__frames = 0; }")
    before = page.evaluate("() => [...document.querySelectorAll('#labels3d span')]"
                           ".map(e => e.style.left + ',' + e.style.top).join('|')")
    # turn the view, the way a reader would
    box = page.locator("#graph3d").bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] / 2 + 220, box["y"] + box["height"] / 2 + 60,
                    steps=12)
    page.mouse.up()
    page.wait_for_timeout(600)
    after = page.evaluate("() => [...document.querySelectorAll('#labels3d span')]"
                          ".map(e => e.style.left + ',' + e.style.top).join('|')")
    assert after != before, "the labels never moved: the placement loop is dead"
    assert errors == []


def test_find_paths_joins_what_was_gathered_in_3d(open_page):
    """Fails when find paths lights its nodes and draws no route between them."""
    page, errors = in_3d(open_page)
    # two named nodes, gathered by their own names: the list re-sorts after every pick, so
    # clicking "the first" twice clicks one node twice and toggles it straight back off
    names = page.evaluate("() => [...document.querySelectorAll('#labels3d span')]"
                          ".filter(e => !e.hidden && !e.className.includes('edge'))"
                          ".slice(0, 2).map(e => e.textContent)")
    assert len(names) == 2
    picked = page.locator("#picked button")
    for name in names:
        want = picked.count() + 1
        label = page.locator("#labels3d span", has_text=name).first
        box = label.bounding_box()
        # a name sits above its node, below it, or on it, and only the page knows which, so
        # the sphere is hunted for around the name rather than assumed to be one way up
        for dy in (-8, 14, 6, -20, 22, -30):
            page.keyboard.down("Shift")
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + dy)
            page.keyboard.up("Shift")
            if picked.count() == want:
                break
    assert picked.count() == 2, "a second shift-click gathered nothing"
    page.click("#display-btn")
    page.click("#findpath")
    page.wait_for_timeout(300)
    assert "joined" in page.text_content("#qcount") or page.text_content("#qcount").isdigit()
    assert errors == []


def joined_only_through_a_topic():
    """Two members whose only connection is a subject they share, and one direct pair.

    The shared fixture's two people are in different components, so no route exists either
    way and a test over it cannot tell the two modes apart.
    """
    return {
        "nodes": [
            {"id": "person:ada", "label": "Ada Lovelace", "kind": "person", "mentions": 3,
             "attrs": {"member": True}, "messages": []},
            {"id": "person:grace", "label": "Grace Hopper", "kind": "person", "mentions": 2,
             "attrs": {"member": True}, "messages": []},
            {"id": "person:alan", "label": "Alan Turing", "kind": "person", "mentions": 2,
             "attrs": {"member": True}, "messages": []},
            {"id": "topic:iron", "label": "iron", "kind": "topic", "mentions": 2,
             "attrs": {}, "messages": []},
        ],
        "edges": [
            {"source": "person:ada", "target": "topic:iron", "rel": "works_on", "weight": 2,
             "messages": []},
            {"source": "person:grace", "target": "topic:iron", "rel": "works_on", "weight": 2,
             "messages": []},
            {"source": "person:ada", "target": "person:alan", "rel": "works_with", "weight": 1,
             "messages": []},
        ],
        "messages": {},
        "stats": {"messages": 0},
        "meta": {},
    }


def gather(page, *ids):
    for node_id in ids:
        page.evaluate(
            """id => { const g = [...document.querySelectorAll('#graph g.node')]
                        .find(x => x.__data__.id === id);
                       const r = g.querySelector('circle.hit').getBoundingClientRect();
                       g.dispatchEvent(new MouseEvent('click', { bubbles: true, shiftKey: true,
                         clientX: r.x + r.width / 2, clientY: r.y + r.height / 2 })); }""",
            node_id)


def lit_kinds(page):
    return page.evaluate(
        "() => [...document.querySelectorAll('#graph g.node.answer')]"
        ".map(g => g.className.baseVal.match(/k-(\\w+)/)[1]).sort()")


def test_join_like_with_like_narrows_what_a_route_passes_through(open_page):
    """Fails when the chip does not actually change what a route may pass through.

    Two members joined only by a subject they share is a true connection and often the
    useful one; it is also how a small answer ends up lighting half the graph. The chip is
    the choice between the two, and it has to make a difference a reader can see.
    """
    page, errors = open_page(joined_only_through_a_topic())
    settle(page)
    assert page.get_attribute("#likewise", "aria-pressed") == "false"

    gather(page, "person:ada", "person:grace")
    assert page.locator("#picked button").count() == 2
    # gathering closes the panel again -- a click outside it, same as any other
    page.click("#display-btn")
    page.click("#findpath")
    page.wait_for_timeout(400)
    # through anything: the subject they share is what joins them, and it lights
    assert lit_kinds(page) == ["person", "person", "topic"]

    page.click("#likewise")
    page.wait_for_timeout(500)
    assert page.get_attribute("#likewise", "aria-pressed") == "true"
    # like with like: there is no way from one to the other through people alone
    assert "topic" not in lit_kinds(page)
    assert "unreachable" in page.text_content("#qcount")

    # and a pair that really is joined person-to-person still joins
    page.click("#qclear")
    gather(page, "person:grace")           # drop Grace, keep Ada
    gather(page, "person:alan")
    page.click("#display-btn")
    page.click("#findpath")
    page.wait_for_timeout(400)
    assert lit_kinds(page) == ["person", "person"]
    assert errors == []


def test_the_details_panel_can_go_back_wherever_you_came_from(open_page):
    """Fails when back only exists after an answer, or does not step back one at a time.

    Clicking a member, then one of their connections, then one of theirs, is how anyone
    reads a graph. Until this there was no way back but finding the first one again by eye,
    and the button only existed if an answer had put you there.
    """
    # a graph where a subject really does join two members, so there is a third hop to take
    page, errors = open_page(joined_only_through_a_topic())
    settle(page)
    # straight from the graph, with no answer anywhere: the first view has nothing behind it
    page.locator("#graph g.node", has_text="Ada Lovelace").first.press("Enter")
    page.wait_for_selector("#detail h2")
    assert page.text_content("#detail h2") == "Ada Lovelace"
    # The panel with nothing chosen is a view too — it is the only place the shared ground is
    # listed, so opening one of those pairs has to be undoable like any other step.
    home = page.locator("#detail #panel-back")
    assert home.count() == 1 and "What is here" in home.inner_text(), home.inner_text()
    home.click()
    page.wait_for_selector("#detail .placeholder")
    assert page.locator("#detail #panel-back").count() == 0, "home has nothing behind it"
    page.locator("#graph g.node", has_text="Ada Lovelace").first.press("Enter")
    page.wait_for_selector("#detail h2")

    # follow a connection, and back names where it came from
    page.click("#detail details.fold summary")
    page.locator('#detail .links button[data-id="topic:iron"]').click()
    page.wait_for_selector("#detail h2:text('iron')")
    back = page.locator("#detail #panel-back")
    assert back.count() == 1
    assert "Ada Lovelace" in back.inner_text()
    # it is at the top of the panel, above everything else in it
    box, panel = back.bounding_box(), page.locator("#detail").bounding_box()
    assert box["y"] - panel["y"] < 40 and box["x"] - panel["x"] < 40

    # one more hop, then back twice returns the way it came rather than jumping to the start
    page.click("#detail details.fold summary")
    page.locator('#detail .links button[data-id="person:grace"]').first.click()
    page.wait_for_selector("#detail h2:text('Grace Hopper')")
    page.click("#detail #panel-back")
    page.wait_for_selector("#detail h2:text('iron')")
    page.click("#detail #panel-back")
    page.wait_for_selector("#detail h2:text('Ada Lovelace')")
    assert "What is here" in page.locator("#detail #panel-back").inner_text()
    assert errors == []


def test_a_kind_the_template_never_named_loads_clean_in_its_own_colour(open_page):
    """graph.html: `SIZE[n.kind] || SIZE.org` back to `SIZE[n.kind]` -- a group node then
    throws in `radius` before the first frame, and the page is blank."""
    graph = sample_graph()
    graph["nodes"].append({"id": "group:owls", "label": "night owl", "kind": "group",
                           "mentions": 1, "attrs": {}, "messages": []})
    graph["edges"].append({"source": "person:ada", "target": "group:owls", "rel": "member_of",
                           "weight": 1, "messages": []})
    page, errors = open_page(graph)
    settle(page)
    assert errors == []
    fills = page.evaluate(
        "[...document.querySelectorAll('.node path.mark')].map(e => getComputedStyle(e).fill)")
    assert len(fills) == len(graph["nodes"])
    assert "rgb(0, 0, 0)" not in fills
    colour = page.evaluate("(JSON.parse(document.getElementById('data').textContent).kinds"
                           ".find(k => k.k === 'group') || {}).colour")
    assert colour and colour.startswith("#")


def test_the_controls_row_sits_at_the_bottom_right_of_the_graph_and_nothing_scrolls(open_page):
    """Driven 2026-09-05: the split left the footbar's rule behind, and the legend, the
    counts, the view switch and the refresh button stacked down the left and pushed the
    page into scrolling. Fails when `.footbar` loses its position or its flex row."""
    page, errors = open_page()
    settle(page)
    box = page.evaluate("""() => {
        const wrap = document.querySelector('.graph-wrap').getBoundingClientRect();
        const bar = document.querySelector('.footbar').getBoundingClientRect();
        const chips = [...document.querySelectorAll('.footbar > *')]
            .map(el => el.getBoundingClientRect()).filter(r => r.width);
        return { right: wrap.right - bar.right, bottom: wrap.bottom - bar.bottom,
                 row: new Set(chips.map(r => Math.round(r.top))).size,
                 scrolls: document.documentElement.scrollHeight > window.innerHeight + 1 };
    }""")
    assert 0 <= box["right"] <= 20 and 0 <= box["bottom"] <= 20, box
    assert box["row"] == 1, "the legend, the counts and the switch share one row"
    assert not box["scrolls"]
    assert errors == []


def a_graph_of(n):
    """``n`` people on a ring of topics, enough that the layout spreads well past the spiral
    d3 starts from."""
    nodes, edges = [], []
    for i in range(n):
        nodes.append({"id": f"person:p{i}", "label": f"Person {i}", "kind": "person",
                      "mentions": 1 + i % 3, "attrs": {"member": True}, "messages": []})
        nodes.append({"id": f"topic:t{i}", "label": f"topic {i}", "kind": "topic",
                      "mentions": 2, "attrs": {}, "messages": []})
        edges.append({"source": f"person:p{i}", "target": f"topic:t{i}", "rel": "works_on",
                      "weight": 1, "messages": []})
        edges.append({"source": f"person:p{i}", "target": f"topic:t{(i + 1) % n}",
                      "rel": "interested_in", "weight": 1, "messages": []})
    return {"nodes": nodes, "edges": edges, "messages": {}, "stats": {"messages": 0}, "meta": {}}


def test_the_view_follows_the_layout_while_it_spreads_and_stops_when_the_reader_moves(open_page):
    """Driven 2026-09-05 on a 321-node graph: the frame taken 1.5 s in held a knot, the
    layout then spread for a minute, and 315 of 321 marks sat outside the view the whole
    time. The layout here is held in motion (``alphaTarget``) so the end-of-simulation
    frame cannot stand in for following. Fails when the tick no longer re-frames, and when
    a drag no longer stops it."""
    page, errors = open_page(a_graph_of(160))
    settle(page)
    # a knot, framed -- then the same nodes thrown wide, with the layout still running
    page.evaluate("""() => {
        const M = window.graphModel, sim = M.view2d.sim;
        const put = (spread) => M.nodes.forEach((n, i) => {
            const a = i * 2.4, r = spread * Math.sqrt(0.5 + i);
            n.x = r * Math.cos(a); n.y = r * Math.sin(a); n.vx = n.vy = 0;
        });
        put(6);
        M.fit();
        put(220);
        sim.alphaTarget(0.3).restart();
    }""")
    # the re-frame rides on the tick, and a loaded machine raises fewer of them
    page.wait_for_function(f"() => ({OUTSIDE})() === 0", timeout=60_000)
    assert page.evaluate("() => window.graphModel.view2d.sim.alpha()") > 0.05, \
        "the layout is still moving, which is the case under test"

    # a drag is the reader's own; the view stays where they put it
    spot = an_empty_spot(page)
    assert spot, "no canvas to drag from"
    page.mouse.move(spot["x"], spot["y"])
    page.mouse.down()
    page.mouse.move(spot["x"] - 400, spot["y"] - 200, steps=8)
    page.mouse.up()
    page.wait_for_timeout(1500)
    assert outside_the_view(page) > 0, "and it is not dragged back"
    page.evaluate("() => window.graphModel.view2d.sim.alphaTarget(0)")
    assert errors == []


def an_empty_spot(page):
    """A point over the canvas and nothing else, in the quarter of the graph a drag of 400
    by 200 leaves on screen. A drag that starts on a mark moves that mark, and one that
    starts on a link's hit line is that link's; neither pans the view."""
    return page.evaluate("""() => {
        const wrap = document.querySelector('.graph-wrap').getBoundingClientRect();
        const svg = document.querySelector('#graph');
        for (let y = wrap.top + wrap.height * 0.55; y < wrap.bottom - 30; y += 7) {
            for (let x = wrap.left + wrap.width * 0.55; x < wrap.right - 30; x += 7) {
                if (document.elementFromPoint(x, y) === svg) return { x, y };
            }
        }
        return null;
    }""")


#: how many marks lie outside the pane the graph is drawn in
OUTSIDE = """() => {
    const wrap = document.querySelector('.graph-wrap').getBoundingClientRect();
    return [...document.querySelectorAll('#graph g.node path.mark')]
        .map(el => el.getBoundingClientRect())
        .filter(r => r.left < wrap.left || r.right > wrap.right
                     || r.top < wrap.top || r.bottom > wrap.bottom).length;
}"""


def outside_the_view(page):
    return page.evaluate(OUTSIDE)


@pytest.mark.timeout(270)
def test_the_2d_view_frames_every_node_once_the_layout_has_settled(open_page):
    """Driven 2026-09-05: the frame taken at 1.5 s, while d3's starting spiral is still a
    knot, was kept as final and the settled graph ran off the corner of the view. Fails
    when the end of the simulation no longer re-frames."""
    page, errors = open_page(a_graph_of(160))
    # the first frame, taken while d3's starting spiral is still a knot -- what a slow
    # machine's 1.5 s fallback does on a graph this size; headless has spread the layout
    # long before the page has loaded, so the knot is put back and framed by hand
    page.evaluate("""() => {
        const M = window.graphModel, sim = M.view2d.sim;
        sim.stop();
        M.nodes.forEach((n, i) => {
            const r = 10 * Math.sqrt(0.5 + i), a = i * 2.4;
            n.x = r * Math.cos(a); n.y = r * Math.sin(a); n.vx = n.vy = 0;
        });
        M.fit();
        sim.alpha(1).restart();
    }""")
    settle(page)
    page.wait_for_function("() => window.graphModel.view2d.sim.alpha() < 0.005", timeout=180_000)
    page.wait_for_timeout(600)
    outside = outside_the_view(page)
    assert outside == 0, f"{outside} nodes lie outside the view"
    assert errors == []


def test_the_map_draws_one_marker_for_every_geocoded_entry(open_page, tmp_path):
    """The two who said where they are become two dots; the other two do not.

    Fails when `render` stops reading `lat`/`lon` off the nodes for the map's points.
    """
    from poolhouse.graph.places import geocode

    where = {"Turin": (45.07, 7.69), "Lyon": (45.76, 4.84)}

    def lookup(place, **_kwargs):
        found = where.get(place)
        return None if found is None else {"lat": found[0], "lon": found[1],
                                           "display": place, "type": "city"}

    graph = sample_graph()
    graph["nodes"][0]["attrs"]["place"] = "Turin"
    graph["nodes"][1]["attrs"]["place"] = "Lyon"
    placed = geocode(graph, tmp_path / "cache.json", lookup=lookup, log=lambda _line: None)

    page, errors = open_page(placed)
    page.wait_for_selector("#map circle.dot")
    assert page.locator("#map circle.dot").count() == 2
    assert page.locator("#located").inner_text() == "2"
    assert errors == []


@pytest.mark.slow
def test_the_panes_fill_the_column_without_the_map(open_page):
    """`grid-row: -1` put them in an implicit fourth row and left the tall one empty."""
    graph = {"nodes": [{"id": f"n{i}", "label": f"node {i}", "kind": "clause",
                        "attrs": {}, "mentions": 1} for i in range(20)], "edges": []}
    pg, _ = open_page(graph)
    pg.wait_for_timeout(2500)
    aside = pg.evaluate("document.querySelector('aside').getBoundingClientRect().height")
    two = pg.evaluate("document.querySelector('.two').getBoundingClientRect().height")
    rows = pg.evaluate("getComputedStyle(document.querySelector('aside')).gridTemplateRows")
    sizes = [float(one.rstrip("px")) for one in rows.split()]
    assert len(sizes) == 3, rows          # a fourth row means the panes fell out of the grid
    assert abs(sizes[-1] - two) < 2, (sizes, two)   # and the tall row is the one they fill
    assert two > 0 and aside > 0


def test_the_two_d_view_opens_in_the_states_the_kinds_asked_for(open_page):
    """A kind that opens `hide` is carried but not drawn, one that opens `remove` is not in
    the layout at all, and searching a hidden node's name draws it.

    Fails when graph-view builds the simulation from every node the page carries, or when the
    marks are created without the state page-model resolved for them.
    """
    graph = {
        "nodes": [
            {"id": "person:ada", "label": "Ada Lovelace", "kind": "person", "mentions": 2,
             "attrs": {}, "messages": []},
            {"id": "person:grace", "label": "Grace Hopper", "kind": "person", "mentions": 1,
             "attrs": {}, "messages": []},
            {"id": "topic:iron", "label": "iron", "kind": "topic", "mentions": 1,
             "attrs": {}, "messages": []},
            {"id": "org:quenlow", "label": "Quenlow Robotics", "kind": "org", "mentions": 1,
             "attrs": {}, "messages": []},
        ],
        "edges": [{"source": "person:ada", "target": "topic:iron", "rel": "works_on",
                   "weight": 1, "messages": []}],
        "messages": {}, "stats": {}, "meta": {},
    }
    kinds = [{"k": "person", "label": "People", "shape": "circle"},
             {"k": "topic", "label": "Topics", "shape": "triangle", "start": "hide"},
             {"k": "org", "label": "Orgs", "shape": "square", "start": "remove"}]
    page, errors = open_page(graph, kinds=kinds)
    settle(page)

    drawn = "document.querySelectorAll('#graph g.node:not(.gone)').length"
    simulated = "window.graphModel.view2d.sim.nodes().map(n => n.id)"
    assert page.evaluate(drawn) == 2
    assert sorted(page.evaluate(simulated)) == ["person:ada", "person:grace", "topic:iron"]

    page.fill("#gq", "iron")
    page.wait_for_function(f"() => {drawn} === 3")
    assert sorted(page.evaluate(simulated)) == ["person:ada", "person:grace", "topic:iron"]

    page.fill("#gq", "")
    page.wait_for_function(f"() => {drawn} === 2")
    assert errors == []


WORDS = ["clause", "annex", "schedule", "limit", "channel", "vessel", "feeder", "record",
         "review", "report", "inspection", "tolerance", "margin", "boundary", "interface"]


def a_crowd_of(n, per_node=2.7):
    """``n`` nodes at the edge density and label length a read corpus reaches.

    The ends of each edge are two coprime strides over the ids, which mixes them across the
    whole graph without a generator.
    """
    nodes = [{"id": f"n{i}", "kind": ["person", "org", "topic"][i % 3], "mentions": 1 + i % 4,
              "label": " ".join(WORDS[(i * 5 + w * 7) % len(WORDS)] for w in range(4))[:56]
                       + f" {i}",
              "attrs": {}, "messages": []} for i in range(n)]
    edges = []
    for i in range(int(n * per_node)):
        a, b = (i * 7 + 3) % n, (i * 13 + 11) % n
        if a != b:
            edges.append({"source": f"n{a}", "target": f"n{b}", "weight": 1 + i % 3,
                          "rel": ["works_on", "interested_in", "works_at"][i % 3],
                          "messages": []})
    return {"nodes": nodes, "edges": edges, "messages": {}, "stats": {"messages": 0},
            "meta": {}}


#: what the marks left on screen once the layout has settled: how far each one sits from its
#: nearest neighbour, and how much of the view any mark falls in
SPREAD = """() => {
    const wrap = document.querySelector('.graph-wrap').getBoundingClientRect();
    const pts = [...document.querySelectorAll('#graph g.node:not(.gone) path.mark')]
        .map(el => { const r = el.getBoundingClientRect();
                     return [r.left + r.width / 2 - wrap.left, r.top + r.height / 2 - wrap.top,
                             r.width / 2]; });
    const n = pts.length;
    const X = Float64Array.from(pts.map(p => p[0])), Y = Float64Array.from(pts.map(p => p[1]));
    let sum = 0;
    for (let i = 0; i < n; i++) {
        let best = Infinity;
        for (let j = 0; j < n; j++) {
            if (j === i) continue;
            const dx = X[j] - X[i], dy = Y[j] - Y[i], d = dx * dx + dy * dy;
            if (d < best) best = d;
        }
        if (best < Infinity) sum += Math.sqrt(best);
    }
    const g = 20, cols = Math.ceil(wrap.width / g), rows = Math.ceil(wrap.height / g);
    const hit = new Set();
    for (const [x, y] of pts) hit.add(Math.floor(x / g) + ':' + Math.floor(y / g));
    const mid = a => a.slice().sort((p, q) => p - q)[Math.floor(a.length / 2)];
    return { drawn: n, nn: n ? sum / n : 0, occupied: hit.size / (cols * rows),
             radius: n ? mid(pts.map(p => p[2])) : 0 };
}"""


#: The same forces the page runs on rAF, run straight through and drawn once. A settled
#: 3,000-node layout is four minutes of animated ticks and five seconds of these.
SETTLE = """(ticks) => {
    const M = window.graphModel, sim = M.view2d.sim;
    const drawn = sim.on('tick');
    sim.stop(); sim.alphaTarget(0); sim.alpha(1);
    for (let i = 0; i < ticks; i++) sim.tick();
    drawn(); M.fit();
    return sim.alpha();
}"""


def settled(page, ticks=400, ms=180_000):
    """Runs the layout through ``ticks`` and reads `SPREAD` and the link layer's ink."""
    page.wait_for_selector(".graph-wrap:not(.settling)", timeout=ms)
    page.evaluate(SETTLE, ticks)
    page.wait_for_timeout(1200)
    got = page.evaluate(SPREAD)
    got["ink"] = float(page.evaluate(
        "() => getComputedStyle(document.querySelector('#graph g.links')).opacity"))
    return got


@pytest.mark.timeout(270)
def test_the_links_give_way_to_the_marks_at_thousands_of_nodes(open_page):
    """Measured 2026-09-10 on 3,000 nodes at 2.7 edges each: 8,095 lines and their arrowheads
    inked 44% of the pane against 8% for the marks, and the graph read as one grey mass. The
    layer's ink falls with the number of links drawn in it. Fails when it is drawn full
    strength whatever the count."""
    page, errors = open_page(a_crowd_of(3000))
    got = settled(page)
    assert got["drawn"] == 3000
    assert got["ink"] < 0.4, got
    # and the marks still spread over the view rather than knotting in the middle of it
    assert got["nn"] > 7.0, got
    assert got["occupied"] > 0.4, got
    assert errors == []


@pytest.mark.timeout(270)
def test_a_forty_node_graph_draws_the_way_it_did(open_page):
    """A graph small enough to read whole keeps every link at full strength. Fails when the
    ink scaling reaches below the count it starts at."""
    page, errors = open_page(a_crowd_of(40))
    got = settled(page)
    assert got["drawn"] == 40
    assert got["ink"] == 1.0, got
    assert got["nn"] > 30, got
    assert errors == []


#: frames raised over ``ms``, and how many of them replaced the 3D labels
FRAMES = """(ms) => new Promise(done => {
    const first = window.graphModel.label3dRuns;
    let frames = 0;
    const t0 = performance.now();
    const tick = () => { frames++;
        if (performance.now() - t0 < ms) requestAnimationFrame(tick);
        else done({ frames, passes: window.graphModel.label3dRuns - first }); };
    requestAnimationFrame(tick);
})"""


@pytest.mark.timeout(450)
def test_the_3d_labels_are_left_alone_on_a_frame_that_changed_nothing(open_page):
    """Measured 2026-09-10 on 3,000 nodes: a still 3D view spent 435 ms of every three
    seconds reprojecting labels that had not moved, 62 ms on each of the seven frames it
    raised. Fails when the pass runs on frames that changed nothing."""
    page, errors = open_page(a_crowd_of(3000), view="3d")
    page.wait_for_function("() => window.graphModel.g3", timeout=180_000)
    page.wait_for_function("() => window.graphModel.label3dRuns > 0", timeout=180_000)
    # the reader's still view: the layout finished and the camera is not turning
    page.evaluate("() => { window.graphModel.setSpin(false);"
                  " window.graphModel.g3.cooldownTicks(0); }")
    for _ in range(30):
        settling = page.evaluate(FRAMES, 1500)
        if settling["frames"] >= 3 and settling["passes"] == 0:
            break
    for _ in range(10):
        still = page.evaluate(FRAMES, 2000)
        if still["frames"] >= 3:
            break
    assert still["frames"] >= 3, still
    assert still["passes"] == 0, still

    was = page.evaluate("() => window.graphModel.label3dRuns")
    page.evaluate("() => window.graphModel.g3.cameraPosition({ x: 300, y: 200, z: 1400 })")
    page.wait_for_timeout(2000)
    assert page.evaluate("() => window.graphModel.label3dRuns") > was
    assert errors == []


# -- the names on the marks and the words on the arrows -----------------------------------

SHOWN_NAMES = """() => [...document.querySelectorAll('#graph g.node:not(.hushed):not(.gone) text')]
    .map(t => { const r = t.getBoundingClientRect();
                return { id: t.parentNode.__data__.id, said: t.textContent,
                         left: r.left, top: r.top, right: r.right, bottom: r.bottom }; })"""


#: the leading a glyph box carries above and below the line the pass places
LEADING = 2


def overlapping(boxes):
    """Every pair of names whose letters share more than the leading."""
    clashes = []
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            across = min(a["right"], b["right"]) - max(a["left"], b["left"])
            down = min(a["bottom"], b["bottom"]) - max(a["top"], b["top"])
            if across > 0 and down > LEADING:
                clashes.append((a["said"], b["said"], round(across), round(down)))
    return clashes


@pytest.mark.timeout(270)
def test_a_mark_is_named_and_no_name_is_drawn_over_another(open_page):
    """`graph-labels` places the names in screen pixels: the node that matters most claims
    its box, and one that would land on a neighbour is left off rather than drawn over it.

    Fails when the labels are never created, and when the collision pass is dropped so that
    every name is drawn.
    """
    page, errors = open_page(a_graph_of(120))
    settle(page)
    # the pass runs on the tick, so the names are read against the marks it last placed them by
    page.wait_for_function("() => window.graphModel.view2d.sim.alpha() < 0.005", timeout=180_000)
    page.wait_for_timeout(600)
    page.wait_for_function(f"() => ({SHOWN_NAMES})().length > 5")
    shown = page.evaluate(SHOWN_NAMES)
    assert 5 < len(shown) < 240, "a pane with every name on it has not placed any of them"
    assert all(s["said"] for s in shown), "a name was placed with nothing written in it"
    assert overlapping(shown) == []
    assert errors == []


def test_the_words_on_the_arrows_are_drawn_and_the_panel_takes_them_away(open_page):
    """The relation is written along its own arrow, and `Labels · Edge names · hide` in the
    display panel takes every one of them off. Fails when the edge pass never runs, and when
    it ignores what the panel says."""
    page, errors = open_page()
    settle(page)
    said = "() => [...document.querySelectorAll('#graph text.elabel:not(.hushed)')].map(t => t.textContent)"
    page.wait_for_function(f"() => ({said})().length > 0")
    assert "works on" in page.evaluate(said)

    page.click("#display-btn")
    page.locator("#panel .row", has_text="Edge names").get_by_role(
        "button", name="hide", exact=True).click()
    page.wait_for_function(f"() => ({said})().length === 0")
    assert errors == []


def test_the_name_of_what_you_clicked_is_never_left_off(open_page):
    """A name you asked to see is placed whatever it overlaps. With every mark moved onto one
    spot, where no label can be placed clear of another, the entry that was clicked and the
    ones joined to it are named and nothing else is.

    Fails when the selection is not exempt from the collision pass.
    """
    page, errors = open_page(a_crowd_of(120))
    settle(page)
    hub = page.evaluate("""() => { const M = window.graphModel; let best = null, most = -1;
        for (const n of M.nodes) { const near = (M.neighbors.get(n.id) || new Set()).size;
          if (near > most) { most = near; best = n.id; } }
        return best; }""")
    box = box_at_rest(page, """(id) => [...document.querySelectorAll('#graph g.node')]
        .find(g => g.__data__.id === id).querySelector('path.mark').getBoundingClientRect()""", hub)
    page.mouse.click((box["left"] + box["right"]) / 2, (box["top"] + box["bottom"]) / 2)
    page.wait_for_function("(id) => window.graphModel.selected === id", arg=hub)
    page.wait_for_timeout(700)

    page.evaluate("""() => {
        const M = window.graphModel;
        M.view2d.sim.stop();
        M.nodes.forEach(n => { n.x = 400; n.y = 400; });
        M.layoutLabels();
    }""")
    named = {s["id"] for s in page.evaluate(SHOWN_NAMES)}
    drawn = set(page.evaluate(
        "() => [...document.querySelectorAll('#graph g.node:not(.gone)')].map(g => g.__data__.id)"))
    joined = set(page.evaluate(
        "(id) => [id, ...(window.graphModel.neighbors.get(id) || [])]", hub)) & drawn
    assert len(joined) > 1, "an entry joined to nothing does not test this"
    assert named == joined, (sorted(named), sorted(joined))
    assert errors == []
