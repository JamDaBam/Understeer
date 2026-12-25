#!/usr/bin/env python3
"""Make the screenshots in docs/ for the README and the user guide.

    python3 tools/screenshots.py [work folder]

Runs Understeer on an invisible screen (Xvfb) with its own home folder in
the work folder (a new folder in /tmp if none is given; it is left there
for a look afterwards), a fake wheelbase, example presets, games and
community catalog, and saves docs/screenshot.png, presets.png,
preset-values.png, preset-compare.png, preset-versions.png, select.png,
library.png, games.png, diagnostics.png and hardware.png in a 1040 px window
(higher for hardware.png, to show the device details whole), and wide.png,
the Tuning view in a maximized Full HD window. Nothing of your own configuration is read or changed;
only the covers of the example games are copied from your Steam cache if
it has them (otherwise the tiles show their name). Real hardware and the
network are never used: an attempt is refused and makes the run fail.

Needs Xvfb, like the UI test.
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import traceback

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
SIZE = (1050, 770)      # the window; its shadow takes 5 px of each side
TALL = (1050, 860)      # for the preferences with the device details
WIDE = (1930, 1090)     # a maximized window on a Full HD screen

GAMES = [   # Steam app id, name, preset
    (805550, "Assetto Corsa Competizione", "Spa GT3"),
    (244210, "Assetto Corsa", "GT3 Endurance"),
    (284160, "BeamNG.drive", "BeamNG Drift"),
    (690790, "DiRT Rally 2.0", "Rally Stage"),
]
RUNNING = 284160
BASE = {"SEN": 900, "FF": 70, "FOR": 100, "SPR": 0, "DPR": 0, "FFS": 1,
        "FEI": 30, "INT": 0, "NDP": 0, "NFR": 0, "NIN": 0, "SHO": 80,
        "DRI": 0, "brF": 50, "BLI": 0, "FUL": 0, "ACP": 1}
PRESETS = [     # name, folder, changes to BASE
    ("Daily Driving", None, {"SEN": 900, "FF": 60}),
    ("GT3 Endurance", None, {"SEN": 480, "FF": 65, "brF": 70}),
    ("Nordschleife", "Assetto Corsa Competizione", {"SEN": 540, "FF": 70}),
    ("Spa GT3", "Assetto Corsa Competizione", {"SEN": 480, "FF": 75}),
    ("BeamNG Drift", "BeamNG.drive", {"SEN": 540, "FF": 55, "DRI": 2}),
    ("BeamNG Crawling", "BeamNG.drive", {"SEN": 900, "FF": 45}),
    ("BeamNG Rally", "BeamNG.drive", {"SEN": 720, "FF": 65}),
    ("Rally Stage", "DiRT Rally 2.0", {"SEN": 540, "FF": 80, "DRI": 1}),
]
NOTES = {       # name: the note on it
    "GT3 Endurance": "Long races: less force, easier on the arms",
    "Spa GT3": "Porsche 992, dry track. Brake at 65 % if the wheels lock",
}
VERSIONS = ("Spa GT3", [    # earlier versions of it: when replaced, changes to BASE
    (1796500000, {"SEN": 540, "FF": 68, "FEI": 50}),
    (1796400000, {"SEN": 540, "FF": 60}),
])
CATALOG = [     # made-up entries: name, game, wheelbase, drive, changes to BASE
    ("Example GT3", "Assetto Corsa Competizione", "CSL DD", "direct_drive",
     {"SEN": 480, "FF": 70}),
    ("Example Drift", "BeamNG.drive", "CSL DD", "direct_drive",
     {"SEN": 540, "FF": 55, "DRI": 2}),
    ("Example Rally", "DiRT Rally 2.0", "ClubSport Wheel Base V2.5", "belt",
     {"SEN": 540, "FF": 80}),
]
SHOTS = 11      # pictures a complete run saves


def steam_covers(target):
    """Copy the covers of GAMES from the user's Steam cache into Understeer's
    cover cache in the fake home; games without one show "No cover"."""
    sys.path.insert(0, str(ROOT))
    from understeer import games
    target.mkdir(parents=True, exist_ok=True)
    for appid, _name, _preset in GAMES:
        cover = games.find_cover(appid)
        if cover:
            shutil.copyfile(cover, target / f"steam_{appid}.jpg")
        else:
            print(f"No cover of {appid} in your Steam cache")


def outer(work):
    home = work / "home"
    home.mkdir(parents=True, exist_ok=True)
    steam_covers(home / ".cache" / "Understeer" / "covers")
    read, write = os.pipe()
    xvfb = subprocess.Popen(
        ["Xvfb", "-displayfd", str(write), "-screen", "0", "2000x1200x24",
         "-nolisten", "tcp"], pass_fds=(write,),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.close(write)
    with os.fdopen(read) as f:
        display = f.readline().strip()
    runtime = work / "run"
    runtime.mkdir(mode=0o700, exist_ok=True)
    # Only what is needed: nothing of your session changes the pictures
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "DISPLAY": f":{display}", "GDK_BACKEND": "x11",
        "GSK_RENDERER": "cairo", "NO_AT_BRIDGE": "1", "LANG": "C.UTF-8",
        "ADW_DISABLE_PORTAL": "1", "GDK_DEBUG": "no-portals",
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_RUNTIME_DIR": str(runtime),
        "PYTHONPATH": str(ROOT),
    }
    command = [sys.executable, __file__, "--inner", str(work)]
    if shutil.which("dbus-run-session"):
        command = ["dbus-run-session", "--", *command]
    try:
        result = subprocess.run(command, env=env, cwd=ROOT, timeout=150,
                                stdin=subprocess.DEVNULL)
    finally:
        xvfb.terminate()
        xvfb.wait(timeout=10)
    print(f"Work folder (left for a look): {work}")
    return result.returncode


# -- inside the fake home, on the invisible screen ---------------------------
def guard():
    """Refuse real hardware paths and network connections. Returns the list
    that records each attempt."""
    attempts = []

    def hook(event, args):
        what = None
        if event in ("open", "os.listdir", "os.scandir") and args:
            if isinstance(args[0], (str, bytes, os.PathLike)):
                path = os.fsdecode(args[0])
                if path == "/sys" or path.startswith(("/sys/", "/dev/input",
                                                      "/dev/hidraw")):
                    what = f"{event} {path}"
        elif event == "socket.connect" and isinstance(args[1], tuple):
            what = f"connect {args[1]}"
        elif event == "socket.getaddrinfo":
            what = f"look up {args[0]}"
        if what:
            attempts.append(what)
            raise PermissionError(f"blocked for screenshots: {what}")

    sys.addaudithook(hook)
    return attempts


def fake_sysfs(sysfs):
    """A CSL DD with the tuning interface of hid-fanatecff 0.3.x (CENTER and
    rim_id), and the driver module. All values are examples."""
    name = "0003:0EB7:0020.0005"
    hid = sysfs / "hid" / name
    dev = sysfs / "ftec_tuning" / name
    module = sysfs / "module" / "hid_fanatec"
    for folder in (hid, dev, module):
        folder.mkdir(parents=True, exist_ok=True)
    files = {dev: dict(BASE, SLOT=1, RESET=0, CENTER=0, advanced_mode=1),
             hid: {"fw_version": 1537, "rim_id": 0x0A, "fw_version_rim": 8,
                   "range": 540, "display": "",
                   "uevent": "HID_ID=0003:00000EB7:00000020\n"
                             "HID_NAME=FANATEC CSL DD Wheel Base"},
             module: {"version": "0.3.2",
                      "srcversion": "7A3F19C4E2B85D06A91F4C2"}}
    for folder, values in files.items():
        for k, v in values.items():
            (folder / k).write_text(f"{v}\n")
    if not (dev / "device").exists():
        (dev / "device").symlink_to(hid)


def catalog():
    """The bytes of a community catalog with the CATALOG entries."""
    presets = [{
        "id": name.lower().replace(" ", "-"),
        "meta": {"author": "Understeer Examples", "game": game,
                 "wheelbase": wheelbase, "drive": drive,
                 "description": "Example entry with made-up values.",
                 "tags": ["example"]},
        "preset": {"understeer_preset": 1, "name": name,
                   "values": dict(BASE, **changes)},
    } for name, game, wheelbase, drive, changes in CATALOG]
    return json.dumps({"understeer_library": 1, "presets": presets}).encode()


def inner(work):
    sysfs = work / "sysfs"
    fake_sysfs(sysfs)
    attempts = guard()

    from understeer import (capabilities, community, config, device,
                            device_info, games, inputs, log)
    device.SYSFS_GLOB = str(sysfs / "ftec_tuning" / "*")
    device.RUMBLE_GLOB = str(sysfs / "none" / "*" / "rumble")
    device.OLD_UDEV_RULE_PATH = str(sysfs / "none" / "rule")
    capabilities.HID_GLOB = str(sysfs / "hid" / "*")
    for name in ("LEDS_GLOB", "WHEEL_GLOB"):
        setattr(capabilities, name, str(sysfs / "none" / "*"))
    module = str(sysfs / "module" / "hid_fanatec")
    device_info.MODULE_DIR = module
    device_info.collect.__defaults__ = (module,)    # bound at definition
    log._driver.__defaults__ = (module,)
    inputs.find_input_devices = lambda: []

    def offline():
        raise community.Error("offline", "screenshots run offline")
    community.download = offline
    # A fresh cache, so the library shows it and loads nothing
    community.CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    community.CACHE_FILE.write_bytes(catalog())
    games.running_games = lambda proc=None: {f"steam:{RUNNING}"}

    for key, value in {"language": "en", "theme": "carbon", "layout": "full",
                       "update_check": False, "download_covers": False,
                       "background_hint_shown": True,
                       "last_version": "99.0.0"}.items():
        config.set_setting(key, value)
    for name, folder, changes in PRESETS:
        config.write_preset(config.preset_path(name), name,
                            dict(BASE, **changes), folder=folder)
    for name, note in NOTES.items():
        config.set_preset_note(config.preset_path(name), note)
    name, versions = VERSIONS
    path = config.preset_path(name)
    path.write_text(json.dumps(dict(json.loads(path.read_text()), history=[
        {"replaced": when, "values": dict(BASE, **changes)}
        for when, changes in versions])))
    config.save_games([{"game": f"steam:{appid}", "name": name,
                        "preset": f"{preset}.json", "auto": True}
                       for appid, name, preset in GAMES])
    pedals = "FANATEC Pedals"
    config.save_axis_roles({f"{pedals}:1": "throttle", f"{pedals}:2": "brake",
                            f"{pedals}:3": "clutch"})

    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    gi.require_version("Graphene", "1.0")
    from gi.repository import Adw, GLib, Graphene, Gtk
    from understeer import app

    saved = []

    def widgets(root):
        todo = [root]
        while todo:
            widget = todo.pop()
            yield widget
            child = widget.get_first_child()
            while child is not None:
                todo.append(child)
                child = child.get_next_sibling()

    def shoot(win, name):
        width, height = win.get_width(), win.get_height()
        snapshot = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(win).snapshot(snapshot, width, height)
        node = snapshot.to_node()
        texture = win.get_renderer().render_texture(
            node, Graphene.Rect().init(0, 0, width, height))
        texture.save_to_png(str(DOCS / f"{name}.png"))
        saved.append(name)
        print(f"docs/{name}.png: {width}×{height}")

    def capture(win, name):
        def unhover():      # the pointer of the invisible screen is over it
            for widget in widgets(win):
                widget.unset_state_flags(Gtk.StateFlags.PRELIGHT)
        yield unhover
        yield lambda: shoot(win, name)

    def settle(n=3):
        """Wait for n steps, e.g. until a dialog is shown."""
        for _ in range(n):
            yield lambda: None

    def row(win, title):
        for widget in widgets(win.get_visible_dialog()):
            if isinstance(widget, Adw.PreferencesRow) and \
                    widget.get_title() == title:
                return widget
        raise RuntimeError(f"{title} not found")

    def check_whole(win, last):
        """The preferences show everything down to the row last."""
        widget = row(win, last)
        scroll = widget.get_ancestor(Gtk.ScrolledWindow)
        below = widget.compute_bounds(scroll)[1]
        if below.get_y() + below.get_height() > scroll.get_height():
            raise RuntimeError(f"{last} is cut off")

    def axis(device_name, code, lo, hi, value):
        return inputs.Axis(device_name, code, lo, hi, value)

    def steps(win):
        wheel = axis("FANATEC Wheel", 0, 0, 65535, 32767)
        gas = axis(pedals, 1, 0, 65535, 0)
        brake = axis(pedals, 2, 0, 65535, 0)
        clutch = axis(pedals, 3, 0, 65535, 0)

        def live_inputs():
            win.set_default_size(*SIZE)
            monitor = win.inputs
            monitor.axes = {a.key: a for a in (wheel, gas, brake, clutch)}
            monitor.all_axes = dict(monitor.axes)
            monitor.devices = ["FANATEC Wheel", pedals]
            # +60° at 540°, throttle at 72 %
            wheel.update(round(32767 + 60 / 270 * 32767))
            gas.update(round(0.72 * 65535))
            win._rebuild_axes_list()
            win.axis_diagnostics.rebuild()
            win._update_inputs()
            win._select_page("tuning")
        def live_inputs_still():
            Gtk.Settings.get_default().set_property("gtk-enable-animations",
                                                    False)
            live_inputs()
        yield live_inputs_still
        yield from settle()         # BeamNG.drive found running, preset applied

        def no_toast():
            if win._toast is not None:
                win._toast.dismiss()
        yield no_toast
        yield from settle()
        yield from capture(win, "screenshot")
        yield lambda: win._select_page("presets")
        yield from settle()
        yield from capture(win, "presets")

        def select():
            win.preset_selection.start()
            for name in ("GT3 Endurance", "Spa GT3"):
                win.preset_selection.toggle(str(config.preset_path(name)))
        yield select
        yield from settle()
        yield from capture(win, "select")
        yield lambda: win.preset_selection.stop()
        yield from settle()

        def dialog(show, name, prepare=()):
            yield show
            yield from settle(5)
            for step in prepare:
                yield step
                yield from settle(5)
            yield from capture(win, name)
            yield lambda: win.get_visible_dialog().force_close()
            yield from settle()

        yield from dialog(
            lambda: win._show_preset(config.preset_path("Spa GT3")),
            "preset-values")

        def compare():
            chosen = win._compare_preset(config.preset_path("Spa GT3")).compare_row
            names = [chosen.get_model().get_string(i)
                     for i in range(chosen.get_model().get_n_items())]
            chosen.set_selected(names.index("GT3 Endurance"))
        yield from dialog(compare, "preset-compare")
        yield from dialog(
            lambda: win._show_versions(config.preset_path("Spa GT3")),
            "preset-versions")
        yield from dialog(lambda: win._show_library(), "library")
        yield lambda: win.set_default_size(*TALL)
        yield from settle()
        yield from dialog(
            lambda: win._show_preferences("wheelbase"), "hardware",
            (lambda: row(win, "Device Details").set_expanded(True),
             lambda: check_whole(win, "Advanced Tuning Menu")))
        yield lambda: win.set_default_size(*SIZE)
        yield from settle()

        yield lambda: win._select_page("games")
        yield from settle()
        yield from capture(win, "games")

        def diagnostics():
            win._select_page("diagnostics")
            gas.value = brake.value = clutch.value = 0     # let go
            for a in (wheel, gas, brake, clutch):
                a.reset_observed()
            health = win.axis_diagnostics.health
            health.start_measuring()
            health.finish_measuring()
            for v in (0, 65535, 33000):
                wheel.update(v)
            for v in (65535, 0):
                gas.update(v)
            for v in (round(0.93 * 65535), 0):
                brake.update(v)
            win._update_inputs()
        yield diagnostics
        yield from settle()
        yield from capture(win, "diagnostics")

        def wide():
            win.set_default_size(*WIDE)
            wheel.update(round(32767 + 60 / 270 * 32767))
            gas.update(round(0.72 * 65535))
            win._select_page("tuning")
            win._update_inputs()
        yield wide
        yield from settle()
        yield from capture(win, "wide")

    application = app.TunerApplication()

    def run_steps():
        win = application.get_active_window()
        it = steps(win)

        def next_step():
            try:
                next(it)()
            except StopIteration:
                application.quit()
                return False
            except Exception:
                traceback.print_exc()
                application.quit()
                return False
            return True
        GLib.timeout_add(400, next_step)
        return False

    application.connect("activate",
                        lambda a: GLib.timeout_add(1500, run_steps))
    GLib.timeout_add_seconds(90, application.quit)
    application.run([])
    for what in attempts:
        print(f"Blocked: {what}", file=sys.stderr)
    if len(saved) != SHOTS or attempts:
        print(f"Failed: {len(saved)} of {SHOTS} pictures saved", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--inner":
        sys.exit(inner(pathlib.Path(sys.argv[2])))
    else:
        work = pathlib.Path(sys.argv[1] if len(sys.argv) > 1
                            else tempfile.mkdtemp(prefix="understeer-shots-"))
        work = work.resolve()
        sys.exit(outer(work))
