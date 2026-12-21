"""The tray icon, against a stand-in for the panel on a private D-Bus."""
import os
import shutil
import subprocess
import time

import pytest

from understeer import DATA_DIR, device

gi = pytest.importorskip("gi")
from gi.repository import Gio, GLib  # noqa: E402

from understeer.ui import tray  # noqa: E402

# The panel stand-in below registers its object like the tray does.
# PyGObject on Python 3.14 warns about asyncio internals when the test turns
# the main loop by hand; neither is Understeer's code.
pytestmark = [
    pytest.mark.filterwarnings("ignore:Gio.DBusConnection.register_object is deprecated"),
    pytest.mark.filterwarnings("ignore::DeprecationWarning:gi.events"),
]

ICON = DATA_DIR / "io.github.JamDaBam.Understeer.png"
WATCHER_XML = """
<node><interface name="org.kde.StatusNotifierWatcher">
  <method name="RegisterStatusNotifierItem">
    <arg name="service" type="s" direction="in"/></method>
</interface></node>"""


def spin(condition, seconds=5):
    context = GLib.MainContext.default()
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        context.iteration(False)
        time.sleep(0.005)
    return condition()


def connect(address):
    return Gio.DBusConnection.new_for_address_sync(
        address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
        | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)


@pytest.fixture
def bus():
    if not shutil.which("dbus-daemon"):
        if os.environ.get("CI"):
            pytest.fail("dbus-daemon is needed on CI")
        pytest.skip("dbus-daemon not installed")
    daemon = subprocess.Popen(
        ["dbus-daemon", "--session", "--nofork", "--nopidfile", "--print-address=1"],
        stdout=subprocess.PIPE, text=True)
    # Only the address is read from it; closed right after, also if reading
    # fails, so the pipe isn't left for the garbage collector
    with daemon.stdout:
        address = daemon.stdout.readline().strip()
    yield address
    daemon.terminate()
    daemon.wait(timeout=10)


@pytest.fixture
def panel(bus):
    """A StatusNotifierWatcher that records the items registering."""
    conn = connect(bus)
    items = []

    def call(_c, sender, _p, _i, method, params, invocation):
        items.append(params.unpack()[0])
        invocation.return_value(None)
    info = Gio.DBusNodeInfo.new_for_xml(WATCHER_XML).interfaces[0]
    conn.register_object("/StatusNotifierWatcher", info, call, None, None)
    owner = Gio.bus_own_name_on_connection(
        conn, tray.WATCHER, Gio.BusNameOwnerFlags.NONE, None, None)
    spin(lambda: False, 0.2)
    yield conn, items
    Gio.bus_unown_name(owner)


@pytest.fixture
def item(bus):
    calls = {"open": [], "quit": 0}

    def texts():
        return {"title": "Understeer", "tooltip": "Applies presets",
                "open": "Open Understeer", "quit": "Quit"}

    def quit_():
        calls["quit"] += 1
    t = tray.Tray(ICON, texts, calls["open"].append, quit_, connection=connect(bus))
    yield t, calls
    t.stop()


def call(conn, name, path, interface, method, params):
    """A D-Bus call that lets the main loop run meanwhile: the tray answers
    from the same thread."""
    result = []
    conn.call(name, path, interface, method, params, None,
              Gio.DBusCallFlags.NONE, 2000, None,
              lambda c, r: result.append(c.call_finish(r)))
    assert spin(lambda: result), f"no answer to {method}"
    return result[0].unpack()


def get(conn, name, path, interface, prop):
    return call(conn, name, path, "org.freedesktop.DBus.Properties", "Get",
                GLib.Variant("(ss)", (interface, prop)))[0]


def test_pixmaps_are_argb():
    pixmaps = tray.argb_pixmaps(ICON, sizes=(16, 32))
    assert [(w, h, len(data)) for w, h, data in pixmaps] == \
        [(16, 16, 16 * 16 * 4), (32, 32, 32 * 32 * 4)]
    assert tray.argb_pixmaps(DATA_DIR / "missing.png") == []


def test_registers_with_the_panel(panel, item):
    conn, items = panel
    t, _calls = item
    assert t.start()
    assert spin(lambda: t.registered)
    assert items == [t.name]
    sni = "org.kde.StatusNotifierItem"
    assert get(conn, t.name, tray.ITEM_PATH, sni, "Title") == "Understeer"
    assert get(conn, t.name, tray.ITEM_PATH, sni, "Status") == "Active"
    assert get(conn, t.name, tray.ITEM_PATH, sni, "Menu") == tray.MENU_PATH
    sizes = [p[0] for p in get(conn, t.name, tray.ITEM_PATH, sni, "IconPixmap")]
    assert sizes == list(tray.ICON_SIZES)
    assert get(conn, t.name, tray.ITEM_PATH, sni, "ToolTip")[2:] == \
        ("Understeer", "Applies presets")


def test_menu_opens_and_quits(panel, item):
    conn, _items = panel
    t, calls = item
    t.start()
    spin(lambda: t.registered)
    menu = "com.canonical.dbusmenu"
    _revision, (root, _props, children) = call(
        conn, t.name, tray.MENU_PATH, menu, "GetLayout",
        GLib.Variant("(iias)", (0, -1, [])))
    labels = [c[1].get("label") for c in children]
    assert root == 0 and labels == ["Open Understeer", None, "Quit"]
    call(conn, t.name, tray.MENU_PATH, menu, "Event",
         GLib.Variant("(isvu)", (tray.Tray.QUIT, "clicked", GLib.Variant("i", 0), 0)))
    assert spin(lambda: calls["quit"] == 1)
    call(conn, t.name, tray.MENU_PATH, menu, "Event",
         GLib.Variant("(isvu)", (tray.Tray.OPEN, "clicked", GLib.Variant("i", 0), 0)))
    assert spin(lambda: calls["open"] == [None])


def test_click_shows_the_window_with_the_token(panel, item):
    conn, _items = panel
    t, calls = item
    t.start()
    spin(lambda: t.registered)
    sni = "org.kde.StatusNotifierItem"
    call(conn, t.name, tray.ITEM_PATH, sni, "ProvideXdgActivationToken",
         GLib.Variant("(s)", ("token-1",)))
    call(conn, t.name, tray.ITEM_PATH, sni, "Activate", GLib.Variant("(ii)", (0, 0)))
    assert spin(lambda: calls["open"] == ["token-1"])


def test_registers_when_the_panel_comes_later(bus, item):
    """E.g. Understeer started at login before the panel, or the panel
    restarted."""
    t, _calls = item
    t.start()                       # no panel yet: waits for it
    spin(lambda: False, 0.3)
    assert not t.registered
    conn = connect(bus)
    items = []

    def register(_c, _s, _p, _i, _m, params, invocation):
        items.append(params.unpack()[0])
        invocation.return_value(None)
    info = Gio.DBusNodeInfo.new_for_xml(WATCHER_XML).interfaces[0]
    conn.register_object("/StatusNotifierWatcher", info, register, None, None)
    Gio.bus_own_name_on_connection(conn, tray.WATCHER, Gio.BusNameOwnerFlags.NONE,
                                   None, None)
    assert spin(lambda: t.registered) and items == [t.name]


def test_stop_releases_the_name(panel, item):
    conn, _items = panel
    t, _calls = item
    t.start()
    spin(lambda: t.registered)
    t.stop()
    assert not t.running

    def gone():
        return not call(conn, "org.freedesktop.DBus", "/org/freedesktop/DBus",
                        "org.freedesktop.DBus", "NameHasOwner",
                        GLib.Variant("(s)", (t.name,)))[0]
    assert spin(gone)


@pytest.fixture
def with_presets(bus):
    state = {"presets": [("Daily", "a", False), ("GT3_Race", "b", True)],
             "applied": []}

    def texts():
        return {"title": "Understeer", "tooltip": "", "open": "Open", "quit": "Quit"}
    t = tray.Tray(ICON, texts, lambda token: None, lambda: None,
                  presets=lambda: state["presets"],
                  apply_preset=state["applied"].append, connection=connect(bus))
    yield t, state
    t.stop()


def layout(conn, t):
    return call(conn, t.name, tray.MENU_PATH, "com.canonical.dbusmenu",
                "GetLayout", GLib.Variant("(iias)", (0, -1, [])))


def click(conn, t, item_id):
    call(conn, t.name, tray.MENU_PATH, "com.canonical.dbusmenu", "Event",
         GLib.Variant("(isvu)", (item_id, "clicked", GLib.Variant("i", 0), 0)))


def test_menu_lists_the_presets(panel, with_presets):
    conn, _items = panel
    t, state = with_presets
    t.start()
    spin(lambda: t.registered)
    _revision, (_root, _props, children) = layout(conn, t)
    labels = [c[1].get("label") for c in children]
    assert labels == ["Open", None, "Daily", "GT3__Race", None, "Quit"]
    presets = [c for c in children if c[1].get("toggle-type") == "radio"]
    assert [c[1]["toggle-state"] for c in presets] == [0, 1]
    click(conn, t, presets[0][0])
    assert spin(lambda: state["applied"] == ["a"])


def test_locked_preset_menu_retires_stale_item_ids(panel, with_presets):
    conn, _items = panel
    t, state = with_presets
    t.start()
    assert spin(lambda: t.registered)
    old = preset_ids(conn, t)
    t.set_presets_enabled(False)
    _revision, (_root, _props, children) = layout(conn, t)
    disabled = [c[0] for c in children if c[1].get("enabled") is False]
    assert len(disabled) == len(old) == 2
    assert not set(disabled) & set(old)
    for item in old + disabled:
        click(conn, t, item)
    t.set_presets_enabled(True)
    current = preset_ids(conn, t)
    assert not set(current) & set(old + disabled)
    for item in old + disabled:
        click(conn, t, item)
    click(conn, t, current[1])
    assert spin(lambda: state["applied"])
    assert state["applied"] == ["b"]


def test_menu_changes_with_the_presets(panel, with_presets):
    conn, _items = panel
    t, state = with_presets
    t.start()
    spin(lambda: t.registered)
    revision, (_root, _props, children) = layout(conn, t)
    first = [c[0] for c in children if c[1].get("toggle-type") == "radio"][0]
    updates = []
    conn.signal_subscribe(None, "com.canonical.dbusmenu", "LayoutUpdated",
                          tray.MENU_PATH, None, Gio.DBusSignalFlags.NONE,
                          lambda *args: updates.append(args[5].unpack()))
    # The list changes while the menu is open: a click still means the
    # preset that was shown
    state["presets"] = [("New", "c", False)] + state["presets"]
    t.update_menu()
    assert spin(lambda: updates) and updates[0][0] > revision
    click(conn, t, first)
    assert spin(lambda: state["applied"] == ["a"])
    _revision, (_root, _props, children) = layout(conn, t)
    assert [c[1].get("label") for c in children][2:5] == ["New", "Daily", "GT3__Race"]


def test_menu_without_presets(panel, item):
    conn, _items = panel
    t, _calls = item
    t.start()
    spin(lambda: t.registered)
    _revision, (_root, _props, children) = layout(conn, t)
    assert [c[1].get("label") for c in children] == ["Open Understeer", None, "Quit"]


def test_folders_are_submenus(panel, with_presets):
    conn, _items = panel
    t, state = with_presets
    state["presets"] = [("Daily", "a", False),
                        ("BeamNG", [("Drift", "b", True), ("Climb", "c", False)]),
                        ("Rally", [("Stage", "d", False)])]
    t.start()
    spin(lambda: t.registered)
    _revision, (_root, _props, children) = layout(conn, t)
    # A folder has no check mark: KDE would show a choice, no submenu
    assert all(c[1].get("toggle-type", "") == "" for c in children
               if c[1].get("children-display") == "submenu")
    top = [(c[1].get("label"), c[1].get("children-display"), c[1].get("toggle-state"))
           for c in children]
    assert top == [("Open", None, None), (None, None, None), ("Daily", "", 0),
                   ("BeamNG", "submenu", None), ("Rally", "submenu", None),
                   (None, None, None), ("Quit", None, None)]
    beamng = children[3]
    assert [(c[1]["label"], c[1]["toggle-state"]) for c in beamng[2]] == \
        [("Drift", 1), ("Climb", 0)]
    # The panel may ask for one submenu only
    _revision, (folder_id, props, kids) = call(
        conn, t.name, tray.MENU_PATH, "com.canonical.dbusmenu", "GetLayout",
        GLib.Variant("(iias)", (beamng[0], -1, [])))
    assert folder_id == beamng[0] and props["label"] == "BeamNG"
    assert [k[1]["label"] for k in kids] == ["Drift", "Climb"]
    # Only one level asked for: the children without theirs
    _revision, (_root, _props, shallow) = call(
        conn, t.name, tray.MENU_PATH, "com.canonical.dbusmenu", "GetLayout",
        GLib.Variant("(iias)", (0, 1, [])))
    assert all(c[2] == [] for c in shallow)
    click(conn, t, beamng[2][1][0])
    assert spin(lambda: state["applied"] == ["c"])
    click(conn, t, beamng[0])               # the folder itself: nothing
    spin(lambda: False, 0.2)
    assert state["applied"] == ["c"]


def test_submenus_are_read_again(panel, with_presets):
    """KDE reads only the level named in LayoutUpdated and asks AboutToShow
    before a submenu opens; both must lead to fresh check marks."""
    conn, _items = panel
    t, state = with_presets
    state["presets"] = [("BeamNG", [("Drift", "b", True), ("Climb", "c", False)])]
    t.start()
    spin(lambda: t.registered)
    _revision, (_root, _props, children) = layout(conn, t)
    folder = children[2][0]
    menu = "com.canonical.dbusmenu"
    assert call(conn, t.name, tray.MENU_PATH, menu, "AboutToShow",
                GLib.Variant("(i)", (folder,))) == (True,)
    assert call(conn, t.name, tray.MENU_PATH, menu, "AboutToShowGroup",
                GLib.Variant("(ai)", ([0, folder],))) == ([0, folder], [])
    updates = []
    conn.signal_subscribe(None, menu, "LayoutUpdated", tray.MENU_PATH, None,
                          Gio.DBusSignalFlags.NONE,
                          lambda *args: updates.append(args[5].unpack()[1]))
    state["presets"] = [("BeamNG", [("Drift", "b", False), ("Climb", "c", True)])]
    t.update_menu()
    assert spin(lambda: sorted(updates) == [0, folder])
    _revision, (_id, _props, kids) = call(
        conn, t.name, tray.MENU_PATH, menu, "GetLayout",
        GLib.Variant("(iias)", (folder, 1, [])))
    assert [(k[1]["label"], k[1]["toggle-state"]) for k in kids] == \
        [("Drift", 0), ("Climb", 1)]


def test_ids_stay_with_their_item(panel, with_presets):
    """A folder that goes away and comes back keeps its id, and no id is
    ever a preset once and a folder later: KDE keeps items by id."""
    conn, _items = panel
    t, state = with_presets
    t.start()
    spin(lambda: t.registered)

    def kinds():
        _revision, (_root, _props, children) = layout(conn, t)
        found = {}
        for c in children:
            if c[1].get("children-display") == "submenu":
                found[c[0]] = ("folder", c[1]["label"])
                for k in c[2]:
                    found[k[0]] = ("preset", k[1]["label"])
            elif c[1].get("toggle-type") == "radio":
                found[c[0]] = ("preset", c[1]["label"])
        return found

    seen = {}
    for presets in (
            [("A", [("One", "1", False)]), ("B", [("Two", "2", True)])],
            [("B", [("One", "1", False), ("Two", "2", True)])],        # A emptied
            [("A", [("Two", "2", True)]), ("B", [("One", "1", False)])],  # back
            [("Loose", "3", False), ("A", [("Two", "2", True)])]):
        state["presets"] = presets
        t.update_menu()
        for item_id, what in kinds().items():
            assert seen.setdefault(item_id, what) == what, (item_id, what)
    _revision, (_root, _props, children) = layout(conn, t)
    folder = [c for c in children if c[1].get("children-display") == "submenu"][0]
    assert folder[1]["toggle-type"] == ""               # never a choice
    preset = [c for c in children if c[1].get("toggle-type") == "radio"][0]
    assert preset[1]["children-display"] == ""          # never a submenu


def test_long_names_are_cut(panel, with_presets):
    """A long name would make the whole tray menu as wide."""
    conn, _items = panel
    t, state = with_presets
    long_name = "Nordschleife Endurance for long nights with rain_and_little grip"
    state["presets"] = [(long_name, "a", False), (long_name + " folder", [("Drift", "b", True)])]
    t.start()
    spin(lambda: t.registered)
    _revision, (_root, _props, children) = layout(conn, t)
    preset, folder = children[2][1]["label"], children[3][1]["label"]
    assert preset == "Nordschleife Endurance for long nights…"
    assert folder.startswith("Nordschleife Endurance") and folder.endswith("…")
    assert len(preset) <= 40 and len(folder) <= 40
    assert children[3][2][0][1]["label"] == "Drift"


# -- a preset chosen: bound at the click, applied later with exactly that ----

@pytest.fixture
def binding(bus, monkeypatch):
    """A tray with bind_preset, as the app makes it: what happened, in
    order; the callback queued with GLib.idle_add recorded too."""
    state = {"presets": [("Daily", "a", False)], "log": [], "bound": [],
             "applied": [], "bind": object, "between": None}
    real_idle_add = GLib.idle_add

    def idle_add(callback, *args, **kwargs):
        state["log"].append("queued")
        if state["between"] is not None:
            state["between"]()          # before the queued callback runs
        return real_idle_add(callback, *args, **kwargs)
    monkeypatch.setattr(tray.GLib, "idle_add", idle_add)

    def bind():
        bound = state["bind"]()
        state["log"].append("bind")
        state["bound"].append(bound)
        return bound

    def apply(key, bound=None):
        state["log"].append("apply")
        state["applied"].append((key, bound, len(state["bound"])))

    def texts():
        return {"title": "Understeer", "tooltip": "", "open": "Open", "quit": "Quit"}
    t = tray.Tray(ICON, texts, lambda token: None, lambda: None,
                  presets=lambda: state["presets"], apply_preset=apply,
                  bind_preset=bind, connection=connect(bus))
    yield t, state
    t.stop()


def preset_ids(conn, t):
    _revision, (_root, _props, children) = layout(conn, t)
    return [c[0] for c in children if c[1].get("toggle-type") == "radio"]


def test_a_click_binds_before_its_callback_is_queued(panel, binding):
    conn, _items = panel
    t, state = binding
    t.start()
    spin(lambda: t.registered)
    click(conn, t, preset_ids(conn, t)[0])
    assert spin(lambda: state["applied"])
    assert state["log"] == ["bind", "queued", "apply"]


def test_the_binding_is_handed_on_unchanged_and_never_made_again(panel, binding):
    """Each click binds once; its callback gets exactly that, the same
    object, and nothing is bound while it runs or for it later."""
    conn, _items = panel
    t, state = binding
    t.start()
    spin(lambda: t.registered)
    first = preset_ids(conn, t)[0]
    click(conn, t, first)
    assert spin(lambda: len(state["applied"]) == 1)
    click(conn, t, first)
    assert spin(lambda: len(state["applied"]) == 2)
    spin(lambda: False, 0.2)
    assert len(state["bound"]) == 2 and state["bound"][0] is not state["bound"][1]
    assert [(k, b is state["bound"][i], n)
            for i, (k, b, n) in enumerate(state["applied"])] == \
        [("a", True, 1), ("a", True, 2)]
    assert state["log"] == ["bind", "queued", "apply"] * 2


def test_a_refused_binding_is_handed_on_as_it_is(panel, binding):
    """bind_preset() refusing (no expectation, why): the tray hands on
    exactly that, applies nothing itself and binds nothing else."""
    conn, _items = panel
    t, state = binding
    refused = (None, device.REFUSED_BUSY)
    state["bind"] = lambda: refused
    t.start()
    spin(lambda: t.registered)
    click(conn, t, preset_ids(conn, t)[0])
    assert spin(lambda: state["applied"])
    spin(lambda: False, 0.2)
    assert state["applied"] == [("a", refused, 1)]
    assert state["applied"][0][1] is refused


def test_without_bind_preset_nothing_is_bound(panel, with_presets):
    """The tray of a caller without bind_preset (compatibility): the key
    only, never a binding made up here."""
    conn, _items = panel
    t, state = with_presets
    t.start()
    spin(lambda: t.registered)
    click(conn, t, preset_ids(conn, t)[0])
    assert spin(lambda: state["applied"] == ["a"])


def _tuning_folder(tmp_path, monkeypatch):
    """A tuning folder of hid-fanatecff 0.3.0 (slot 1, Advanced), linked
    to its HID folder with rim_id; CENTER is there and never opened."""
    monkeypatch.setattr(device, "SYSFS_GLOB", str(tmp_path / "ftec_tuning" / "*"))
    monkeypatch.setattr(device, "RUMBLE_GLOB", str(tmp_path / "hid" / "*" / "rumble"))
    d = tmp_path / "ftec_tuning" / "0003:0EB7:0020.0005"
    d.mkdir(parents=True)
    for name, value in dict(SLOT=1, advanced_mode=1, RESET=0, FF=0, SEN=0,
                            DPR=0, FOR=0).items():
        (d / name).write_text(f"{value}\n")
    hid = tmp_path / "hid-devices" / d.name
    hid.mkdir(parents=True)
    (d / "device").symlink_to(hid)
    (d / device.CENTER).write_bytes(b"0\n")
    (hid / "rim_id").write_text("0\n")
    return d


@pytest.mark.parametrize("between", ["nothing", "slot", "menu", "gone and back"])
def test_a_state_seen_after_the_click_makes_its_action_stale(
        panel, binding, tmp_path, monkeypatch, between):
    """The productive path: bound at the click (device.expect_tuning()
    under a TuningGuard); before the queued callback runs, the app sees
    another state and the one of before again. The callback gets the
    binding of the click, never a new one, and the guard refuses it:
    nothing is written. Seen nothing changed, it is still good."""
    d = _tuning_folder(tmp_path, monkeypatch)
    guard = device.TuningGuard()
    conn, _items = panel
    t, state = binding
    state["bind"] = lambda: device.expect_tuning(guard, str(d), 5)
    away = {"slot": ("SLOT", "2\n"), "menu": ("advanced_mode", "0\n")}

    def seen_there_and_back():
        guard.observe(str(d))
        if between in away:
            name, there = away[between]
            back = (d / name).read_text()
            (d / name).write_text(there)
            guard.observe(str(d))
            (d / name).write_text(back)
        elif between == "gone and back":
            guard.observe(None)
        guard.observe(str(d))
    state["between"] = seen_there_and_back
    before = {p.name: p.read_bytes() for p in d.iterdir() if p.is_file()}
    t.start()
    spin(lambda: t.registered)
    click(conn, t, preset_ids(conn, t)[0])
    assert spin(lambda: state["applied"])
    (key, (expected, why), binds), = state["applied"]
    assert why is None and binds == 1 and expected is state["bound"][0][0]
    _permit, refused = device.check_tuning(guard, expected, device.OP_VALUES, {"FF"})
    if between == "nothing":
        assert refused is None
    else:
        assert refused == device.REFUSED_GENERATION
    assert {p.name: p.read_bytes() for p in d.iterdir() if p.is_file()} == before
