"""Drive the whole app against a fake wheelbase; run by test_ui.py.

Usage: ui_smoke.py <scratch dir>
Expects the isolated environment test_ui.py sets up (HOME, runtime folder
and session bus below the scratch dir, Xvfb) and refuses to run without
it. No real hardware is read, nothing goes to the network, no program is
started: sysfs, input devices, processes and the driver are fakes,
SteamGridDB, the community catalog, updates and launchers are replaced,
and the guard of isolation.py refuses and counts anything else. Every
uncaught exception, every ERROR log line, every failed check and every
guard violation counts as a failure; the exit code is their number.
"""
import json
import logging
import os
import pathlib
import struct
import xml.etree.ElementTree as ET
import sys
import threading
import time
import traceback
import zlib

scratch = pathlib.Path(sys.argv[1])
sys.argv = sys.argv[:1]

# The guard comes first, before anything of Understeer is imported: it
# refuses and counts what the test must never touch (real hardware, the
# real home, the network, privileged programs), see isolation.py. Without
# the isolated environment test_ui.py sets up, nothing runs at all.
import isolation  # noqa: E402  (tests/ is the folder of this script)

ROOT = pathlib.Path(__file__).resolve().parent.parent
_not_isolated = isolation.check_environment(scratch)
if _not_isolated:
    print("not isolated, nothing run:")
    for _problem in _not_isolated:
        print("  -", _problem)
    sys.exit(100)
# The home of whoever started the test and the user's own, also if HOME
# was changed before (check_environment refused already if either is unknown)
_homes = isolation.protected_homes()
guard = isolation.Guard(writable=[scratch], readable=[ROOT],
                        denied=_homes).install()

# A fake wheelbase: one sysfs folder with every setting as a plain file.
dev = scratch / "sysfs" / "ftec_tuning" / "0003:0EB7:0020.0005"
dev.mkdir(parents=True, exist_ok=True)
VALUES = {"SEN": 900, "FF": 70, "FOR": 100, "SPR": 0, "DPR": 0, "FFS": 1,
          "FEI": 30, "INT": 0, "NDP": 0, "NFR": 0, "NIN": 0, "SHO": 80,
          "DRI": 0, "brF": 50, "BLI": 0, "FUL": 0, "ACP": 1, "SLOT": 1, "RESET": 0}
for k, v in VALUES.items():
    (dev / k).write_text(f"{v}\n")
# Its HID device, with what newer drivers tell about it.
hid = scratch / "sysfs" / "hid-device"
hid.mkdir(exist_ok=True)
for k, v in {"fw_version": 1234, "rim_id": 0x0A, "fw_version_rim": 52}.items():
    (hid / k).write_text(f"{v}\n")
if not (dev / "device").exists():
    (dev / "device").symlink_to(hid)

(hid / "display").write_text("")
(hid / "display").chmod(0o220)          # write only, as the driver makes it

from understeer import capabilities, device, steamgriddb  # noqa: E402

device.SYSFS_GLOB = str(scratch / "sysfs" / "ftec_tuning" / "*")
device.RUMBLE_GLOB = str(scratch / "sysfs" / "none" / "*" / "rumble")
capabilities.HID_GLOB = str(scratch / "sysfs" / "none" / "*")
capabilities.LEDS_GLOB = str(scratch / "sysfs" / "none" / "*")
capabilities.WHEEL_GLOB = str(scratch / "sysfs" / "none" / "*")


def fake_search(term, key):
    """SteamGridDB stand-in: keys starting with "good" are accepted."""
    if not key or not key.startswith("good"):
        raise steamgriddb.Error("key", "refused (test)")
    return []


def offline(*_args, **_kwargs):
    raise steamgriddb.Error("network", "offline (test)")


steamgriddb.search = fake_search
steamgriddb.covers = steamgriddb.fetch = steamgriddb.download = offline

from understeer import community  # noqa: E402


def library_offline(*_args, **_kwargs):
    raise community.Error("offline", "offline (test)")


community.download = library_offline         # the community catalog neither

# No real hardware, processes or driver, also not just read: the live input
# finds no devices (steps set their axes themselves), games are looked for
# in an empty process folder, and the driver is a fake module folder.
from understeer import device_info, games  # noqa: E402
from understeer import inputs as _inputs  # noqa: E402
from understeer import log as _session_log  # noqa: E402
from understeer import updates as _updates  # noqa: E402

_inputs.find_input_devices = lambda: []
games.PROC = scratch / "proc"
games.PROC.mkdir(exist_ok=True)
FAKE_MODULE = scratch / "sysfs" / "module" / "hid_fanatec"
FAKE_MODULE.mkdir(parents=True, exist_ok=True)
(FAKE_MODULE / "version").write_text("0.2.3\n")
(FAKE_MODULE / "srcversion").write_text("0123456789ABCDEF0123456\n")
_real_collect, _real_driver = device_info.collect, _session_log._driver
# Both take the module folder as a default argument: wrapped, not patched
device_info.collect = lambda device_path, module_dir=str(FAKE_MODULE): \
    _real_collect(device_path, module_dir)
_session_log._driver = lambda module=str(FAKE_MODULE): _real_driver(module)
# The version as git tells it in CI (a shallow clone, no tags), without
# running git: it would refresh the index of the real repository.
_session_log.version = lambda: "0000000"


# What the steps replace with stand-ins of their own where they need it;
# reached otherwise, it counts as a violation and does nothing.
def _privileged(script):
    guard.violations.append(f"privileged call: {script}")
    return False                    # as if the password was refused


def _privileged_batch(script):
    guard.violations.append(f"privileged write batch: {script}")
    raise OSError("refused by the isolation guard (test)")  # unknown whether written


def _refused(what, error):
    def stub(*_args, **_kwargs):
        guard.violations.append(f"not replaced by the step: {what}")
        raise error("refused by the isolation guard (test)")
    return stub


device.run_privileged = _privileged
device._run_write_batch = _privileged_batch
_updates.fetch_latest = _refused("updates.fetch_latest", _updates.Error)
_updates.fetch_beta = _refused("updates.fetch_beta", _updates.Error)
_updates.download = _refused("updates.download", _updates.Error)
_updates.restart = _refused("updates.restart", RuntimeError)
games.download_cover = _refused("games.download_cover", OSError)

from understeer import app, background, backup, config, inputs, releases, sharing, trash, updates, log as session_log  # noqa: E402
from understeer import i18n  # noqa: E402
from understeer.ui import cover_search, files, theme  # noqa: E402
from understeer.ui.setting_tile import SettingTile  # noqa: E402
from understeer.ui import window as window_module  # noqa: E402
from understeer.ui.report_dialog import ReportDialog  # noqa: E402
from understeer import report as report_module  # noqa: E402
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402


# Without portals GIO would start a real browser or file manager, out of
# the guard's sight (it happens in C). Steps that open something put their
# own recorder in place, as before; these stand for any other call.
def _launch_refused(what):
    def launch(*_args, **_kwargs):
        guard.violations.append(f"not replaced by the step: {what}")
    return launch


Gtk.UriLauncher.launch = _launch_refused("Gtk.UriLauncher.launch")
Gtk.FileLauncher.launch = _launch_refused("Gtk.FileLauncher.launch")
Gtk.FileLauncher.open_containing_folder = _launch_refused(
    "Gtk.FileLauncher.open_containing_folder")

failures, steps_done = [], []
started = []            # set once the steps began
finished = []           # set once every step ran
STEP_MS = 300


EXPECTED_ERRORS = {"Could not save: Disk full",    # shown on purpose below
                   "Could not save preset: Disk full",
                   "Could not load preset: Broken.json holds no preset",
                   "Could not delete preset: Disk full"}


class Collect(logging.Handler):
    def emit(self, record):
        if record.levelno >= logging.ERROR and \
                record.getMessage() not in EXPECTED_ERRORS:
            failures.append(f"log: {record.getMessage()}")


sys.excepthook = lambda kind, value, tb: failures.append(
    "exception: " + "".join(traceback.format_exception(kind, value, tb)))


def check(cond, what):
    if not cond:
        failures.append(f"check failed: {what}")


SETTLE_S = 10       # longest wait for the result of a thread, e.g. a download


def settle(ready, timeout=SETTLE_S):
    """Run the main loop until ready() is true, at most timeout seconds,
    and return ready(). Work in a thread hands its result to the main loop
    when it is done, which on a busy machine can be later than the next
    step: a check of that result waits for it here instead of relying on
    STEP_MS. The step running this isn't run again meanwhile."""
    context = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while not ready():
        if time.monotonic() >= deadline:
            return False
        if not context.iteration(False):
            time.sleep(0.005)               # nothing to do yet
    return True


class ChosenFile:
    """Stands in for a file dialog: its user picks path at once."""

    def __init__(self, path):
        self.path = path

    def open(self, _parent, _cancellable, callback):
        callback(self, None)

    def open_finish(self, _result):
        return Gio.File.new_for_path(str(self.path))

    save, save_finish = open, open_finish


def tiny_png():
    """A picture of one pixel that GTK can show."""
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00")) + chunk(b"IEND", b""))


def find_row(widget, title):
    """Depth-first search for a preferences row with this title."""
    if isinstance(widget, Adw.PreferencesRow) and widget.get_title() == title:
        return widget
    child = widget.get_first_child()
    while child is not None:
        found = find_row(child, title)
        if found is not None:
            return found
        child = child.get_next_sibling()
    return None


def close_dialogs(win):
    for w in Gtk.Window.list_toplevels():
        if w is not win and w.get_visible():
            w.close()
    for _i in range(10):
        d = win.get_visible_dialog()
        if d is None:
            break
        d.force_close()


def walk(widget):
    """The widget and everything inside it."""
    if widget is None:
        return
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def r_suffix(row):
    """Text of the labels in an Adw.ActionRow besides its title."""
    return " ".join(w.get_label() for w in walk(row)
                    if isinstance(w, Gtk.Label) and w.get_label() not in
                    (row.get_title(), row.get_subtitle(), ""))


def steps(win):
    """Each step runs on its own main loop turn, so the UI can settle."""
    yield "start", lambda: check(win.device_path is not None, "fake wheelbase found")
    yield "hardware functions", lambda: check(
        win.capabilities.can_write(capabilities.DISPLAY)
        and not win.capabilities.has(capabilities.ADVANCED_MODE),
        "display found, no advanced_mode in the fake wheelbase")

    def device_information():
        rows = win.device_info_rows
        check(win.base_row.get_subtitle().startswith("CSL DD · ")
              and win.base_row.get_subtitle().endswith("1234"),
              f"wheelbase shown: {win.base_row.get_subtitle()!r}")
        check(win.rim_row.get_visible()
              and win.rim_row.get_subtitle().startswith(
                  "ClubSport Steering Wheel Formula V2 · "),
              f"wheel shown: {win.rim_row.get_subtitle()!r}")
        check(rows["vendor_id"].get_subtitle() == "0x0EB7"
              and rows["product_id"].get_subtitle() == "0x0020",
              "USB ids from the folder name")
        check(rows["device_name"].get_subtitle() != "", "no uevent: still a text")
        # Unplugged: the rows say so; plugged in again: shown again
        path = win.device_path
        win.device_path = None
        win._show_wheel_info()
        check(win.base_row.get_subtitle() != "" and not win.rim_row.get_visible()
              and rows["vendor_id"].get_subtitle() != "0x0EB7",
              f"disconnected: {rows['vendor_id'].get_subtitle()!r}")
        win.device_path = path
        win._show_wheel_info()
        check(rows["vendor_id"].get_subtitle() == "0x0EB7", "reconnected")
        win._copy_device_info()            # must not raise
    yield "device information", device_information

    # Testing the display of the steering wheel
    display_file = hid / "display"

    def display_text():
        display_file.chmod(0o640)
        text = display_file.read_text()
        display_file.chmod(0o220)
        return text

    def display_usable():
        check(display_text() == "", "nothing written to the display at start")
        check(win.display_entry.get_sensitive()
              and win.display_clear_row.get_sensitive(), "display usable")
        check(win.display_entry.get_text() == "888"
              and win.display_show_btn.get_sensitive(), "888 ready to show")
        win.display_entry.set_text("")
        check(not win.display_show_btn.get_sensitive(), "no Show without text")
        win.display_entry.set_text("k")
        check(not win.display_show_btn.get_sensitive()
              and win.display_status_row.has_css_class("error")
              and "“k”" in win.display_status_row.get_subtitle(),
              f"k can't be shown: {win.display_status_row.get_subtitle()!r}")
        win.display_entry.set_text("1234")
        check(not win.display_show_btn.get_sensitive(), "four don't fit")
        win._show_display_text()            # as Enter in the entry
        check(display_text() == "", "invalid text not written")
        win.display_entry.set_text("P1.")
        check(win.display_show_btn.get_sensitive()
              and not win.display_status_row.has_css_class("error"),
              "valid text can be shown")
        check(display_text() == "", "typing writes nothing")
    yield "display usable", display_usable

    def display_show():
        win.display_show_btn.emit("clicked")
        check(display_text() == "P1.", f"text written: {display_text()!r}")
        check(win._toast_text.get_label() == "Sent to the display: P1.",
              f"told: {win._toast_text.get_label()!r}")
        win._check_capabilities()           # the periodic check
        check(display_text() == "P1.", "not written again by itself")
    yield "show text", display_show

    def display_clear():
        win._clear_display()
        check(display_text() == "   ", f"cleared: {display_text()!r}")
        check(win._toast_text.get_label() == "Display cleared",
              f"told: {win._toast_text.get_label()!r}")
    yield "clear display", display_clear

    def display_not_writable():
        if os.geteuid() == 0:
            return                          # root may write anyway
        display_file.chmod(0o444)
        win._check_capabilities()
        check(not win.display_entry.get_sensitive()
              and not win.display_show_btn.get_sensitive()
              and not win.display_clear_row.get_sensitive(),
              "not usable without permission")
        check("No permission" in win.display_status_row.get_subtitle(),
              f"told why: {win.display_status_row.get_subtitle()!r}")
        display_file.chmod(0o220)
        win._check_capabilities()
        check(win.display_entry.get_sensitive(), "usable again")
    yield "display not writable", display_not_writable

    def display_unplugged():
        display_file.unlink()               # gone before the next check
        win._show_display_text()
        check(not display_file.exists(), "no display file made")
        check(win._toast_text.get_label().startswith(
            "The display is not available any more"),
            f"told: {win._toast_text.get_label()!r}")
        check(not win.capabilities.has(capabilities.DISPLAY)
              and not win.display_entry.get_sensitive()
              and not win.display_clear_row.get_sensitive(),
              "not usable after the display went")
        check(win.display_status_row.get_subtitle().startswith("No display output"),
              f"told why: {win.display_status_row.get_subtitle()!r}")
        display_file.write_text("")
        display_file.chmod(0o220)
        win._check_capabilities()
        check(win.display_entry.get_sensitive(), "usable once it is back")
    yield "display unplugged", display_unplugged

    # Standard / Advanced tuning menu: a driver that offers advanced_mode
    mode_file = dev / "advanced_mode"
    others = {}

    def other_settings():
        return {p.name: p.read_text().strip() for p in dev.iterdir()
                if p.is_file() and p.name != "advanced_mode"}

    def shown():
        """(what the mode switch shows as asked for, as reached)"""
        return win.mode_switch.get_active(), win.mode_switch.get_state()

    yield "no mode switch", lambda: check(
        not win.mode_row.get_visible(), "mode switch hidden without advanced_mode")

    def driver_with_mode():
        # The steps below play the wheelbase and call _check_tuning_mode()
        # themselves. The window's own watch would also poll between two
        # steps and could take a mode event (and the reload after it) away
        # from the step that checks it; on a slow runner it does.
        GLib.source_remove(win._watch)
        win._watch = 0
        mode_file.write_text("1\n")
        win._check_capabilities()
        check(win.mode_row.get_visible() and win.mode_row.get_sensitive(),
              "mode switch shown and usable")
        check(shown() == (True, True), f"Advanced shown: {shown()}")
    yield "driver with tuning mode", driver_with_mode

    def to_standard():
        others.update(other_settings())
        win.mode_switch.set_active(False)       # as clicked
        check(mode_file.read_text() == "0", f"0 written: {mode_file.read_text()!r}")
        check(win.tuning_mode.switching and win.tuning_mode.advanced is True,
              "waiting for the wheelbase")
        check(shown() == (False, True), f"asked for, not reached yet: {shown()}")
        check(not win.mode_row.get_sensitive(), "no second switch meanwhile")
        # A CSL DD leaves its slot for the Auto setup when it switches
        (dev / "SLOT").write_text("auto\n")
    yield "switch to Standard", to_standard

    # The wheelbase confirms the switch; the app goes back to the slot and
    # reads the values again a moment later, so the checks follow a step on.
    yield "Standard reached", lambda: win._check_tuning_mode()

    def standard_confirmed():
        check(win.tuning_mode.advanced is False and not win.tuning_mode.switching,
              "switch confirmed")
        check(shown() == (False, False), f"Standard shown: {shown()}")
        check((dev / "SLOT").read_text() == "1" and win.device_values["SLOT"] == 1,
              f"back on the slot it was on: {(dev / 'SLOT').read_text()!r}")
        check("Slot changed" not in win._toast_text.get_label()
              if win._toast is not None else True,
              "going back to the slot is no change made on the wheelbase")
        check(other_settings() == others, "other settings left alone")
        check(win.status_label.get_label() == "In sync with device",
              f"status: {win.status_label.get_label()!r}")
        # The wheelbase ignores a request right after switching
        check(win.tuning_mode.busy and not win.mode_row.get_sensitive(),
              "not usable right after switching")
        win.tuning_mode._settled_at = 0
        win._check_tuning_mode()
        check(win.mode_row.get_sensitive(), "usable again later")
        mode_file.write_text("1\n")         # switched on the wheelbase
        (dev / "SLOT").write_text("auto\n")  # ... and left for Auto there
    yield "Standard confirmed", standard_confirmed

    def changed_on_the_wheelbase():
        win._check_tuning_mode()
        check(shown() == (True, True), f"switch follows the wheelbase: {shown()}")
        check((dev / "SLOT").read_text() == "1" and win.device_values["SLOT"] == 1,
              f"back on the slot after a switch on the wheelbase: "
              f"{(dev / 'SLOT').read_text()!r}")
        check(win._toast_text.get_label()
              == "Tuning menu changed on the wheelbase: Advanced",
              f"told: {win._toast_text.get_label()!r}")
        check(other_settings() == others, "other settings still left alone")
        check(not win.mode_row.get_sensitive(), "not usable right after that either")
        # A wheelbase that keeps its mode: the driver accepts the write
        others["real"] = device.write_values, device.MODE_SWITCH_SECONDS
        device.write_values, device.MODE_SWITCH_SECONDS = (lambda writes: []), 0.1
        win.tuning_mode._settled_at = 0
        win.mode_switch.set_active(False)
        check(win.tuning_mode.switching, "waiting for the wheelbase again")
    yield "mode changed on the wheelbase", changed_on_the_wheelbase

    def not_switched():
        device.write_values, device.MODE_SWITCH_SECONDS = others.pop("real")
        win._check_tuning_mode()
        check(not win.tuning_mode.switching and shown() == (True, True),
              f"switch back at the mode of the wheelbase: {shown()}")
        check(win._toast_text.get_label() == "Could not switch the tuning menu",
              f"told: {win._toast_text.get_label()!r}")
        check(win.mode_row.get_sensitive(), "usable after a failed switch")
        mode_file.chmod(0o444)
        win._check_capabilities()
        check(win.mode_row.get_visible() and not win.mode_row.get_sensitive(),
              "read only: shown, not usable")
    yield "wheelbase keeps its mode", not_switched

    def menu():
        model = win.slot_dropdown.get_model()
        return ([model.get_string(i) for i in range(model.get_n_items())],
                win.slot_dropdown.get_selected())

    def slots_per_mode():
        """Standard offers Auto and Custom only; each mode keeps the slot
        last used in it, a switch made on the wheelbase too."""
        mode_file.chmod(0o644)
        win._check_capabilities()
        win.slot_dropdown.set_selected(4)               # slot 5, Advanced
        check((dev / "SLOT").read_text() == "5", "slot 5 chosen")
        win._load_from_device()
        win._mode_slots.pop(False, None)    # never in Standard so far
        mode_file.write_text("0\n")         # Standard on the wheelbase
        (dev / "SLOT").write_text("auto\n")
        win.tuning_mode._settled_at = 0
        win._check_tuning_mode()
        check((dev / "SLOT").read_text().strip() == "auto",
              f"slot 5 isn't in the Standard menu: stays on Auto: "
              f"{(dev / 'SLOT').read_text()!r}")
        check(menu() == (["Auto", "Custom"], 0), f"Standard menu: {menu()}")
        # A window opened while the wheelbase is in Standard mode
        other = window_module.TunerWindow(application=win.get_application())
        try:
            model = other.slot_dropdown.get_model()
            names = [model.get_string(i) for i in range(model.get_n_items())]
            check(names == ["Auto", "Custom"], f"new window, Standard menu: {names}")
        finally:
            other.shut_down()
            other.destroy()
        win.standard_name_rows[1].set_text("C SET")
        check(menu()[0] == ["Auto", "C SET"], f"named: {menu()}")
        win.slot_dropdown.set_selected(1)               # C SET
        check((dev / "SLOT").read_text() == "1", "Custom is slot 1")
        win._load_from_device()
        mode_file.write_text("1\n")         # Advanced on the wheelbase
        (dev / "SLOT").write_text("auto\n")
        win.tuning_mode._settled_at = 0
        win._check_tuning_mode()
        check((dev / "SLOT").read_text() == "5", "back on slot 5 in Advanced")
        check(menu()[0][:2] == ["Slot 1", "Slot 2"], f"Advanced menu: {menu()}")
        check(sorted(win.slot_name_rows) == [0, 1, 2, 3, 4, 5],
              f"names for Auto and slots 1-5: {sorted(win.slot_name_rows)}")
        win._load_from_device()
        mode_file.write_text("0\n")         # Standard again
        (dev / "SLOT").write_text("auto\n")
        win.tuning_mode._settled_at = 0
        win._check_tuning_mode()
        check((dev / "SLOT").read_text() == "1", "back on C SET in Standard")
        win.standard_name_rows[1].set_text("")
        # back to Advanced on slot 1 for the steps after
        mode_file.write_text("1\n")
        (dev / "SLOT").write_text("1\n")
        win.tuning_mode._settled_at = 0
        win._check_tuning_mode()            # goes to slot 5 again
        (dev / "SLOT").write_text("1\n")
        win._load_from_device()
    yield "slots per mode", slots_per_mode

    def watch_again():
        win._watch = GLib.timeout_add(window_module.WATCH_MS, win._check_device)
    yield "watch the wheelbase again", watch_again

    def one_message_in_prefs():
        win._show_preferences("wheelbase")
        win._notify("first")
        first, dismissed = win._prefs_toast, []
        first.connect("dismissed", lambda t: dismissed.append(t))
        win._notify("second")
        check(dismissed == [first] and win._prefs_toast is not first,
              "a message in the preferences replaces the one shown")
        win.prefs.close()
    yield "one message in the preferences", one_message_in_prefs

    # Only a switch itself turns a setting on or off, not a click on its row
    switch_rows = []

    def click_rows_with_switches():
        win._show_preferences("wheelbase")
        rows = [w for w in walk(win.prefs) if isinstance(w, Adw.ActionRow)]
        check(not any(isinstance(r, Adw.SwitchRow) for r in rows),
              "no Adw.SwitchRow, which toggles on a click on the row")
        for row in rows:
            switches = [w for w in walk(row) if isinstance(w, Gtk.Switch)]
            if switches:
                switch_rows.append((row, switches[0], switches[0].get_active()))
                row.activate()
        check(len(switch_rows) >= 6, f"switches found: {len(switch_rows)}")
    yield "click rows with switches", click_rows_with_switches

    def rows_did_not_switch():
        for row, switch, before in switch_rows:
            check(switch.get_active() == before,
                  f"a click on the row switched “{row.get_title()}”")
        win.prefs.close()
    yield "rows did not switch", rows_did_not_switch

    def driver_without_mode():
        mode_file.unlink()
        win._check_capabilities()
        check(not win.mode_row.get_visible()
              and not win.capabilities.has(capabilities.ADVANCED_MODE),
              "mode switch hidden again")
        check(win.tuning_mode.path is None and win.tuning_mode.poll() is None,
              "nothing followed any more")
    yield "driver without tuning mode", driver_without_mode

    def slot_names():
        model = win.slot_dropdown.get_model()
        return [model.get_string(i) for i in range(model.get_n_items())]

    def auto_setup():
        """The Auto setup of the wheelbase, chosen there: the slot menu
        shows it instead of the slot before."""
        check(win.slot_dropdown.get_selected() == 0 and "Auto" not in slot_names(),
              f"slot 1 shown, no Auto listed: {slot_names()}")
        (dev / "SLOT").write_text("auto\n")
        win._check_device()
        check(win.device_values["SLOT"] == 0 and slot_names()[-1] == "Auto"
              and win.slot_dropdown.get_selected() == len(slot_names()) - 1,
              f"Auto shown as the active slot: {slot_names()}")
        check(win._toast_text.get_label() == "Slot changed on the wheelbase: Auto",
              f"told: {win._toast_text.get_label()!r}")
        win.slot_name_rows[0].set_text("A")
        check(slot_names()[-1] == "A", f"Auto named in Advanced: {slot_names()}")
        win.slot_name_rows[0].set_text("")
        written = (dev / "SLOT").read_text()
        win._on_slot_selected()             # Auto is shown, not chosen
        check((dev / "SLOT").read_text() == written, "nothing written for Auto")
        win.slot_dropdown.set_selected(1)   # slot 2, as chosen in the menu
        check((dev / "SLOT").read_text() == "2", "a slot chosen from Auto is written")
    yield "Auto setup", auto_setup

    def back_on_a_slot():
        check(win.device_values["SLOT"] == 2 and "Auto" not in slot_names()
              and win.slot_dropdown.get_selected() == 1,
              f"slot 2 shown, Auto gone: {slot_names()}")
        (dev / "SLOT").write_text("1\n")
        win._load_from_device()
        check(win.slot_dropdown.get_selected() == 0, "slot 1 again")
    yield "back on a slot", back_on_a_slot

    def live_write():
        win.rows["FF"].set(55, silent=False)
        win.flush_live()
        check((dev / "FF").read_text().strip() == "55", "FF written live")
    yield "live write", live_write

    def changed_on_wheel_base():
        (dev / "SHO").write_text("60\n")
    yield "change on the wheelbase", changed_on_wheel_base
    yield "change followed", lambda: check(win.rows["SHO"].get() == 60,
                                           "control follows the wheelbase")

    def steering_auto():
        (dev / "SEN").write_text("2530\n")     # how a CSL DD reports Auto
        win._load_from_device()
        sen = win.rows["SEN"]
        check(sen.get() == 0 and sen.value_label.get_label() == "Auto",
              f"Auto shown: {sen.get()} {sen.value_label.get_label()!r}")
        check(win.angle_max == 2520 and sen.adj.get_upper() == 2520,
              f"slider up to 2520°: {sen.adj.get_upper()}")
        (dev / "SEN").write_text("2520\n")     # set on the wheelbase
    yield "steering angle Auto", steering_auto
    yield "angle above 1080", lambda: check(
        win.rows["SEN"].get() == 2520
        and win.rows["SEN"].value_label.get_label() == "2520°",
        f"2520° shown: {win.rows['SEN'].value_label.get_label()!r}")

    def ten_steps():
        """The wheelbase keeps the angle, vibration and more in steps of
        ten only: the controls take no other values."""
        sen, sho = win.rows["SEN"], win.rows["SHO"]
        scale = [w for w in walk(sen.row) if isinstance(w, Gtk.Scale)][0]
        scale.emit("change-value", Gtk.ScrollType.JUMP, 2356.0)
        check(sen.get() == 2360, f"slider moves in steps of ten: {sen.get()}")
        sho.set(35)                             # e.g. from an older preset
        check(sho.get() == 30, f"shown as the wheelbase keeps it: {sho.get()}")
        win._load_from_device()
    yield "steps of ten", ten_steps

    def auto_written():
        win._set_setting("SEN", 0)             # the Auto button
        win.flush_live()
        check((dev / "SEN").read_text().strip() == "0", "Auto written as 0")
        win._apply_values({"SEN": 1440})
        check((dev / "SEN").read_text().strip() == "1440", "1440° written")
        win._apply_values({"SEN": 0})          # a preset with Auto
        check((dev / "SEN").read_text().strip() == "0" and win.rows["SEN"].get() == 0,
              "Auto of a preset written as 0, not as 90°")
        (dev / "SEN").write_text("900\n")
        win._load_from_device()
    yield "Auto written", auto_written

    def save_preset():
        path = config.preset_path("Test GT3")
        check(win._write_preset(path, "Test GT3"), "preset saved")
        check(win.active_preset == path, "preset active")
        win._select_page("presets")
    yield "save preset", save_preset

    def modify_and_update():
        win.rows["SHO"].set(40, silent=False)
        win.flush_live()
        check(win.update_action.get_enabled(), "update action enabled after change")
        check(win.preset_label.get_label() == "Test GT3 •",
              f"modified marker: {win.preset_label.get_label()!r}")
        win.activate_action("win.update-preset", None)
    yield "save to the active preset", modify_and_update

    def update_confirmed():
        d = win.get_visible_dialog()
        check(isinstance(d, Adw.AlertDialog), "changes shown before saving")
        if not isinstance(d, Adw.AlertDialog):
            return
        lines = [f"{r.get_title()}: {r_suffix(r)}" for r in walk(d.get_extra_child())
                 if isinstance(r, Adw.ActionRow)]
        check(lines == ["Wheel Vibration: 60 % → 40 %"], f"changes listed: {lines}")
        _n, vals = config.read_preset(win.active_preset)
        check(vals.get("SHO") == 60, "nothing saved before confirming")
        d.emit("response", "overwrite")
        d.force_close()
        _n, vals = config.read_preset(win.active_preset)
        check(vals.get("SHO") == 40, "preset updated")
    yield "preset updated", update_confirmed

    application = win.get_application()
    quits = []

    def ask_on_quit():
        application._quit_now = lambda: quits.append(True)   # stay running
        win.rows["SHO"].set(20, silent=False)
        win.flush_live()
        application.activate_action("quit", None)
        d = win.get_visible_dialog()
        check(isinstance(d, Adw.AlertDialog) and not quits,
              "asked before quitting with unsaved preset changes")
        if not isinstance(d, Adw.AlertDialog):
            return
        lines = [f"{r.get_title()}: {r_suffix(r)}" for r in walk(d.get_extra_child())
                 if isinstance(r, Adw.ActionRow)]
        check(lines == ["Wheel Vibration: 40 % → 20 %"], f"quit changes: {lines}")
        application.activate_action("quit", None)
        check(win.get_visible_dialog() is d, "asked only once")
        d.emit("response", "cancel")
        d.force_close()
        check(not quits, "cancel keeps running")
    yield "quit with unsaved changes", ask_on_quit

    def quit_without_saving():
        win.close()                         # ✕ without background mode
        d = win.get_visible_dialog()
        check(isinstance(d, Adw.AlertDialog) and win.get_visible(),
              "closing the window asks too")
        if not isinstance(d, Adw.AlertDialog):
            return
        d.emit("response", "discard")
        d.force_close()
        _n, vals = config.read_preset(win.active_preset)
        check(quits and vals.get("SHO") == 40, "quit, preset left as it was")
        check((dev / "SHO").read_text().strip() == "20",
              "wheelbase keeps the changed value")
    yield "quit without saving", quit_without_saving

    def quit_and_save():
        quits.clear()
        application.activate_action("quit", None)
        d = win.get_visible_dialog()
        if isinstance(d, Adw.AlertDialog):
            d.emit("response", "save")
            d.force_close()
        _n, vals = config.read_preset(win.active_preset)
        check(quits and vals.get("SHO") == 20, "saved, then quit")
        quits.clear()
        application.activate_action("quit", None)
        check(quits and win.get_visible_dialog() is None,
              "no question without unsaved changes")
        win.rows["SHO"].set(40, silent=False)       # as the next steps expect
        win.flush_live()
        win._write_preset(win.active_preset, "Test GT3")
        del application._quit_now
    yield "quit and save", quit_and_save

    gt3, rally = config.preset_path("Test GT3"), config.preset_path("Test Rally")

    def answer(response):
        """Answer the save question; the changes it listed."""
        d = win.get_visible_dialog()
        check(isinstance(d, Adw.AlertDialog), f"asked to save ({response})")
        if not isinstance(d, Adw.AlertDialog):
            return []
        lines = [f"{r.get_title()}: {r_suffix(r)}" for r in walk(d.get_extra_child())
                 if isinstance(r, Adw.ActionRow)]
        d.emit("response", response)
        d.force_close()
        return lines

    def switch_cancelled():
        config.write_preset(rally, "Test Rally", {"FF": 60, "SHO": 90})
        win._presets_changed()
        win._apply_values({"FF": 70, "SHO": 80})
        win.activate_action("win.apply-preset", GLib.Variant.new_string(str(rally)))
        check((dev / "SHO").read_text().strip() == "80", "nothing applied while asking")
        lines = answer("cancel")
        check("Wheel Vibration: 40 % → 80 %" in lines, f"switch changes: {lines}")
        check(win.active_preset == gt3 and (dev / "SHO").read_text().strip() == "80",
              "cancel keeps the changes")
    yield "switch preset with unsaved changes", switch_cancelled

    def switch_saved():
        win._ask_apply_preset(rally)            # the Apply button of a tile
        answer("save")
        _n, vals = config.read_preset(gt3)
        check(vals.get("SHO") == 80, "changes saved into the old preset")
        check(win.active_preset == rally and (dev / "SHO").read_text().strip() == "90",
              "then the other preset applied")
    yield "switch and save", switch_saved

    def switch_discarded():
        win._apply_values({"SHO": 30})
        win._ask_apply_preset(gt3)
        answer("discard")
        _n, vals = config.read_preset(rally)
        check(vals.get("SHO") == 90, "old preset left as it was")
        check(win.active_preset == gt3 and (dev / "SHO").read_text().strip() == "80",
              "switched without saving")
        win._apply_values({"FF": 70, "SHO": 40})  # as the next steps expect
        win._write_preset(gt3, "Test GT3")
    yield "switch without saving", switch_discarded

    def apply_preset():
        win.activate_action("win.apply-preset", GLib.Variant.new_string(str(rally)))
        check(win.get_visible_dialog() is None, "no question without changes")
        check((dev / "SHO").read_text().strip() == "90", "preset applied to device")
        win.activate_action("win.apply-preset", GLib.Variant.new_string(str(gt3)))
        check((dev / "SHO").read_text().strip() == "40", "and back")
        # An applied preset is what the tiles compare to: none looks changed
        marked = [a for a, r in win.rows.items() if r.row.has_css_class("modified")]
        check(marked == [], f"no tile marked as changed after a preset: {marked}")
        sho = win.rows["SHO"]
        sho.set(70, silent=False)
        win.flush_live()
        check(sho.row.has_css_class("modified") and sho.revert_btn.get_sensitive(),
              "a change made by hand is marked")
        win._undo_all()
        check(sho.get() == 40 and (dev / "SHO").read_text().strip() == "40"
              and not sho.row.has_css_class("modified"),
              f"Undo goes back to the preset: {sho.get()}")
        rally.unlink()
        win._presets_changed()
    yield "apply preset", apply_preset

    def preset_on_display():
        race = config.preset_path("GT3 Race")
        config.write_preset(race, "GT3 Race", {"SHO": 30})
        win._presets_changed()
        try:
            check(not win.preset_display_row.get_active()
                  and config.get_setting("preset_on_display") is None,
                  "off unless switched on")
            before = display_text()
            win._apply_preset(race)
            check((dev / "SHO").read_text().strip() == "30"
                  and display_text() == before, "off: preset applied, display left alone: "
                  f"{(dev / 'SHO').read_text()!r} {display_text()!r} {before!r}")

            win.preset_display_row.set_active(True)
            check(config.get_setting("preset_on_display") is True, "switched on")
            win._apply_preset(gt3)
            check(display_text() == "Tes", f"name shown: {display_text()!r}")
            win._apply_preset(race)
            check(display_text() == "GT3", f"next name shown: {display_text()!r}")
            check(win._toast_text.get_label() == "Preset “GT3 Race” applied",
                  f"the usual message: {win._toast_text.get_label()!r}")

            display_file.chmod(0o640)
            display_file.write_text("same")     # to see whether it is written
            display_file.chmod(0o220)
            win._apply_preset(race)
            check(display_text() == "same", "the same name isn't written again")

            win.writable = False                # the preset waits for Apply
            try:
                win._apply_preset(gt3)
                check(win.pending and display_text() == "same",
                      "not written: no name either")
            finally:
                win.writable = True
                win._cancel_pending()

            win._desktop_notify = lambda *a: None
            try:
                win._apply_preset(gt3, game="Some Game")
                check((dev / "SHO").read_text().strip() == "40"
                      and display_text() == "Tes",
                      f"applied for a game: its name shown: {display_text()!r}")
                win._apply_preset(race, game="Some Game", connected=True)
                check(display_text() == "GT3",
                      f"also when the wheelbase gets connected: {display_text()!r}")
            finally:
                del win._desktop_notify

            display_file.unlink()               # a wheel without display file
            win._check_capabilities()
            win._apply_preset(race)
            check((dev / "SHO").read_text().strip() == "30"
                  and not display_file.exists()
                  and win._toast_text.get_label() == "Preset “GT3 Race” applied",
                  "without a display the preset applies as usual: "
                  f"{(dev / 'SHO').read_text()!r} {win._toast_text.get_label()!r}")
        finally:
            if not display_file.exists():
                display_file.write_text("")
                display_file.chmod(0o220)
            win._check_capabilities()
            win.preset_display_row.set_active(False)
            race.unlink(missing_ok=True)
            win._apply_preset(gt3)              # as the next steps expect
        check(config.get_setting("preset_on_display") is None, "switched off again")
    yield "preset name on the display", preset_on_display

    def preset_per_slot():
        two = config.preset_path("Slot Two")
        config.write_preset(two, "Slot Two", {"SHO": 30})
        win._presets_changed()
        first = int((dev / "SLOT").read_text())
        second = 2 if first != 2 else 3

        def on_slot(slot, sho):
            """The wheelbase switched slots: they hold their own values."""
            (dev / "SLOT").write_text(f"{slot}\n")
            (dev / "SHO").write_text(f"{sho}\n")
            win._load_from_device()

        def active():
            return win.active_preset, win.preset_label.get_label()
        try:
            check(win.active_preset == gt3, f"GT3 active: {win.active_preset}")
            on_slot(second, 70)
            check(active() == (None, "Presets") and not win._unsaved_preset_changes(),
                  f"no preset active in another slot: {active()}")
            win._apply_preset(two)
            check(win.active_preset == two, "a preset applied in that slot")
            on_slot(first, 40)
            check(active() == (gt3, "Test GT3") and not win._unsaved_preset_changes(),
                  f"back in the first slot: its preset again: {active()}")
            on_slot(second, 60)                 # changed meanwhile on the wheelbase
            check(active() == (two, "Slot Two •"),
                  f"the preset of the slot, with the change: {active()}")
            on_slot(first, 40)
            two.unlink()
            on_slot(second, 30)
            check(active() == (None, "Presets"), f"a deleted preset isn't active: {active()}")
        finally:
            two.unlink(missing_ok=True)
            on_slot(first, 40)
            win._presets_changed()
        check(win.active_preset == gt3, "GT3 active again, as the next steps expect")
    yield "preset per slot", preset_per_slot

    def preset_name_per_slot():
        two = config.preset_path("Slot Two")
        odd = config.preset_path("kmx")             # nothing the display can show
        config.write_preset(two, "Slot Two", {"SHO": 30})
        config.write_preset(odd, "kmx", {"SHO": 50})
        win._presets_changed()
        first = int((dev / "SLOT").read_text())
        second, third = [s for s in (2, 3, 4) if s != first][:2]

        def on_slot(slot, sho):
            (dev / "SLOT").write_text(f"{slot}\n")
            (dev / "SHO").write_text(f"{sho}\n")
            win._load_from_device()
        try:
            win.preset_display_row.set_active(True)
            win._apply_preset(gt3)
            check(display_text() == "Tes", f"GT3 shown: {display_text()!r}")
            on_slot(second, 70)
            check(display_text() == "   ", f"a slot without preset: cleared: {display_text()!r}")
            win._apply_preset(two)
            check(display_text() == "Slo", f"its preset shown: {display_text()!r}")
            on_slot(first, 40)
            check(display_text() == "Tes", f"back: the preset of that slot: {display_text()!r}")
            on_slot(second, 30)
            check(display_text() == "Slo", f"and the other one: {display_text()!r}")
            win._apply_preset(odd)
            check(display_text() == "   ",
                  f"a name it can't show clears it: {display_text()!r}")
            on_slot(third, 30)
            check(display_text() == "   ", "still clear in a slot without preset")
            win.preset_display_row.set_active(False)
            on_slot(first, 40)
            check(display_text() == "   ", "option off: nothing written on switching")
        finally:
            win.preset_display_row.set_active(False)
            two.unlink(missing_ok=True)
            odd.unlink(missing_ok=True)
            on_slot(first, 40)
            win._presets_changed()
        check(win.active_preset == gt3, "GT3 active again, as the next steps expect")
    yield "preset name per slot", preset_name_per_slot

    def menu_entries():
        labels = []
        menu = win.preset_button.get_menu_model()
        for i in range(menu.get_n_items()):
            section = menu.get_item_link(i, "section")
            for j in range(section.get_n_items() if section else 0):
                labels.append(section.get_item_attribute_value(j, "label").unpack())
        return labels

    def remove_preset_from_slot():
        first = int((dev / "SLOT").read_text())
        second = 2 if first != 2 else 3

        def on_slot(slot, sho):
            (dev / "SLOT").write_text(f"{slot}\n")
            (dev / "SHO").write_text(f"{sho}\n")
            win._load_from_device()
        stored = gt3.read_text()
        try:
            win.preset_display_row.set_active(True)
            win._apply_preset(gt3)
            check("Remove “Test GT3” from Slot" in menu_entries(),
                  f"offered in the Presets menu: {menu_entries()}")
            win.rows["SHO"].set(60, silent=False)   # an unsaved change
            win.flush_live()
            values = {p.name: p.read_text() for p in dev.iterdir() if p.is_file()}
            win.activate_action("win.remove-preset-from-slot", None)
            check(win.active_preset is None
                  and win.preset_label.get_label() == "Presets",
                  f"no preset active: {win.preset_label.get_label()!r}")
            check({p.name: p.read_text() for p in dev.iterdir() if p.is_file()}
                  == values and win.rows["SHO"].get() == 60,
                  "the values stay, nothing written")
            check(gt3.read_text() == stored, "the preset itself stays as it is")
            check(display_text() == "   ", f"display cleared: {display_text()!r}")
            check(win._toast_text.get_label()
                  == "“Test GT3” removed from the slot, its values stay",
                  f"told: {win._toast_text.get_label()!r}")
            check(not any(e.startswith("Remove") for e in menu_entries()),
                  "nothing to remove any more")
            on_slot(second, 70)
            on_slot(first, 60)
            check(win.active_preset is None, "the slot stays without preset")
        finally:
            win.preset_display_row.set_active(False)
            on_slot(first, 40)
            win._apply_preset(gt3)              # as the next steps expect
        check(win.active_preset == gt3, "GT3 active again")
    yield "remove preset from slot", remove_preset_from_slot

    def preset_values():
        win._apply_values({"SHO": 60})
        win._show_preset(gt3)
        d = win.get_visible_dialog()
        rows = {r.get_title(): (r_suffix(r), r.get_subtitle())
                for r in walk(d) if isinstance(r, Adw.ActionRow)}
        check(rows.get("Wheel Vibration") == ("40 %", "Now: 60 %"),
              f"preset value and the current one: {rows.get('Wheel Vibration')}")
        check(rows.get("Force Feedback Strength", ("", "x"))[1] in ("", None),
              "equal values not marked")
        titles = [g.get_title() for g in walk(d) if isinstance(g, Adw.PreferencesGroup)]
        check("Pedals &amp; Paddles" in titles or "Wheel Feel" in titles,
              f"groups by tab: {titles}")
        check((dev / "SHO").read_text().strip() == "60", "nothing applied by looking")
        apply_btn = next(w for w in walk(d) if isinstance(w, Gtk.Button)
                         and w.get_label() == "Apply")
        apply_btn.emit("clicked")
        d.force_close()
        answer("discard")                       # unsaved changes of Test GT3
        check((dev / "SHO").read_text().strip() == "40", "applied from the values")
    yield "preset values", preset_values

    clip = []
    copy = config.preset_path("Test GT3 (2)")

    def read_clipboard():
        clip.clear()
        win.get_clipboard().read_text_async(
            None, lambda c, r: clip.append(c.read_text_finish(r)))

    def share_as_text():
        win.activate_action("win.copy-preset-text",
                            GLib.Variant.new_string(str(gt3)))
        read_clipboard()
    yield "share as text", share_as_text

    def import_shared_text():
        text = clip[0] if clip else ""
        check(text.startswith("Understeer preset “Test GT3”\n")
              and "\nWheel Vibration: 40 %\n" in text, f"shared text: {text!r}")
        win._import_text(text)
        d = win.get_visible_dialog()
        check(isinstance(d, Adw.AlertDialog) and d.has_response("replace")
              and d.has_response("keep"), "same preset: replace or keep both")
        answer("replace")
        _n, vals = config.read_preset(gt3)
        check(vals.get("SHO") == 40, "replaced by the same values")
        win._import_text(text.replace('"SHO": 40', '"SHO": 70'))
        lines = answer("keep")
        check(lines == ["Wheel Vibration: 40 % → 70 %"], f"import changes: {lines}")
        _n, vals = config.read_preset(copy)
        check(vals.get("SHO") == 70, "kept both")
        win._import_text("no preset here")
        d = win.get_visible_dialog()
        check(isinstance(d, Adw.AlertDialog)
              and d.get_heading() == "No Preset Found", "not a preset")
        close_dialogs(win)
    yield "import shared text", import_shared_text

    def import_too_long_number():
        """A number too long for Python's int: told as no preset, in the
        import and in the paste dialog; nothing written or applied."""
        big = ('{"understeer_preset": 1, "name": "Big Number", '
               '"values": {"FF": 1' + "0" * 5000 + '}}')
        files = sorted(f.name for f in config.CONFIG_DIR.iterdir())
        device_files = {f.name: f.read_text() for f in dev.iterdir() if f.is_file()}
        tuning = win._collect_values()
        source = scratch / "big-number.json"            # as Import File… reads it
        source.write_text(big, encoding="utf-8")
        win._import_text(source.read_text(encoding="utf-8"), source.stem)
        d = win.get_visible_dialog()
        check(isinstance(d, Adw.AlertDialog) and d.get_heading() == "No Preset Found",
              f"file import: no preset ({d and d.get_heading()})")
        close_dialogs(win)
        win._ask_paste_preset(big)                      # the paste dialog
        d = win.get_visible_dialog()
        labels = [w.get_label() for w in walk(d) if isinstance(w, Gtk.Label)
                  and w.has_css_class("error")]
        check(any(l.startswith("No preset found.") for l in labels),
              f"paste: no preset told: {labels}")
        add = next(w for w in walk(d) if isinstance(w, Gtk.Button)
                   and "suggested-action" in w.get_css_classes())
        check(not [w for w in walk(d) if isinstance(w, Adw.ExpanderRow)]
              and not add.get_sensitive(), "paste: nothing to add")
        close_dialogs(win)
        check(sorted(f.name for f in config.CONFIG_DIR.iterdir()) == files,
              "no preset or part file written")
        check({f.name: f.read_text() for f in dev.iterdir() if f.is_file()}
              == device_files, "the wheelbase was not written")
        check(win._collect_values() == tuning, "tuning values unchanged")
        source.unlink()
    yield "import a too long number", import_too_long_number

    def share_as_json():
        win.activate_action("win.copy-preset-json",
                            GLib.Variant.new_string(str(copy)))
        copy.unlink()
        win._presets_changed()
        win.activate_action("win.paste-preset", None)
    yield "share as JSON and paste", share_as_json

    def text_view(d):
        return next((w for w in walk(d) if isinstance(w, Gtk.TextView)), None)

    def add_button(d):
        return next(w for w in walk(d) if isinstance(w, Gtk.Button)
                    and "suggested-action" in w.get_css_classes())

    def paste_dialog():
        d = win.get_visible_dialog()
        check(d is not None and text_view(d) is not None, "paste dialog shown")
        if d is None or text_view(d) is None:
            return
        check(not isinstance(d, Adw.AlertDialog),
              "no window handle around the text field")
        buffer = text_view(d).get_buffer()
        pasted = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
        check('"Test GT3 (2)"' in pasted, f"preset taken from the clipboard: {pasted!r}")
        check(not config.preset_path("Test GT3 (2)").exists(),
              "nothing added before confirming")
        buffer.set_text("rm -rf ~")
        check(not add_button(d).get_sensitive(), "no preset: can't add")
        buffer.set_text(pasted)
        check(add_button(d).get_sensitive(), "preset: can add")
        add_button(d).emit("clicked")
        d.force_close()
    yield "paste dialog", paste_dialog

    def private_clipboard():
        win.get_clipboard().set("my secret")
    yield "other text on the clipboard", private_clipboard

    def not_shown():
        win.activate_action("win.paste-preset", None)
    yield "paste again", not_shown

    def private_kept():
        d = win.get_visible_dialog()
        view = text_view(d) if d is not None else None
        buffer = view.get_buffer() if view else None
        check(buffer is not None and buffer.get_char_count() == 0,
              "other clipboard text is not shown")
        close_dialogs(win)
        name = "<b>Bold</b> & My_Preset"
        win._import_text(sharing.preset_json(name, {"FF": 33}))
        tiles = [w.get_label() for w in walk(win.presets_flow)
                 if isinstance(w, Gtk.Label) and "preset-name" in w.get_css_classes()]
        check(name in tiles, f"name shown as plain text: {tiles}")
        config.preset_path(name).unlink()
        win._presets_changed()
    yield "clipboard stays private", private_kept

    def paste_thread():
        thread = ("Hi, my presets:\n" + sharing.preset_text("Thread A", {"FF": 11})
                  + "\n> quoted: " + sharing.preset_json("Thread A", {"FF": 11})
                  + "\nand " + sharing.preset_json("Test GT3", {"SHO": 5}))
        win._ask_paste_preset(thread)
        d = win.get_visible_dialog()
        rows = [w for w in walk(d) if isinstance(w, Adw.ExpanderRow)]
        check([r.get_title() for r in rows] == ["Thread A", "Test GT3"],
              f"presets found in the thread: {[r.get_title() for r in rows]}")
        check(add_button(d).get_label() == "Add (2)",
              f"add label: {add_button(d).get_label()!r}")
        boxes = [w for w in walk(d) if isinstance(w, Gtk.CheckButton)]
        boxes[1].set_active(False)
        check(add_button(d).get_label() == "Add (1)", "only the checked ones")
        add_button(d).emit("clicked")
        d.force_close()
        _n, vals = config.read_preset(config.preset_path("Thread A"))
        check(vals == {"FF": 11}, f"thread preset added: {vals}")
        _n, vals = config.read_preset(gt3)
        check(vals.get("SHO") == 40, "unchecked preset left out")
        check(win.get_visible_dialog() is None, "nothing to ask")
        config.preset_path("Thread A").unlink()
        win._presets_changed()
    yield "paste a thread", paste_thread

    def one_after_another():
        win._import_presets([sharing.Found("Test GT3", {"SHO": 5}, 1),
                             sharing.Found("Test GT3", {"SHO": 6}, 2)])
        d = win.get_visible_dialog()
        check(isinstance(d, Adw.AlertDialog)
              and d.get_response_label("cancel") == "Skip", "skip offered")
        answer("cancel")
        answer("keep")
        _n, vals = config.read_preset(gt3)
        check(vals.get("SHO") == 40, "skipped one left out")
        third = config.preset_path("Test GT3 (3)")     # (2) is there already
        _n, vals = config.read_preset(third)
        check(vals == {"SHO": 6}, f"next one asked and kept: {vals}")
        third.unlink()
        win._presets_changed()
    yield "names taken, one after another", one_after_another

    def pasted():
        _n, vals = config.read_preset(copy)
        check(vals.get("SHO") == 70, "pasted preset added")
        names = [n for n, _p in config.list_presets()]
        check("Test GT3 (2)" in names, f"pasted preset listed: {names}")
        text = sharing.preset_json("Test GT3", {"SHO": 10})
        win._import_text(text)
        answer("replace")
        _n, vals = config.read_preset(gt3)
        check(vals == {"SHO": 10}, f"replaced: {vals}")
        check(win.preset_label.get_label() == "Test GT3 •",
              "replaced active preset differs from the settings")
        win._write_preset(gt3, "Test GT3")      # as the next steps expect
        copy.unlink()
        win._presets_changed()
    yield "pasted", pasted

    def folders():
        drift, climb = config.preset_path("Drift F"), config.preset_path("Climb F")
        config.write_preset(drift, "Drift F", {"FF": 55}, "BeamNG")
        config.write_preset(climb, "Climb F", {"FF": 60})
        try:
            win._presets_changed()
            check(list(win.folder_flows) == ["BeamNG"], f"folders: {list(win.folder_flows)}")

            def names(flow):
                return [w.get_label() for w in walk(flow) if isinstance(w, Gtk.Label)
                        and "preset-name" in w.get_css_classes()]
            check(names(win.folder_flows["BeamNG"]) == ["Drift F"], "tile in its folder")
            check("Climb F" in names(win.presets_flow) and "Drift F" not in
                  names(win.presets_flow), "the others outside")
            # Dropped on a folder; one typed in another spelling is the same
            win._drop_preset(climb, "beamng")
            check(config.preset_folder(climb) == "BeamNG", "moved, spelled as the folder")
            check(names(win.folder_flows["BeamNG"]) == ["Climb F", "Drift F"],
                  "both in the folder")
            # The Presets menu: a submenu for the folder
            model = win.preset_button.get_menu_model()
            subs = []
            for i in range(model.get_n_items()):
                section = model.get_item_link(i, "section")
                for j in range(section.get_n_items() if section else 0):
                    sub = section.get_item_link(j, "submenu")
                    if sub is not None:
                        label = section.get_item_attribute_value(j, "label", None)
                        subs.append((label.unpack(), sub.get_n_items()))
            check(subs == [("BeamNG", 2)], f"submenu in the Presets menu: {subs}")
            tray_entries = [e for e in application._tray_presets() if len(e) == 2]
            check([(f, [p[0] for p in ps]) for f, ps in tray_entries]
                  == [("BeamNG", ["Climb F", "Drift F"])], f"tray: {tray_entries}")
            # A new preset is suggested the folder of the active one
            win._set_active_preset(drift, {"FF": 55})
            win._ask_preset_name()
            d = win.get_visible_dialog()
            rows = {r.get_title(): r.get_text() for r in walk(d)
                    if isinstance(r, Adw.EntryRow)}
            check(rows == {"Name": "", "Folder (optional)": "BeamNG"}, f"save as: {rows}")
            offered = [r for r in walk(d) if isinstance(r, Adw.ActionRow)]
            check([r.get_title() for r in offered] == ["BeamNG"],
                  f"folders suggested: {[r.get_title() for r in offered]}")
            folder_row = [r for r in walk(d) if isinstance(r, Adw.EntryRow)][1]
            folder_row.set_text("")
            offered[0].emit("activated")
            check(folder_row.get_text() == "BeamNG", "a click fills in the folder")
            d.force_close()
            # A new folder, empty: on the page, not in the menus
            win._ask_new_folder()
            d = win.get_visible_dialog()
            check(isinstance(d, Adw.Dialog) and d.get_title() == "New Folder",
                  "new folder asked")
            entry = [w for w in walk(d) if isinstance(w, Adw.EntryRow)][0]
            hint = [w for w in walk(d) if isinstance(w, Gtk.Label)
                    and "error" in w.get_css_classes()][0]
            check(not d.ok_button.get_sensitive() and not hint.get_opacity(),
                  "no name yet: Create off, no red hint")
            entry.set_text("x")
            check(d.ok_button.get_sensitive(), "Create on with a name")
            entry.set_text("  ")
            check(not d.ok_button.get_sensitive() and hint.get_opacity() == 1
                  and "error" in entry.get_css_classes(), "emptied: red hint")
            d.force_close()
            win._new_folder(" Rally ")
            check(list(win.folder_flows) == ["BeamNG", "Rally"]
                  and win.folder_flows["Rally"] is None, "empty folder shown")
            check(not any(len(e) == 2 and e[0] == "Rally"
                          for e in application._tray_presets()), "not in the tray")
            win._drop_preset(drift, "Rally")
            check(names(win.folder_flows["Rally"]) == ["Drift F"], "dropped in")
            win._drop_preset(drift, None)
            check("Drift F" in names(win.presets_flow) and win.folder_flows["Rally"] is None,
                  "dropped out; the folder stays")
            # A preset dropped on New Folder: asked for the name, then in it
            win._ask_new_folder(drift)
            d = win.get_visible_dialog()
            body = [w.get_label() for w in walk(d) if isinstance(w, Gtk.Label)]
            check("“Drift F” is put into it." in body, f"body: {body}")
            [w for w in walk(d) if isinstance(w, Adw.EntryRow)][0].set_text("Stage")
            d.ok_button.emit("clicked")
            check(config.preset_folder(drift) == "Stage", "new folder with the preset")
            win._ask_delete_folder("Stage", 1)
            answer("keep")
            check(config.preset_folder(drift) is None and "Stage" not in win.folder_flows,
                  "folder deleted, preset kept")
            # Deleted with its presets, then undone
            config.write_preset(config.preset_path("Gone F"), "Gone F", {"FF": 30}, "Trash")
            win._presets_changed()
            win._set_active_preset(config.preset_path("Gone F"), {"FF": 30})
            games_before = win.games_page.games
            win.games_page.games = [dict(game="g", name="BeamNG.drive", auto=True,
                                         preset="Gone F.json")]
            # One preset from its menu: at once into the trash, with Undo
            gone = config.preset_path("Gone F")
            win.activate_action("win.delete-preset", GLib.Variant.new_string(str(gone)))
            check(not gone.exists(), f"deleted at once (dialog: {win.get_visible_dialog()})")
            check("Used by: BeamNG.drive" in win._toast_text.get_label(),
                  f"game named: {win._toast_text.get_label()}")
            check([i["name"] for i in trash.items()] == ["Gone F"], "in the trash")
            win._on_toast_button(win._toast)       # Undo
            check(config.preset_folder(gone) == "Trash" and not trash.items(),
                  "undone: back in its folder, out of the trash")
            win._set_active_preset(gone, {"FF": 30})
            win._ask_delete_folder("Trash", 1)
            d = win.get_visible_dialog()
            check("Used by: BeamNG.drive" in d.get_body(), "game named for the folder")
            win.games_page.games = games_before
            check(d.get_response_label("all") == "Delete with Presets",
                  "delete with presets offered")
            answer("all")
            check(not config.preset_path("Gone F").exists()
                  and "Trash" not in win.folder_flows, "folder and preset deleted")
            check(win.active_preset is None, "deleted preset no longer active")
            win._on_toast_button(win._toast)       # Undo
            check(config.preset_folder(config.preset_path("Gone F")) == "Trash",
                  "undone: preset back in its folder")
            config.preset_path("Gone F").unlink()
            config.delete_folder("Trash")
            win._presets_changed()
            win._ask_delete_folder("Rally", 0)
            check("Rally" not in win.folder_flows, "empty folder deleted without asking")
            win._drop_preset(drift, "BeamNG")
            check(win._shared(drift)[2] == "BeamNG", "shared with its folder")
            shared = config.preset_path("Shared F")
            win._import_text(sharing.preset_json("Shared F", {"FF": 40}, "beamng"))
            check(config.preset_folder(shared) == "BeamNG", "pasted into its folder")
            config.write_preset(shared, "Shared F", {"FF": 40}, "Mine")
            win._import_text(sharing.preset_json("Shared F", {"FF": 41}))
            answer("replace")
            check(config.preset_folder(shared) == "Mine", "replaced, stays in its folder")
            shared.unlink()
            config.delete_folder("Mine")            # kept while empty
            win._presets_changed()
            win._rename_folder("BeamNG", "Beam")
            check(config.list_folders() == ["Beam"] and list(win.folder_flows) == ["Beam"],
                  "folder renamed")
            win._rename_folder("Beam", "")
            check(config.list_folders() == [] and not win.folder_flows, "taken out")
            win._set_preset_folder(drift, "Drift F", "Beam")
            win._set_preset_folder(drift, "Drift F", None)
            check(config.preset_folder(drift) is None, "no folder again")
        finally:
            drift.unlink(missing_ok=True)
            climb.unlink(missing_ok=True)
            config.set_setting("preset_folders", None)
            win._set_active_preset(gt3, config.read_preset(gt3)[1])
    yield "folders", folders

    def choose_and_trash():
        a, b = config.preset_path("Pick A"), config.preset_path("Pick B")
        config.write_preset(a, "Pick A", {"FF": 10})
        config.write_preset(b, "Pick B", {"FF": 20}, "Picks")
        sel = win.preset_selection
        try:
            win._presets_changed()
            sel.start()
            catchers = [w for w in walk(win.presets_box) if isinstance(w, Gtk.Button)
                        and "select-catcher" in w.get_css_classes()]
            check(sel.bar.get_revealed() and len(catchers) == len(sel._available),
                  f"choosing: {len(catchers)} tiles to pick")
            check(sel.button.get_label() == "Done", "Select turned into Done")
            sel.toggle(str(a))
            sel.toggle(str(b))
            check(sel.count.get_label() == "Selected: 2", sel.count.get_label())
            sel.delete_button.emit("clicked")
            check(not a.exists() and not b.exists() and not sel.active,
                  "chosen ones deleted, choosing ended")
            check(win._toast_text.get_label() == "Presets deleted: 2", win._toast_text.get_label())
            win._on_toast_button(win._toast)
            check(a.exists() and config.preset_folder(b) == "Picks", "both back")
            sel.start()
            sel.all_button.emit("clicked")
            check(sel.keys == set(sel._available)
                  and sel.all_button.get_label() == "Select None", "all chosen")
            win._select_page("games")
            check(not sel.active, "choosing ends on another page")
            # Games: rename, choose, remove, back from the trash
            page = win.games_page
            before = list(page.games)
            page._add("dummy:1", "Dummy One")
            page._add("dummy:2", "Dummy Two")
            dummy = [g for g in page.games if g["game"] == "dummy:1"][0]
            page._rename(dummy, "  Dummy   First ")
            check(dummy["name"] == "Dummy First", f"renamed: {dummy['name']!r}")
            page.selection.start()
            page.selection.toggle("dummy:1")
            page.selection.toggle("dummy:2")
            page.selection.delete_button.emit("clicked")
            check(not any(g["game"].startswith("dummy:") for g in page.games)
                  and len(config.load_games()) == len(before), "games removed")
            check(win._toast_text.get_label() == "Games deleted: 2", win._toast_text.get_label())
            # The trash of the Games page: only games, put one back from there
            sel.start()
            sel.toggle(str(a))
            sel.delete_button.emit("clicked")
            shown = win._show_trash("game")

            def titles():
                return [r.get_title() for r in walk(shown.rows)
                        if isinstance(r, Adw.ActionRow)]
            check({"Dummy First", "Dummy Two"} == set(titles()),
                  f"games in their trash: {titles()}")
            item = [i for i in trash.items() if i["name"] == "Dummy Two"][0]
            win._restore_from_trash(item)
            check(any(g["game"] == "dummy:2" for g in page.games)
                  and titles() == ["Dummy First"], "restored from the trash")
            win._ask_empty_trash("game").emit("response", "empty")
            check(titles() == ["The trash is empty"]
                  and [i["name"] for i in trash.items()] == ["Pick A"],
                  "games emptied, the preset still there")
            shown.force_close()
            page.games = [g for g in page.games if not g["game"].startswith("dummy:")]
            page._save()
            page.refresh()
        finally:
            sel.stop()
            a.unlink(missing_ok=True)
            b.unlink(missing_ok=True)
            config.delete_folder("Picks")
            trash.empty()
            win._select_page("presets")
            win._presets_changed()
    yield "choose and trash", choose_and_trash

    def long_names():
        """Very long names end in "…": they must not make tiles, menus,
        lists or messages wider, nor the window."""
        name = "Nordschleife Endurance for long nights with rain and little grip at the end"
        nospace = "Supercalifragilistic_Setup_Without_Any_Spaces_1234567890_ABCDEFGHIJ"
        folder = "Assetto Corsa Competizione Endurance Championship Season 2026 Part Two"
        game_name = "The Very Long Racing Game Title Ultimate Deluxe Remastered Edition"
        long_path, nospace_path = config.preset_path(name), config.preset_path(nospace)
        config.write_preset(long_path, name, {"FF": 10})
        config.write_preset(nospace_path, nospace, {"FF": 20}, folder)
        page = win.games_page
        page._add("dummy:long", game_name)
        game = [g for g in page.games if g["game"] == "dummy:long"][0]
        game["preset"] = nospace_path.name

        def width(widget):
            return widget.measure(Gtk.Orientation.HORIZONTAL, -1)[:2]
        before = (win.active_preset, win.active_values)
        try:
            win._presets_changed()
            win._set_active_preset(long_path, config.read_preset(long_path)[1])
            win._select_page("presets")
            tiles = [w for w in walk(win.presets_box)
                     if "preset-tile" in w.get_css_classes()]
            widest = max(width(t)[1] for t in tiles)
            check(len(tiles) >= 3 and widest < 400, f"preset tiles not widened: {widest}")
            check(width(win.preset_label)[1] < 300,
                  f"preset button short: {width(win.preset_label)}")
            labels = []
            menu = win.preset_button.get_menu_model()
            for i in range(menu.get_n_items()):
                section = menu.get_item_link(i, "section")
                for j in range(section.get_n_items() if section else 0):
                    labels.append(section.get_item_attribute_value(j, "label").unpack())
            check(max(map(len, labels)) <= 60 and any(n.endswith("…") for n in labels),
                  f"menu entries cut: {max(map(len, labels))}")
            win._set_preset_folder(long_path, name, folder)
            moved = win._toast_text.get_label()
            check(len(moved) <= 100 and moved.endswith("”"), f"names cut in message: {moved!r}")
            win._delete_presets([long_path])
            check(width(win._toast_text)[0] < 600, f"message short: {width(win._toast_text)}")
            win._on_toast_button(win._toast)            # undo
            win._select_page("games")
            game_tiles = [w for w in walk(page.flow) if "game-tile" in w.get_css_classes()]
            widest = max(width(t)[1] for t in game_tiles)
            check(widest < 300, f"game tiles not widened: {widest}")
            choose = [w for w in walk(page.flow) if isinstance(w, Gtk.DropDown)]
            check(all(width(d)[1] < 260 for d in choose),
                  f"preset choice short: {[width(d) for d in choose]}")
            check(width(win)[0] < 1000, f"window not widened: {width(win)}")
        finally:
            page.games = [g for g in page.games if g["game"] != "dummy:long"]
            page._save()
            for path in (long_path, nospace_path):
                path.unlink(missing_ok=True)
            config.delete_folder(folder)
            trash.empty()
            win._set_active_preset(*before)
            win._select_page("presets")
    yield "long names", long_names

    def damaged_presets():
        broken = config.CONFIG_DIR / "Broken.json"
        broken.write_text("[1, 2]")
        bad = config.preset_path("Bad Values")
        bad.write_text('{"name": "Bad Values", "values": {"FF": "x", "SHO": 30}}')
        before = (win.active_preset, win.active_values)
        values = win._collect_values()
        try:
            win._presets_changed()
            win._apply_preset(bad)
            check(win.rows["SHO"].get() == 30, "the valid values of a damaged preset applied")
            win._apply_preset(broken)
            d = win.get_visible_dialog()
            check(d is not None and d.get_heading() == "Could not load preset",
                  "error shown for a file without a preset")
        finally:
            close_dialogs(win)
            broken.unlink()
            bad.unlink()
            win._apply_values(values)
            win._set_active_preset(*before)
    yield "damaged presets", damaged_presets

    def save_as_into_folder():
        path = config.preset_path("Folder Test")
        config.write_preset(path, "Folder Test", {"FF": 10})
        before = (win.active_preset, win.active_values)
        try:
            win._save_preset("Folder Test", "Saved Into")
            win.get_visible_dialog().emit("response", "overwrite")
            check(config.preset_folder(path) == "Saved Into",
                  f"saved over it into the folder chosen: {config.preset_folder(path)}")
            win._save_preset("Folder Test", "")
            win.get_visible_dialog().emit("response", "overwrite")
            check(config.preset_folder(path) == "Saved Into",
                  "no folder entered: saved over it where it is")
        finally:
            close_dialogs(win)
            path.unlink(missing_ok=True)
            config.delete_folder("Saved Into")
            win._set_active_preset(*before)
    yield "save as preset into a folder", save_as_into_folder

    def no_write_access():
        """Every write would ask for a password: changes wait for Apply."""
        before = (win.active_preset, win.active_values)
        values = win._collect_values()
        waiting = config.preset_path("Waiting")
        win._load_from_device()         # as at the start: nothing to undo
        ff = win.rows["FF"].get()
        win.writable = False
        try:
            win.rows["FF"].set(ff - 7, silent=False)
            check(win.pending == {"FF": ff - 7} and win.pending_bar.get_revealed(),
                  f"a change waits for Apply: {win.pending}")
            check((dev / "FF").read_text().strip() == str(ff), "nothing written yet")
            win._undo_all()                             # Discard
            check(not win.pending and not win.pending_bar.get_revealed(),
                  f"nothing left to apply after Discard: {win.pending}")
            outcome, _failed = win._apply_values(values)
            check(outcome == "written" and not win.pending,
                  f"no password for what the wheelbase has: {outcome} {win.pending}")
            # The preset of a game that starts while the window is closed
            config.write_preset(waiting, "Waiting", {"FF": ff - 10})
            win._presets_changed()
            win._desktop_notify = lambda *a: None
            win.go_to_background(announce=False)
            win._apply_preset(waiting, game="Some Game")
            check(win.pending == {"FF": ff - 10}, f"preset waits: {win.pending}")
            check(win.rows["FF"].baseline == ff,
                  "a preset waiting for Apply is still a change to discard")
            win.show_again()
            check(win.pending == {"FF": ff - 10} and win.pending_bar.get_revealed()
                  and win.rows["FF"].get() == ff - 10,
                  f"still waiting for Apply with the window open: {win.pending}")
            win._flush_pending()                        # Apply
            check((dev / "FF").read_text().strip() == str(ff - 10), "written by Apply")
        finally:
            win.writable = True
            win._cancel_pending()
            del win._desktop_notify
            waiting.unlink(missing_ok=True)
            win._apply_values(values)
            win._set_active_preset(*before)
    yield "no write access", no_write_access
    yield "window open again", lambda: check(win.get_visible(), "window shown")

    def damaged_settings():
        """Settings changed by hand or from a damaged export: the window
        is still built, with what can be used of them."""
        kept = {f: f.read_bytes() if f.exists() else None
                for f in (config.APP_SETTINGS_FILE, config.AXES_FILE,
                          config.SLOT_NAMES_FILE, config.SLOT_COUNTS_FILE)}
        old_page = win.games_page
        try:
            data = config.load_json(config.APP_SETTINGS_FILE, {})
            data.update({"theme": ["carbon"], "accent": {"a": 1}, "color_scheme": 5,
                         "steamgriddb_key": 123, "last_version": 7, "layout": [],
                         "language": {"de": 1}})
            config.APP_SETTINGS_FILE.write_text(json.dumps(data))
            config.AXES_FILE.write_text('{"FANATEC Pedals:1": ["x"]}')
            config.SLOT_NAMES_FILE.write_text(
                '{"0EB7:0020": {"\u00b2": "x", "1": "Race"}}')
            config.SLOT_COUNTS_FILE.write_text('{"0EB7:0020": 6}')   # older versions
            theme.apply()
            win.axis_roles = config.load_axis_roles()
            win.relocalize()
            win._announce_update()
            check(win.slot_names == {1: "Race"} and win.slot_count == 5,
                  f"usable slot names kept, 5 slots: {win.slot_names} {win.slot_count}")
            check(win.games_page.key_row.get_text() == "", "a key that is no text is none")
            check(old_page.replaced and not win.games_page.replaced,
                  "the Games page before the rebuild no longer saves")
        finally:
            for f, content in kept.items():
                if content is None:
                    f.unlink(missing_ok=True)
                else:
                    f.write_bytes(content)
            theme.apply()
            win.axis_roles = config.load_axis_roles()
            win.relocalize()
    yield "damaged settings", damaged_settings

    def not_utf8():
        bad = config.CONFIG_DIR / "Latin.json"
        bad.write_bytes(b'{"name": "N\xfcrburgring", "values": {"FF": 50}}')
        win._presets_changed()
        win._delete_presets([bad])
        check(not bad.exists(), "a preset file that is no UTF-8 can be deleted")
        trash.empty()
        win._trash_changed()
    yield "delete a file that is no UTF-8", not_utf8

    def folder_partly_deleted():
        """Delete with Presets, but one can't go: its folder stays."""
        first, second = config.preset_path("Part A"), config.preset_path("Part B")
        config.write_preset(first, "Part A", {"FF": 10}, "Partly")
        config.write_preset(second, "Part B", {"FF": 20}, "Partly")
        win._presets_changed()
        real = trash.put_preset

        def fail_second(path):
            if pathlib.Path(path) == second:
                raise OSError("Disk full")
            return real(path)
        trash.put_preset = fail_second
        try:
            win._delete_presets([first, second], folder="Partly")
            check(config.preset_folder(second) == "Partly"
                  and "Partly" in config.list_folders(),
                  "the folder stays with the preset that could not be deleted")
            check(win._toast_text.get_label() == "“Part A” deleted",
                  f"told what was deleted: {win._toast_text.get_label()!r}")
        finally:
            trash.put_preset = real
            close_dialogs(win)
            second.unlink(missing_ok=True)
            config.delete_folder("Partly")
            trash.empty()
            win._presets_changed()
            win._trash_changed()
    yield "folder deleted in part", folder_partly_deleted

    def no_auto():
        """A wheelbase without Auto (e.g. ClubSport V2.5) takes its largest
        angle for it."""
        tile = SettingTile(win.rows["SEN"].setting, lambda t: None)
        tile.set_upper(900, has_auto=False)
        tile.set(0)
        check(tile.get() == 900 and tile.value_label.get_label() == "900°",
              f"largest angle instead of Auto: {tile.value_label.get_label()!r}")
        tile.set_upper(2520, has_auto=True)
        tile.set(0)
        check(tile.get() == 0 and tile.value_label.get_label() == "Auto", "Auto with it")
    yield "wheelbase without Auto", no_auto

    def file_dialogs():
        """What happens once a file is chosen, for every file dialog."""
        real = files.file_dialog
        shared, exported = scratch / "shared.json", scratch / "by-dialog"
        picture = scratch / "cover.png"
        picture.write_bytes(tiny_png())
        page = win.games_page
        try:
            files.file_dialog = lambda *a, **k: ChosenFile(shared)
            win._export_preset(str(gt3))
            check("understeer_preset" in shared.read_text(), "preset saved as file")
            win._ask_import_preset()
            d = win.get_visible_dialog()
            check(isinstance(d, Adw.AlertDialog) and d.has_response("replace"),
                  "preset file read: its name is taken")
            close_dialogs(win)
            files.file_dialog = lambda *a, **k: ChosenFile(exported)
            win._ask_export()
            check(exported.with_suffix(".zip").is_file(), ".zip added and written")
            files.file_dialog = lambda *a, **k: ChosenFile(exported.with_suffix(".zip"))
            win._ask_import()
            d = win.get_visible_dialog()
            check(isinstance(d, Adw.AlertDialog)
                  and d.get_heading() == "Import from This File?", "export read")
            close_dialogs(win)
            page._add("dummy:cover", "Cover Test")
            game = [g for g in page.games if g["game"] == "dummy:cover"][0]
            files.file_dialog = lambda *a, **k: ChosenFile(picture)
            page._choose_cover(game)
            check(config.game_cover_path(game) is not None, "picture chosen for a game")
            config.remove_game_cover(game)
        finally:
            files.file_dialog = real
            close_dialogs(win)
            page.games = [g for g in page.games if g["game"] != "dummy:cover"]
            page._save()
            page.refresh()
    yield "file dialogs", file_dialogs


    def rename():
        win._rename_preset(config.preset_path("Test GT3"), "Test GT3", "Renamed")
        check(config.preset_path("Renamed").is_file(), "renamed file exists")
        check(win.active_preset == config.preset_path("Renamed"), "active follows rename")
        check(win.preset_label.get_label().startswith("Renamed"),
              f"preset button shows new name: {win.preset_label.get_label()!r}")
    yield "rename preset", rename

    def rebuilt_without_wheel_base():
        # Nothing to read the values from again after the window is rebuilt
        path, win.device_path = win.device_path, None
        try:
            win._apply_values({"SEN": 540, "SHO": 30})
            win.relocalize()
            shown = {a: win.rows[a].get() for a in ("SEN", "SHO")}
            check(shown == {"SEN": 540, "SHO": 30},
                  f"values kept without a wheelbase: {shown}")
            win._set_setting("SEN", 0)                  # the Auto button
            check(win.rows["SEN"].value_label.get_label() == "Auto",
                  "Auto also without a wheelbase, e.g. for a preset")
        finally:
            win.device_path = path
            win.relocalize()
    yield "rebuilt without wheelbase", rebuilt_without_wheel_base

    def dialogs():
        win._ask_preset_name()
        win._confirm_overwrite(config.preset_path("Renamed"))
        win._ask_rename_preset(config.preset_path("Renamed"), "Renamed")
        win._confirm_reset()
        win._error("Could not save", "Disk full")
    yield "open dialogs", dialogs
    yield "close dialogs", lambda: close_dialogs(win)

    def reset_failed():
        real = window_module.write_values
        window_module.write_values = lambda writes: list(writes)
        try:
            win._reset_slots()
        finally:
            window_module.write_values = real
        check(win._toast_text.get_label() == "Could not reset the tuning slots",
              f"failed reset told: {win._toast_text.get_label()!r}")
    yield "reset failed", reset_failed

    def steam_names():
        from understeer import games
        real = games.installed_games
        games.installed_games = lambda: [("1213210", "Command & Conquer Remastered")]
        try:
            win.games_page._ask_game()
        finally:
            games.installed_games = real
        texts = [w.get_text() for w in walk(win.get_visible_dialog())
                 if isinstance(w, Gtk.Label)]
        check("Command & Conquer Remastered" in texts, f"name with & shown: {texts}")
    yield "Steam names with &", steam_names
    yield "close the game list", lambda: close_dialogs(win)

    def live_input():
        # A wheel and pedals, as the input devices would report them.
        win.inputs.axes = {}
        for name, code, value in (("FANATEC Wheel", 0, 40000),
                                  ("FANATEC Pedals", 1, 30000),
                                  ("FANATEC Pedals", 2, 65535),
                                  ("FANATEC Pedals", 5, 0)):
            axis = inputs.Axis(name, code, 0, 65535, value)
            win.inputs.axes[axis.key] = axis
        win._toggle_hidden(True)
        win._reset_peaks()
        win._update_inputs()
        win._rebuild_axes_list()
        win.tabs.set_visible_child_name("pedals")
        win._select_page("tuning")
    yield "live input", live_input
    yield "live input shown", lambda: (
        win._update_inputs(),
        check(win.steer_label.get_label() not in ("", "—"),
              f"steering angle shown: {win.steer_label.get_label()!r}"))

    # -- hiding an axis on the pedals tab: the eye, not a role --------------
    def role_lists():
        return [w for w in walk(win.axes_flow) if isinstance(w, Gtk.DropDown)]

    def pedals_hide():
        items = role_lists()[0].get_model()
        texts = [items.get_string(i) for i in range(items.get_n_items())]
        check("Hidden" not in texts, f"hiding is no role: {texts}")
        win._set_axis_role("FANATEC Pedals:2", "brake")
    yield "pedals hide", pedals_hide
    yield "pedals hide eye", lambda: next(
        w for w in walk(win.axes_flow) if isinstance(w, Gtk.Button)
        and w.get_icon_name() == "view-conceal-symbolic"
        and "Brake" in [x.get_label() for x in walk(w.get_parent())
                        if isinstance(x, Gtk.Label)]).emit("clicked")
    def pedals_hidden():
        check(win.axis_roles.get("FANATEC Pedals:2") == "hidden"
              and win.roles_before_hidden.get("FANATEC Pedals:2") == "brake",
              f"hidden, role kept: {win.axis_roles}")
        # shown with the hidden axes; its list shows the kept role
        lists = role_lists()
        check(len(lists) == 3, f"hidden axis shown on request: {len(lists)}")
        win._choose_axis_role("FANATEC Pedals:2", "clutch")
    yield "pedals hidden", pedals_hidden
    yield "pedals role while hidden", lambda: (
        check(win.axis_roles.get("FANATEC Pedals:2") == "hidden"
              and win.roles_before_hidden.get("FANATEC Pedals:2") == "clutch",
              "role changed, still hidden"),
        win._set_axis_hidden("FANATEC Pedals:2", False))
    yield "pedals shown again", lambda: (
        check(win.axis_roles.get("FANATEC Pedals:2") == "clutch",
              f"role back: {win.axis_roles}"),
        win._set_axis_role("FANATEC Pedals:2", ""))

    # -- axis diagnostics on the same axes, no second reader --------------
    def axis_diagnostics():
        hat = inputs.Axis("FANATEC Wheel", 0x10, -1, 1, 0, fuzz=0, flat=0)
        win.inputs.all_axes = dict(win.inputs.axes)
        win.inputs.all_axes[hat.key] = hat
        win.inputs.devices = ["FANATEC Wheel", "FANATEC Pedals"]
        check(not any(win.lookup_action(a) for a in (
            "axis-diagnostics", "button-diagnostics", "led-diagnostics")),
            "no diagnostics in the menu any more")
        win._select_page("diagnostics")
        win._on_input_gone()        # the devices changed: pages rebuilt
    yield "axis diagnostics", axis_diagnostics

    def diagnostics_shown():
        diag = win.axis_diagnostics
        page = win.diagnostics_page
        check(page.tab == "axes" and page.shown("axes")
              and win.views.get_visible_child_name() == "diagnostics",
              "diagnostics view on its first tab")
        check(set(diag.widgets) == set(win.inputs.all_axes),
              f"a card per axis: {sorted(diag.widgets)}")
        throttle = win.inputs.all_axes["FANATEC Pedals:1"]
        # What decides the layout: the tile's place in the grid, which asks
        # for the shared column width whatever the text in the tile says
        card = diag.widgets[throttle.key]["bar"].get_parent().get_parent()
        place = card.get_parent()
        before = place.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        throttle.update(0)
        throttle.update(65535)
        win._update_inputs()
        w = diag.widgets[throttle.key]
        after = place.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        check(before == after, f"tile keeps its width: {before} -> {after}")
        check(w["observed"].get_label() == "0 … 65535 (100 %)",
              f"observed range: {w['observed'].get_label()}")
        check(w["status"].get_label() == "Full range reached",
              f"status: {w['status'].get_label()}")
        diag.reset()
        check(w["observed"].get_label() == "65535 … 65535 (0 %)",
              f"reset: {w['observed'].get_label()}")
    yield "axis diagnostics shown", diagnostics_shown

    def diagnostics_hide():
        # An assigned axis keeps its role while hidden
        win._set_axis_role("FANATEC Pedals:1", "throttle")
        diag = win.axis_diagnostics
        diag.widgets["FANATEC Pedals:1"]["hide"].emit("clicked")
    yield "axis diagnostics hide", diagnostics_hide
    yield "axis diagnostics hidden", lambda: (
        check(win.axis_roles.get("FANATEC Pedals:1") == "hidden",
              "hidden in the saved roles"),
        check("FANATEC Pedals:1" not in win.axis_diagnostics.widgets,
              "hidden in the diagnostics"),
        check(win.axis_diagnostics.hidden_box.get_visible(),
              "switch to show hidden axes"),
        win.axis_diagnostics.hidden_switch.set_active(True))
    yield "axis diagnostics show hidden", lambda: (
        check("FANATEC Pedals:1" in win.axis_diagnostics.widgets,
              "hidden axis shown on request"),
        win.axis_diagnostics.widgets["FANATEC Pedals:1"]["hide"].emit("clicked"))
    yield "axis diagnostics unhidden", lambda: (
        check(win.axis_roles.get("FANATEC Pedals:1") == "throttle",
              f"role back: {win.axis_roles.get('FANATEC Pedals:1')}"),
        check(config.load_axis_roles().get("FANATEC Pedals:1") == "throttle"
              and not config.load_roles_before_hidden(), "role saved"),
        win._set_axis_role("FANATEC Pedals:1", ""))

    def diagnostics_unplugged():
        for key in [k for k in win.inputs.all_axes if k.startswith("FANATEC Pedals")]:
            win.inputs.all_axes.pop(key)
            win.inputs.axes.pop(key, None)
        win.inputs.devices.remove("FANATEC Pedals")
        win._on_input_gone()
    yield "axis diagnostics unplugged", diagnostics_unplugged
    yield "axis diagnostics after unplug", lambda: (
        check(all(k.startswith("FANATEC Wheel")
                  for k in win.axis_diagnostics.widgets),
              f"pedal cards gone: {sorted(win.axis_diagnostics.widgets)}"))

    # -- health check on the same axes ------------------------------------
    wheel_axis = inputs.Axis("FANATEC Wheel", 0, 0, 65535, 32767)
    gas_axis = inputs.Axis("FANATEC Pedals", 1, 0, 1000, 0)
    brake_axis = inputs.Axis("FANATEC Pedals", 2, 0, 1000, 0)
    spare_axis = inputs.Axis("FANATEC Pedals", 3, 0, 1000, 0)   # no role

    def health_check():
        win.inputs.axes = {a.key: a for a in
                           (gas_axis, brake_axis, spare_axis, wheel_axis)}
        win.inputs.all_axes = dict(win.inputs.axes)
        win.inputs.devices = ["FANATEC Wheel", "FANATEC Pedals"]
        win._set_axis_role(gas_axis.key, "throttle")
        win._set_axis_role(brake_axis.key, "brake")
        win.axis_diagnostics.rebuild()
    yield "health check", health_check

    def health_measured():
        diag = win.axis_diagnostics
        hc = diag.health
        check(win.diagnostics_page.tabs.get_child_by_name("health") is None,
              "no tab of its own: it is part of the axes tab")
        check(hc.summary.get_label().startswith("Health check not finished"),
              f"summary: {hc.summary.get_label()!r}")
        tile = diag.widgets[gas_axis.key]["card"]
        check(not tile.has_css_class("health-ready"), "not ready before pressed")
        hc.measure_button.emit("clicked")
        check(hc.measuring and not hc.measure_button.get_sensitive()
              and hc.status.get_label().startswith("Measuring"),
              f"measuring: {hc.status.get_label()!r}")
        brake_axis.value = 40               # a brake that drags
        hc._sample()
        hc.finish_measuring()
        check(not hc.measuring
              and set(hc.rests) == {gas_axis.key, brake_axis.key, wheel_axis.key}
              and hc.status.get_label() == "Rest values measured",
              f"checked axes measured, not the spare one: {sorted(hc.rests)}")
        brake_axis.value = 0
        for value in (1000, 0):
            gas_axis.update(value)
        brake_axis.update(930)
        wheel_axis.update(0)
        wheel_axis.update(65535)
        wheel_axis.update(36000)            # let go off centre: no matter
        win._update_inputs()
        check(hc.summary.get_label()
              == "Health check: possible faults on 1 of 3 axes"
              and hc.summary.has_css_class("warning"),
              f"summary: {hc.summary.get_label()!r}")
        brake = diag.widgets[brake_axis.key]
        texts = [t for _l, t in brake["shown"]]
        check(brake["card"].has_css_class("health-warning")
              and brake["shown"][0][0] == "warning"
              and any(t.startswith("Reached at most 93 %") for t in texts)
              and any(t.startswith("At 4.0 % when released") for t in texts),
              f"brake orange, warnings first: {brake['shown']}")
        gas = diag.widgets[gas_axis.key]
        check(gas["card"].has_css_class("health-ready")
              and [t for _l, t in gas["shown"]] == [
                  "Ready: full travel reached", "Back at 0 % when released",
                  "Steady at rest"], f"gas green: {gas['shown']}")
        wheel = diag.widgets[wheel_axis.key]
        check(wheel["card"].has_css_class("health-ready")
              and wheel["shown"] == [("ok", "Ready: turned to both ends"),
                                     ("ok", "Steady at rest")],
              f"steering: both ends, still, centre doesn't matter: "
              f"{wheel['shown']}")
        spare = diag.widgets[spare_axis.key]
        check(spare["shown"] is None and not spare["findings"].get_visible()
              and spare["status"].get_visible()
              and not spare["card"].has_css_class("health-ready"),
              "axis without a role is not checked")
        check(not wheel["status"].get_visible()
              and wheel["findings"].get_visible(), "findings instead of status")
        before = gas["card"].get_parent().measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        check(before == brake["card"].get_parent().measure(
            Gtk.Orientation.HORIZONTAL, -1)[1],
            "findings don't change the width of the tiles")
        # The wheel turned while it should be let go
        hc.start_measuring()
        wheel_axis.value = 30000
        hc._sample()
        wheel_axis.value = 36000
        hc._sample()
        hc.finish_measuring()
        win._update_inputs()
        check(wheel["card"].has_css_class("health-warning")
              and wheel["shown"][0][0] == "warning"
              and wheel["shown"][0][1].startswith("Moved by 82° during"),
              f"steering moved while measuring: {wheel['shown']}")
    yield "health check measured", health_measured

    health_report = {}

    def health_in_report():
        d = health_report["d"] = ReportDialog(win, title="Brake", what="Drags")
        parts = d._parts()
        check(d.health_row.get_sensitive() and d.health_row.get_enable_expansion()
              and parts["health"].startswith("Possible faults on 2 of 3 axes")
              and "Brake (FANATEC Pedals, Z): (!) reached at most 93 %"
              in parts["health"],
              f"health check in the report: {parts['health']!r}")
        check("### Health check" in report_module.report_text(**parts),
              "and in the copied text")
        d.health_row.set_enable_expansion(False)
        check(d._parts()["health"] == "", "left out when switched off")
    yield "health check in the report", health_in_report
    yield "health report closed", lambda: health_report["d"].dialog.close()

    def steering_hidden():
        win._set_axis_hidden(wheel_axis.key, True)
        win.axis_diagnostics.hidden_switch.set_active(True)
    yield "steering hidden", steering_hidden

    def steering_hidden_named():
        diag = win.axis_diagnostics
        wheel = diag.widgets[wheel_axis.key]
        check(wheel["title"].get_label() == "Steering",
              f"hidden steering keeps its name: {wheel['title'].get_label()!r}")
        check(wheel["shown"] is None and not wheel["findings"].get_visible()
              and not wheel["card"].has_css_class("health-warning"),
              "hidden steering is out of the health check")
        names = {k: w["title"].get_label() for k, w in diag.widgets.items()}
        check(names[gas_axis.key] == "Throttle" and names[brake_axis.key] == "Brake"
              and names[spare_axis.key] == "Axis RX",
              f"names of the other tiles: {names}")
        win._set_axis_hidden(wheel_axis.key, False)
        diag.hidden_switch.set_active(False)
    yield "steering hidden named", steering_hidden_named

    def health_left():
        diag = win.axis_diagnostics
        hc = diag.health
        hc.start_measuring()
        win.diagnostics_page.tabs.set_visible_child_name("buttons")
        check(not hc.measuring and not hc._timer
              and hc.status.get_label() == "Measurement cancelled",
              "leaving the tab cancels the measurement")
        check(len(hc.rests) == 3, "the rest values from before are kept")
        win.diagnostics_page.tabs.set_visible_child_name("axes")
        brake_axis.update(0)                # let go before the reset
        diag.reset()
        check(not hc.rests and not hc.status.get_visible()
              and hc.summary.get_label().startswith("Health check not finished")
              and not diag.widgets[gas_axis.key]["card"].has_css_class(
                  "health-ready"), f"reset: {hc.summary.get_label()!r}")
        win._set_axis_role(gas_axis.key, "")
        win._set_axis_role(brake_axis.key, "")
        win.inputs.axes, win.inputs.all_axes = {}, {}
        win.inputs.devices = []
        diag.rebuild()
        check(not hc.summary.get_visible() and not hc.measure_button.get_sensitive(),
              "no axes: no summary, nothing to measure")
        win._on_input_gone()
    yield "health check left", health_left

    # -- button diagnostics on the same reader ----------------------------
    def button_diagnostics():
        win.inputs.devices = ["FANATEC Wheel", "FANATEC Pedals"]
        win.inputs.buttons = {}
        for name, code in [("FANATEC Wheel", c) for c in
                           list(range(0x120, 0x130)) + list(range(0x2c0, 0x2e8))
                           ] + [("FANATEC Pedals", 0x120)]:
            b = inputs.Button(name, code)
            win.inputs.buttons[b.key] = b
        win.diagnostics_page.tabs.set_visible_child_name("buttons")
        win.button_diagnostics.rebuild()
    yield "button diagnostics", button_diagnostics

    def buttons_shown():
        diag = win.button_diagnostics
        check(win.diagnostics_page.shown("buttons")
              and not win.diagnostics_page.shown("axes"), "buttons tab shown")
        check(set(diag.widgets) == set(win.inputs.buttons),
              f"a tile per button: {len(diag.widgets)}")
        check(diag.summary.get_label() == "0 of 57 buttons tested",
              f"summary: {diag.summary.get_label()}")
        first = win.inputs.buttons["FANATEC Wheel:key:288"]
        last = win.inputs.buttons["FANATEC Wheel:key:743"]
        first.update(1)
        last.update(1)          # two at once
        win.inputs.last_button = last.key   # as the monitor does on a press
        win._update_inputs()
        check(diag.widgets[first.key].has_css_class("button-held")
              and diag.widgets[last.key].has_css_class("button-held"),
              "both held buttons lit")
        check(diag.last.get_label() == "Last pressed: Button 56 · SDL 55 · "
              "BTN_TRIGGER_HAPPY40 · 743 · pressed 1×",
              f"last: {diag.last.get_label()}")
        check(diag.widgets[last.key].get_label() == "56"
              and "BTN_TRIGGER_HAPPY40" in
              diag.widgets[last.key].get_tooltip_text(),
              "a cell with the number, the name in its tooltip")
        check(diag.held.get_label() == "Held down: Button 1, Button 56",
              f"held: {diag.held.get_label()}")
        first.update(0)
        win._update_inputs()
        w = diag.widgets[first.key]
        check(not w.has_css_class("button-held")
              and w.has_css_class("button-tested"), "released, tested")
        check(diag.summary.get_label() == "2 of 57 buttons tested",
              f"summary: {diag.summary.get_label()}")
        diag.reset()
        check(not w.has_css_class("button-tested")
              and diag.last.get_label() ==
              "Press a button to see its name and code"
              and diag.summary.get_label() == "0 of 57 buttons tested",
              f"reset: {diag.summary.get_label()}")
        check(diag.widgets[last.key].has_css_class("button-held"),
              "held button stays lit after the reset")
    yield "button diagnostics shown", buttons_shown

    def buttons_unplugged():
        for key in [k for k in win.inputs.buttons if k.startswith("FANATEC Pedals")]:
            win.inputs.buttons.pop(key)
        win.inputs.devices.remove("FANATEC Pedals")
        win._on_input_gone()
    yield "button diagnostics unplugged", buttons_unplugged
    yield "button diagnostics after unplug", lambda: (
        check(all(k.startswith("FANATEC Wheel")
                  for k in win.button_diagnostics.widgets),
              f"pedal tiles gone: {len(win.button_diagnostics.widgets)}"),
        win.inputs.buttons.clear(), win.inputs.devices.clear(),
        win.button_diagnostics.rebuild(),
        check(win.button_diagnostics.problem.get_visible()
              and not win.button_diagnostics.widgets,
              "no device: a hint, no tiles"))

    # -- LED diagnostics: a Formula V2 with 9 RGB rev LEDs and 3+3 flags ---
    led_root = scratch / "sysfs" / "leds"
    led_gone = scratch / "sysfs" / "leds-gone"
    led_names = ([f"hid-device:0a:RGB:RPM{n}" for n in range(1, 10)]
                 + [f"hid-device:0a:RGB:{side}FLAG{n}"
                    for side in "LR" for n in range(1, 4)])

    def led_file(name, file="brightness"):
        return (led_root / name / file).read_text().strip()

    def led_diagnostics():
        for name in led_names:
            folder = led_root / name
            folder.mkdir(parents=True, exist_ok=True)
            # as the driver starts them: full brightness, no colour
            for file, value in (("brightness", 255), ("max_brightness", 255),
                                ("multi_index", "red green blue"),
                                ("multi_intensity", "0 0 0")):
                (folder / file).write_text(f"{value}\n")
            (folder / "max_brightness").chmod(0o444)
            (folder / "multi_index").chmod(0o444)
        capabilities.LEDS_GLOB = str(led_root / "*")
        win._check_capabilities()
        check(not win.led_diagnostics.active and not win.led_diagnostics.toggles,
              "LED page idle while another tab is shown")
        win.diagnostics_page.tabs.set_visible_child_name("leds")
    yield "LED diagnostics", led_diagnostics

    def leds_shown():
        diag = win.led_diagnostics
        check(diag.active, "LED page active on its tab")
        check(len(diag.toggles) == 15
              and not any(t.get_active() for t in diag.toggles.values()),
              f"15 LEDs, all dark: {len(diag.toggles)}")
        check(len(diag.color_buttons) == 7, "seven colours")
        check(diag.test_button.get_visible() and diag.off_button.get_visible()
              and not diag.problem.get_visible(), "test and All Off offered")
        first = led_root / led_names[0]
        diag.toggles[str(first)].set_active(True)
        check(led_file(led_names[0], "multi_intensity") == "255 255 255"
              and led_file(led_names[0]) == "255", "LED 1 lit in white")
        diag.color_buttons["red"].set_active(True)
        check(led_file(led_names[0], "multi_intensity") == "255 0 0",
              "lit LED turned red")
        check(led_file(led_names[1], "multi_intensity") == "0 0 0",
              "dark LED stays dark")
        diag.toggles[str(led_root / led_names[12])].set_active(True)
        check(led_file(led_names[12], "multi_intensity") == "255 0 0",
              "right flag 1 lit in red")
        diag.toggles[str(led_root / led_names[12])].set_active(False)
        check(led_file(led_names[12]) == "0", "right flag 1 off")
    yield "LED diagnostics shown", leds_shown

    def led_test_cancelled():
        diag = win.led_diagnostics
        diag.test_button.emit("clicked")
        check(diag.running and not diag.column.get_sensitive()
              and diag.test_button.get_label() == "Stop Test",
              "test running, LEDs locked")
        for _ in range(4):
            diag._step()
        check(led_file(led_names[2]) == "255"
              and led_file(led_names[2], "multi_intensity") == "255 255 255",
              "third LED lit by the test")
        diag.test_button.emit("clicked")
        check(not diag.running and diag.column.get_sensitive()
              and diag.status.get_label() == "Test stopped", "test stopped")
        check(led_file(led_names[0], "multi_intensity") == "255 0 0"
              and led_file(led_names[0]) == "255"
              and led_file(led_names[2], "multi_intensity") == "0 0 0",
              "LEDs set back as before the test")
        check(diag.toggles[str(led_root / led_names[0])].get_active(),
              "LED 1 shown lit again")
    yield "LED test cancelled", led_test_cancelled

    def led_test_finished():
        diag = win.led_diagnostics
        diag.start_test()
        steps_run = 0
        while diag._step() and steps_run < 100:
            steps_run += 1
        check(not diag.running and diag.status.get_label() == "Test finished",
              f"test finished after {steps_run} steps: "
              f"{diag.status.get_label()!r}")
        check(led_file(led_names[0], "multi_intensity") == "255 0 0",
              "LED 1 set back after the test")
        diag.off_button.emit("clicked")
        check(led_file(led_names[0]) == "0"
              and not any(t.get_active() for t in diag.toggles.values()),
              "All Off")
        diag.toggles[str(led_root / led_names[0])].set_active(True)
    yield "LED test finished", led_test_finished

    def led_unplugged():
        diag = win.led_diagnostics
        diag.start_test()
        diag._step()
        led_root.rename(led_gone)           # wheelbase unplugged
        diag._step()                        # writing fails: looks again
        check(not diag.running and not diag.toggles
              and diag.problem.get_visible()
              and diag.problem.get_label().startswith("No LEDs found"),
              f"test stopped, no LEDs: {diag.problem.get_label()!r}")
        check(not diag.test_button.get_visible()
              and not diag.off_button.get_visible(), "no controls without LEDs")
        led_gone.rename(led_root)
        win._check_capabilities()
        check(len(diag.toggles) == 15, "LEDs back once plugged in")
        check(not diag.problem.get_visible() and not diag.status.get_visible(),
              f"no message left once back: {diag.status.get_label()!r}")
    yield "LED diagnostics unplugged", led_unplugged

    def led_read_only():
        if os.geteuid() == 0:
            return                          # root may write anyway
        diag = win.led_diagnostics
        for name in led_names:
            (led_root / name / "brightness").chmod(0o444)
        win._check_capabilities()
        check(not any(t.get_sensitive() for t in diag.toggles.values())
              and not diag.test_button.get_sensitive()
              and "No permission" in diag.problem.get_label(),
              f"read only: {diag.problem.get_label()!r}")
        for name in led_names:
            (led_root / name / "brightness").chmod(0o644)
        win._check_capabilities()
        check(all(t.get_sensitive() for t in diag.toggles.values()),
              "usable again")
    yield "LED diagnostics read only", led_read_only

    def leds_left_running():
        diag = win.led_diagnostics
        diag.start_test()
        diag._step()
        diag._step()
        win.diagnostics_page.tabs.set_visible_child_name("axes")
        check(not diag.active and not diag.running and not diag._timer,
              "leaving the tab stops the test")
        check(all(led_file(n, "multi_intensity") == "0 0 0"
                  and led_file(n) == "255" for n in led_names),
              "LEDs set back as they were before the tab was shown")
        win.diagnostics_page.tabs.set_visible_child_name("leds")
        diag.toggles[str(led_root / led_names[0])].set_active(True)
        win._select_page("tuning")          # another view
        check(not diag.active and led_file(n := led_names[0], "multi_intensity")
              == "0 0 0", f"LED {n} set back when the view is left")
        win.diagnostics_page.tabs.set_visible_child_name("leds")
        check(not diag.active, "the tab alone does not wake it up")
    yield "LED diagnostics left", leds_left_running

    def leds_closed():
        capabilities.LEDS_GLOB = str(scratch / "sysfs" / "none" / "*")
        win._check_capabilities()
    yield "LED diagnostics closed", leds_closed

    for page in ("general", "wheelbase", "games", "data"):
        yield f"prefs {page}", lambda p=page: win._show_preferences(p)

    def language_with_prefs_open():
        win._show_preferences("wheelbase")
        win._set_language("de")
    yield "German with prefs open", language_with_prefs_open
    yield "prefs survive rebuild", lambda: (
        check(win._prefs_open(), "prefs still open after language change"),
        check(win.prefs.get_visible_page_name() == "wheelbase",
              f"prefs page kept: {win.prefs.get_visible_page_name()}"))

    # Another page chosen right before the language changes: replacing the
    # pages then made Libadwaita crash now and then.
    for i in range(16):
        yield f"page and language {i}", lambda i=i: (
            win._show_preferences(("general", "wheelbase", "games", "data")[i % 4]),
            win._set_language("en" if i % 2 else "de"))
    yield "prefs after many changes", lambda: check(
        win.prefs.get_visible_page_name() == "data" and win._prefs_open(),
        f"prefs page kept: {win.prefs.get_visible_page_name()}")

    def toast_in_prefs():
        before = win._toast
        win._notify("Shown in the preferences")
        check(win._toast is before, "message goes to the open preferences")
    yield "message while prefs open", toast_in_prefs
    yield "close prefs", lambda: (win.prefs.close(), win._set_language("en"))

    def toast_in_window():
        check(not win._prefs_open(), "prefs closed")
        win._notify("Shown in the window")
        check(win._toast is not None, "message goes to the main window")
    yield "message in window", toast_in_window

    # -- report dialog, alone and over the preferences ----------------------
    report = {}

    def open_report():
        report["d"] = ReportDialog(win, title="Oops", what="Body")
    yield "report", open_report
    yield "report shown", lambda: (
        check(win.get_visible_dialog() is report["d"].dialog, "report is a dialog"),
        check(not report["d"].health_row.get_sensitive()
              and report["d"]._parts()["health"] == ""
              and report["d"].health_row.get_subtitle().startswith("Not measured"),
              "nothing measured: no health check, a hint"),
        report["d"]._copy("copied"), report["d"].dialog.close())

    def report_over_prefs():
        win._show_preferences("data")
        report["d"] = ReportDialog(win)
    yield "report over prefs", report_over_prefs
    yield "report on top", lambda: (
        check(win.get_visible_dialog() is report["d"].dialog, "report over prefs"),
        report["d"].dialog.close())
    yield "prefs again", lambda: (
        check(win.get_visible_dialog() is win.prefs, "prefs back after report"))

    # -- SteamGridDB key: counts without an apply button --------------------
    def key_entry():
        return win.games_page.key_entry
    key = cover_search.KEY_SETTING
    yield "key typed, prefs closed", lambda: (
        win._show_preferences("games"), key_entry().row.set_text("good-1"),
        win.prefs.close())
    yield "key saved on close", lambda: check(config.get_setting(key) == "good-1",
                                              "key saved when closing")
    yield "refused key", lambda: (win._show_preferences("games"),
                                  key_entry().row.set_text("bad"))
    yield "wait for key check", lambda: None
    yield "wait for key check", lambda: None
    yield "refused key marked", lambda: (
        check(config.get_setting(key) == "bad", "key saved after typing stops"),
        check(key_entry().row.has_css_class("error"), "refused key marked red"),
        key_entry().row.set_text(""), key_entry().row.emit("entry-activated"),
        check(config.get_setting(key) is None, "key removed with Enter"),
        win.prefs.close())

    cover = {}

    def cover_search_without_key():
        cover["c"] = cover_search.CoverSearch(win.games_page, {"name": "Game"})
    yield "cover search", cover_search_without_key
    yield "cover key page", lambda: (
        check(win.get_visible_dialog() is cover["c"].dialog, "cover search is a dialog"),
        check(cover["c"].nav.get_visible_page().get_tag() == "key", "key page shown"),
        cover["c"].key_row.row.set_text("good-2"))
    yield "wait for key check", lambda: None
    yield "wait for key check", lambda: None
    yield "cover search goes on", lambda: (
        check(config.get_setting(key) == "good-2", "cover search saved the key"),
        check(cover["c"].nav.get_visible_page().get_tag() != "key", "search shown"),
        check(key_entry().row.get_text() == "good-2", "prefs row shows the key"),
        cover["c"].dialog.close())

    # -- after an update: what's new, once, also after the background ------
    newest = ET.parse(releases.METAINFO).getroot().find("releases/release")
    newest, older = newest.get("version"), "1.0.0"

    def news_shown():
        d = win.get_visible_dialog()
        return d if d is not None and d.get_title() == "What's New" else None

    def news_lines(d):
        return [w.get_label() for w in walk(d) if isinstance(w, Gtk.Label)]

    def updated():
        session_log.version = lambda: f"v{newest}"
        config.set_setting("last_version", older)
        win._announce_update()
        d = news_shown()
        check(d is not None, "what's new shown after an update")
        lines = news_lines(d) if d else []
        check(f"Understeer {newest}" in lines, f"newest version listed: {lines[:3]}")
        listed = [w.get_label() for w in walk(d) if isinstance(w, Gtk.Label)
                  and "title-2" in w.get_css_classes()] if d else []
        check(len(listed) == len(releases.all_versions()), f"whole history: {listed}")
        badges = [w for w in walk(d) if isinstance(w, Gtk.Label)
                  and "new-badge" in w.get_css_classes()] if d else []
        check(len(badges) == len(releases.versions_since(older, newest)),
              f"versions since {older} marked new: {len(badges)}")
        check(config.get_setting("last_version") == newest, "new version remembered")
        width = d.get_content_width() if d else 0
        check(width >= 560, f"big dialog: {width}")
        close_dialogs(win)
    yield "what's new after an update", updated

    def not_again():
        win._announce_update()
        check(news_shown() is None, "what's new only once")
    yield "what's new once", not_again

    def hidden_update():
        config.set_setting("last_version", older)
        win._in_background = True               # started in the background
        try:
            win._announce_update()
            check(news_shown() is None, "not shown while hidden")
            check(config.get_setting("last_version") == older,
                  "not seen yet while hidden")
        finally:
            win._in_background = False
    yield "update while hidden", hidden_update

    def shown_when_opened():
        win.show_again()
    yield "window opened", shown_when_opened
    yield "what's new when opened", lambda: (
        check(news_shown() is not None, "what's new shown once the window opens"),
        check(config.get_setting("last_version") == newest, "remembered then"),
        close_dialogs(win))

    def same_size(d):
        return (d.get_content_width(), d.get_content_height()) == win._dialog_size()

    def from_menu():
        win.activate_action("win.whats-new", None)
        d = news_shown()
        lines = news_lines(d) if d else []
        check(lines[:1] == [f"Understeer {newest}"], f"menu starts with this version: {lines[:1]}")
        check(not [w for w in walk(d) if isinstance(w, Gtk.Label)
                   and "new-badge" in w.get_css_classes()], "nothing marked new")
        close_dialogs(win)
        check(d is not None and same_size(d), "what's new as big as the others")
        win._show_about()
    yield "what's new from the menu", from_menu
    yield "about", lambda: (
        check(isinstance(win.get_visible_dialog(), Adw.AboutDialog), "About shown"),
        check(same_size(win.get_visible_dialog()), "About as big as the others"),
        check(not win.get_visible_dialog().get_release_notes(),
              "no notes in About, What's New has them"),
        check(win.get_visible_dialog().emit(
            "activate-link", win.get_visible_dialog().get_issue_url()) is True,
            "Report an Issue handled by Understeer"))
    yield "report from About", lambda: (
        check(win.get_visible_dialog() is not None and
              win.get_visible_dialog().get_title() == "Report a Problem",
              "report window instead of GitHub"),
        win.get_visible_dialog().close())
    yield "back in About", lambda: (
        check(isinstance(win.get_visible_dialog(), Adw.AboutDialog),
              "closing the report window goes back to About"),
        close_dialogs(win))

    # -- new versions on GitHub (only the AppImage looks) --------------------
    fetched, restarted, downloads = [], [], []
    image = scratch / "Understeer.AppImage"
    on_github = {"version": "99.0.0"}      # what GitHub answers now
    # What the format check of updates reads: ELF, "AI\x02" at byte 8
    APPIMAGE_HEAD = b"\x7fELF\x02\x01\x01\x00AI\x02"
    OLD_IMAGE, NEW_IMAGE = APPIMAGE_HEAD + b"old AppImage", APPIMAGE_HEAD + b"new AppImage"

    def release(version):
        """GitHub's answer for a stable release with its AppImage."""
        import platform
        name = f"Understeer-{version}-{platform.machine()}.AppImage"
        return {"version": version, "url": f"{updates.RELEASES_URL}/tag/v{version}",
                "asset": {"version": version, "name": name,
                          "url": f"{updates.DOWNLOAD_URL}v{version}/{name}",
                          "sha256": "0" * 64, "size": 12}}

    def fake_download(asset, appimage, **_kw):
        downloads.append(asset)
        new = scratch / "downloaded.AppImage"
        new.write_bytes(NEW_IMAGE)
        new.chmod(0o755)
        st = new.stat()
        return updates.Downloaded(str(new), st.st_dev, st.st_ino,
                                  updates._target(appimage))

    def ask_update_check():
        check(not win.update_banner.get_revealed(), "no update banner from git")
        image.write_bytes(OLD_IMAGE)
        os.environ["APPIMAGE"] = str(image)
        updates.fetch_latest = lambda: fetched.append(1) or release(on_github["version"])
        updates.download = fake_download
        win._start_update_check()
        d = win.get_visible_dialog()
        check(isinstance(d, Adw.AlertDialog)
              and d.get_heading() == "Look for New Versions?", "asked once")
        check(not fetched, "nothing fetched before agreeing")
        if isinstance(d, Adw.AlertDialog):
            d.emit("response", "yes")
            d.force_close()
    yield "look for new versions?", ask_update_check
    yield "new version shown", lambda: (
        check(fetched == [1], "fetched once"),
        check(win.update_banner.get_revealed() and
              "99.0.0" in win.update_banner.get_title(),
              f"update banner: {win.update_banner.get_title()!r}"),
        win._start_update_check(),
        check(fetched == [1] and win.get_visible_dialog() is None,
              "not asked or fetched again within the hour"),
        check(win.update_banner.get_button_label() == "Update Now",
              f"can update itself: {win.update_banner.get_button_label()!r}"),
        check(set(config.get_setting("update_latest")) == {"version", "url", "has_asset"},
              f"only shown data kept: {config.get_setting('update_latest')!r}"))

    def update_done():
        return win._update_state != "updating"

    def update_without_github():
        """GitHub is asked again before downloading: no answer, nothing
        downloaded, the update can be tried again."""
        def offline():
            raise updates.Error("offline (test)", updates.UNREACHABLE)
        updates.fetch_latest = offline
        win.update_banner.emit("button-clicked")
        check(settle(update_done), "the failed update ends")
        d = win.get_visible_dialog()
        check(isinstance(d, Adw.AlertDialog) and d.get_heading() == "Update Failed",
              f"told: {d.get_heading() if isinstance(d, Adw.AlertDialog) else d!r}")
        check(downloads == [] and image.read_bytes() == OLD_IMAGE,
              "nothing downloaded without a fresh answer")
        check(win._update_state is None
              and win.update_banner.get_button_label() == "Update Now",
              "can be tried again")
        close_dialogs(win)
        updates.fetch_latest = lambda: fetched.append(1) or release(on_github["version"])
    yield "update without GitHub", update_without_github

    def update_to_a_changed_version():
        """Another version is newest by now: not installed in its place,
        shown, and asked for with another click."""
        on_github["version"] = "99.1.0"
        win.update_banner.emit("button-clicked")
        check(settle(update_done), "the update ends")
        d = win.get_visible_dialog()
        check(isinstance(d, Adw.AlertDialog)
              and d.get_heading() == "Another Version Available",
              f"told: {d.get_heading() if isinstance(d, Adw.AlertDialog) else d!r}")
        check(downloads == [] and image.read_bytes() == OLD_IMAGE,
              "nothing downloaded for another version")
        check("99.1.0" in win.update_banner.get_title(),
              f"the new version shown: {win.update_banner.get_title()!r}")
        close_dialogs(win)
        # A late answer of an older look doesn't bring back what it found
        win._update_found(release("99.0.0"), None, seq=0)
        check(config.get_setting("update_latest")["version"] == "99.1.0",
              "a late older answer is dropped")
    yield "update to a changed version", update_to_a_changed_version

    def update_switched_off_meanwhile():
        """Switching off looking for new versions while GitHub is asked
        stops the update before anything is downloaded."""
        asked, go_on = threading.Event(), threading.Event()

        def slow():
            asked.set()
            go_on.wait(SETTLE_S)
            return release(on_github["version"])
        updates.fetch_latest = slow
        win.update_banner.emit("button-clicked")
        check(asked.wait(SETTLE_S), "GitHub asked again")
        win.set_update_check(False)
        go_on.set()
        check(settle(update_done), "the update ends")
        check(downloads == [] and image.read_bytes() == OLD_IMAGE,
              "nothing downloaded once switched off")
        check(win._update_state is None and not win.update_banner.get_revealed(),
              "no banner while switched off")
        check(win._toast_text.get_label()
              == "Update stopped: looking for new versions was switched off",
              f"told: {win._toast_text.get_label()!r}")
        updates.fetch_latest = lambda: fetched.append(1) or release(on_github["version"])
        win.set_update_check(True)
        check(settle(lambda: win.update_banner.get_revealed()), "banner back")
    yield "update switched off meanwhile", update_switched_off_meanwhile

    def update_timed_out():
        """A download that took too long: told why, nothing installed, no
        restart offered, and the update can be tried again."""
        def too_slow(asset, appimage, **_kw):
            downloads.append(asset)
            raise updates.Error("the download took too long", updates.TIMEOUT)
        updates.download = too_slow
        try:
            win.update_banner.emit("button-clicked")
            check(settle(update_done), "the update ends")
            d = win.get_visible_dialog()
            body = d.get_body() if isinstance(d, Adw.AlertDialog) else ""
            check(isinstance(d, Adw.AlertDialog) and d.get_heading() == "Update Failed"
                  and "the download took too long" in body,
                  f"told: {d.get_heading() if isinstance(d, Adw.AlertDialog) else d!r}")
            check(image.read_bytes() == OLD_IMAGE, "nothing installed")
            check(win._update_state is None
                  and win.update_banner.get_button_label() == "Update Now",
                  f"no restart, can be tried again: "
                  f"{win.update_banner.get_button_label()!r}")
            close_dialogs(win)
        finally:
            updates.download = fake_download
            downloads.clear()
    yield "update timed out", update_timed_out

    def update_in_an_unsafe_folder():
        """In a folder others may write to, Understeer doesn't update
        itself: Download is offered, it opens the release page, nothing
        is downloaded or installed."""
        shared = scratch / "shared"
        shared.mkdir(exist_ok=True)
        unsafe = shared / "Understeer.AppImage"
        unsafe.write_bytes(OLD_IMAGE)
        shared.chmod(0o777)
        opened = []
        launch, Gtk.UriLauncher.launch = Gtk.UriLauncher.launch, \
            lambda launcher, *a, **k: opened.append(launcher.get_uri())
        os.environ["APPIMAGE"] = str(unsafe)
        try:
            win._show_update_banner()
            check(win.update_banner.get_button_label() == "Download",
                  f"Download offered: {win.update_banner.get_button_label()!r}")
            win.update_banner.emit("button-clicked")
            check(opened == [updates.RELEASES_URL + "/tag/v" + on_github["version"]],
                  f"the release page opened: {opened!r}")
            check(getattr(win, "_update_state", None) is None and downloads == []
                  and unsafe.read_bytes() == OLD_IMAGE,
                  "no update of itself tried")
        finally:
            Gtk.UriLauncher.launch = launch
            os.environ["APPIMAGE"] = str(image)
            shared.chmod(0o700)
            win._show_update_banner()
        check(win.update_banner.get_button_label() == "Update Now",
              f"back in the safe folder: {win.update_banner.get_button_label()!r}")
    yield "update in an unsafe folder", update_in_an_unsafe_folder

    def update_itself():
        win.update_banner.emit("button-clicked")
        check("Updating" in win.update_banner.get_title(), "updating shown")
        win.update_banner.emit("button-clicked")        # clicked twice
        win._on_update_button()
    yield "update itself", update_itself

    def update_installed():
        check(settle(update_done), "the update ends")
        check(len(downloads) == 1 and downloads[0] == release("99.1.0")["asset"],
              f"one download, of the fresh answer: {downloads!r}")
        check(image.read_bytes() == NEW_IMAGE, "AppImage replaced")
        check(os.access(image, os.X_OK), "new AppImage can run")
        check(win.update_banner.get_button_label() == "Restart",
              f"restart offered: {win.update_banner.get_title()!r}")
        updates.restart = restarted.append
        quits.clear()
        application._quit_now = lambda: quits.append(True)   # stay running
        win.update_banner.emit("button-clicked")
        check(restarted == [str(image)] and quits, "restarted after quitting")
        del application._quit_now
        win._update_state = None
    yield "update installed", update_installed

    # -- test versions: only when asked for, once per release ----------------
    # A stable version is invited once per release; the metainfo's newest
    # version may be a beta, so the version is set here, not taken from it.
    beta_fetched, beta_pages = [], []
    beta_answer = {"result": None, "version": session_log.version}
    STABLE, BETA = "2.3.3", "2.4.0-beta.2"      # both with release notes

    def fake_fetch_beta(current):
        beta_fetched.append(current)
        if isinstance(beta_answer["result"], Exception):
            raise beta_answer["result"]
        return beta_answer["result"]

    def beta(version):
        return {"version": version, "url": updates.RELEASES_URL + "/tag/v" + version}

    def beta_dialog():
        d = win.get_visible_dialog()
        return d if isinstance(d, Adw.AlertDialog) and \
            d.get_heading() == "Test Version Available" else None

    def answer_beta(response):
        d = beta_dialog()
        if d is not None:
            d.emit("response", response)
            d.force_close()
        return d

    def beta_off_by_default():
        check(releases.has_notes(STABLE) and releases.has_notes(BETA),
              "versions that look for updates")
        session_log.version = lambda: f"v{STABLE}"
        beta_answer["fetch"], updates.fetch_beta = updates.fetch_beta, fake_fetch_beta
        beta_answer["launch"] = Gtk.UriLauncher.launch
        Gtk.UriLauncher.launch = lambda launcher, *a, **k: \
            beta_pages.append(launcher.get_uri())
        check(config.get_setting("beta_notify") is None, "off by default")
        config.set_setting("update_checked", None)
        win._start_update_check()
        check(not beta_fetched, "no beta looked for without asking for it")
        win._show_preferences("general")
        row = find_row(win.prefs, "Notify About Test Versions")
        check(row is not None and row.get_sensitive() and not row.get_active(),
              "beta preference there, off, can be switched on")
        beta_answer["result"] = beta("99.1.0-beta.1")
        if row is not None:
            row.set_active(True)        # the user switches it on
        check(config.get_setting("beta_notify") is True, "switched on")
    yield "beta off by default", beta_off_by_default

    def beta_waits():
        check(len(beta_fetched) == 1,
              f"looked once for a beta: {beta_fetched}")
        check(config.get_setting("beta_latest") == beta("99.1.0-beta.1"),
              "beta kept")
        check(beta_dialog() is None, "not asked over the preferences")
        win.prefs.close()
        close_dialogs(win)
        win._offer_beta()
        check(win.update_banner.get_revealed() and beta_dialog() is None,
              "a stable update comes first")
        config.set_setting("update_latest", {"version": "99.9.0-beta.1",
                                             "url": updates.RELEASES_URL})
        win._show_update_banner()
        check(not win.update_banner.get_revealed(),
              "a beta never reaches the stable banner")
        config.set_setting("update_latest", None)
        win._show_update_banner()
        win._in_background = True
        win._offer_beta()
        win._in_background = False
        check(beta_dialog() is None and config.get_setting("beta_handled") is None,
              "not asked in the background, and not counted as asked")
        win._offer_beta()
        d = beta_dialog()
        check(d is not None and "99.1.0-beta.1" in d.get_body()
              and "test version of the next release" in d.get_body(),
              "invited to the beta of the next release")
        check(answer_beta("later") is not None
              and config.get_setting("beta_handled") == "99.1.0"
              and config.get_setting("beta_notified") == "99.1.0-beta.1",
              "Not Now counts as asked")
        check(not beta_pages, "no page opened")
    yield "beta asked about once", beta_waits

    def beta_once_per_release():
        config.set_setting("beta_latest", beta("99.1.0-beta.2"))
        win._offer_beta()
        check(beta_dialog() is None, "beta.2 of the same release not asked about")
        win._look_for_beta()
        win._start_update_check()
        check(len(beta_fetched) == 1, "no second look within the day")
        config.set_setting("beta_latest", beta("99.2.0-beta.1"))
        win._offer_beta()
        d = beta_dialog()
        check(d is not None, "a newer release is asked about")
        if d is not None:
            d.close()                   # like Escape
        check(beta_dialog() is None
              and config.get_setting("beta_handled") == "99.2.0",
              "closing counts as asked")
        config.set_setting("beta_latest", beta("99.3.0-beta.1"))
        win._offer_beta()
        answer_beta("view")
        check(beta_pages == [updates.RELEASES_URL + "/tag/v99.3.0-beta.1"],
              f"only the beta's page opened: {beta_pages}")
        check(config.get_setting("beta_handled") == "99.3.0",
              "View on GitHub counts as asked")
        check(image.read_bytes() == NEW_IMAGE, "nothing downloaded")
    yield "beta once per release", beta_once_per_release

    # -- answers that come late, switching off meanwhile, no doubles --------
    gate = threading.Event()

    def slow_fetch(current):
        beta_fetched.append(current)
        gate.wait(5)                    # the answer comes when the test says
        return beta("99.6.0-beta.1")

    def look_again():
        """As if a day had passed: in the settings and in this session."""
        config.set_setting("beta_checked", None)
        win._beta_looked = None

    def switched_off_while_asking():
        updates.fetch_beta = slow_fetch
        config.set_setting("beta_latest", None)
        look_again()
        before = len(beta_fetched)
        win._look_for_beta()
        look_again()
        win._look_for_beta()            # the first one is still asking
        check(win._beta_looking, "asking GitHub")
        win.set_beta_notify(False)
        win.set_beta_notify(True)       # quickly off and on
        win.set_beta_notify(False)
        gate.set()
        beta_answer["before"] = before
    yield "beta switched off while asking", switched_off_while_asking
    yield "late answer after switching off", lambda: (
        check(len(beta_fetched) == beta_answer["before"] + 1,
              f"one request only: {beta_fetched[beta_answer['before']:]}"),
        check(not win._beta_looking, "done asking"),
        check(beta_dialog() is None, "late answer asks nothing"),
        check(config.get_setting("beta_latest") is None, "late answer not kept"))

    def stable_off_while_asking():
        gate.clear()
        look_again()
        win.set_beta_notify(True)       # looks, as a day "passed"
        check(win._beta_looking, "asking GitHub again")
        win.set_update_check(False)
        gate.set()
    yield "versions switched off while asking", stable_off_while_asking

    def late_answer_without_versions():
        check(beta_dialog() is None and config.get_setting("beta_latest") is None,
              "nothing asked or kept without looking for versions")
        config.set_setting("update_check", True)    # back on, without a look
        win._refresh_update_row()
        look_again()
        win._look_for_beta()
    yield "late answer without versions", late_answer_without_versions

    def one_question_only():
        d = beta_dialog()
        check(d is not None and "99.6.0-beta.1" in d.get_body(),
              "asked once the answer came")
        win._beta_found(beta("99.6.0-beta.1"), None)    # a late double
        win._beta_found(beta("99.6.0-beta.2"), None)
        win._offer_beta()
        check(beta_dialog() is d, "no second question over the first")
        win.set_beta_notify(False)
        check(beta_dialog() is None, "question gone when switched off")
        check(config.get_setting("beta_handled") == "99.3.0",
              "not counted as answered")
        win.set_beta_notify(True)       # within the day: no new request
        check(len(beta_fetched) == beta_answer["before"] + 3,
              "no request when switched on again within the day")
        d = beta_dialog()
        check(d is not None, "the kept beta is asked about again")
        answer_beta("later")
        check(config.get_setting("beta_handled") == "99.6.0", "answered")
        win._beta_found(beta("99.6.0-beta.3"), None)
        check(beta_dialog() is None, "not asked again for the same release")
        win._beta_looked = None         # as after a restart
        win._look_for_beta()
        check(len(beta_fetched) == beta_answer["before"] + 3,
              "no request after a restart within the day")
        updates.fetch_beta = fake_fetch_beta
        beta_answer.pop("before")
    yield "one question only", one_question_only

    def beta_offline():
        beta_answer["result"] = updates.Error("no network")
        config.set_setting("beta_checked", None)
        win._beta_looked = None
        win._look_for_beta()
    yield "beta offline", beta_offline
    yield "beta offline handled", lambda: (
        check(len(beta_fetched) == 5, "looked again after a day"),
        check(beta_dialog() is None, "nothing shown when offline"),
        check(updates.due(config.get_setting("beta_checked"),
                          every=updates.BETA_CHECK_EVERY) is False,
              "no new look right after a failure"))

    def beta_switched_off():
        win._show_preferences("general")
        find_row(win.prefs, "Notify About Test Versions").set_active(False)
        check(config.get_setting("beta_notify") is False, "switched off")
        win.prefs.close()
        close_dialogs(win)
        config.set_setting("beta_checked", None)
        win._beta_looked = None
        config.set_setting("beta_latest", beta("99.4.0-beta.1"))
        win._look_for_beta()
        win._offer_beta()
        check(len(beta_fetched) == 5 and beta_dialog() is None,
              "neither looked nor asked when off")
        beta_answer["result"] = None
        config.set_setting("beta_latest", None)
        win.set_beta_notify(True)       # on again, for the next step
    yield "beta switched off", beta_switched_off
    yield "beta switched on again", lambda: (
        check(len(beta_fetched) == 6, "looked when switched on again"),
        check(config.get_setting("beta_latest") is None, "no beta now"),
        check(beta_dialog() is None, "nothing to ask"),
        close_dialogs(win),
        config.set_setting("beta_checked", None))

    # -- running a test version: told once about each newer one --------------
    def offer(version):
        config.set_setting("beta_latest", beta(version))
        win._offer_beta()
        return beta_dialog()

    def beta_user_same_release():
        session_log.version = lambda: f"v{BETA}"
        # a tester's own history: only what they were told as a beta user
        config.set_setting("beta_notified", None)
        win._beta_notified = None
        check(config.get_setting("beta_handled") == "99.6.0",
              "the stable invitations stay as they were")
        check(offer("2.4.0-beta.2") is None, "not told about the running beta")
        check(offer("2.4.0-beta.1") is None, "not told about an older beta")
        d = offer("2.4.0-beta.3")
        check(d is not None and "2.4.0-beta.3" in d.get_body()
              and "newer test version" in d.get_body(),
              "told about a newer beta of the same release")
        answer_beta("later")
        check(config.get_setting("beta_notified") == "2.4.0-beta.3",
              "Not Now keeps the beta told about")
        check(config.get_setting("beta_handled") == "99.6.0",
              "the newest release asked about doesn't go back")
        check(offer("2.4.0-beta.3") is None, "not told twice")
        win._beta_notified = win._beta_handled = None       # as after a restart
        check(offer("2.4.0-beta.3") is None, "not told again after a restart")
        before = list(beta_pages)
        d = offer("2.4.0-beta.10")
        check(d is not None and "2.4.0-beta.10" in d.get_body(),
              "beta.10 is newer than beta.3")
        answer_beta("view")
        check(beta_pages[len(before):]
              == [updates.RELEASES_URL + "/tag/v2.4.0-beta.10"],
              f"only the beta's own page opened: {beta_pages[len(before):]}")
        check(offer("2.4.0-beta.9") is None, "beta.9 is older than beta.10")
        check(image.read_bytes() == NEW_IMAGE, "nothing downloaded")
    yield "beta user: newer beta of the same release", beta_user_same_release

    def beta_user_saving_fails():
        save = config.set_setting
        config.set_setting = lambda key, value: None if key in (
            "beta_handled", "beta_notified") else save(key, value)
        try:
            d = offer("2.4.0-beta.11")
            check(d is not None, "told about beta.11")
            if d is not None:
                d.close()                   # like Escape
            check(config.get_setting("beta_notified") == "2.4.0-beta.10",
                  "not saved")
            check(win._beta_notified == "2.4.0-beta.11", "kept in this session")
            check(offer("2.4.0-beta.11") is None,
                  "not told twice although saving failed")
        finally:
            config.set_setting = save
    yield "beta user: saving fails", beta_user_saving_fails

    def beta_user_stable_first():
        config.set_setting("update_latest", {
            "version": "2.4.0", "url": updates.RELEASES_URL + "/tag/v2.4.0"})
        win._show_update_banner()
        check(offer("2.5.0-beta.1") is None and win.update_banner.get_revealed(),
              "the stable 2.4.0 comes first")
        config.set_setting("update_latest", None)
        win._show_update_banner()
        win._in_background = True
        check(offer("2.5.0-beta.1") is None, "not told in the background")
        win._in_background = False
        check(config.get_setting("beta_notified") == "2.4.0-beta.10"
              and win._beta_notified == "2.4.0-beta.11",
              "nothing counted as told meanwhile")
        d = offer("2.5.0-beta.1")
        check(d is not None, "told about a newer release")
        if d is not None:
            d.close()
        check(config.get_setting("beta_notified") == "2.5.0-beta.1"
              and config.get_setting("beta_handled") == "99.6.0",
              "closing counts as told")
    yield "beta user: stable first, then a newer release", beta_user_stable_first

    def beta_user_late_answers():
        old = offer("2.5.0-beta.2")
        check(old is not None, "told about beta.2")
        win._withdraw_beta()                # e.g. switched off
        check(beta_dialog() is None, "question withdrawn")
        old.emit("response", "view")        # a late answer of it
        check(config.get_setting("beta_notified") == "2.5.0-beta.1",
              "a withdrawn question counts nothing")
        new = offer("2.5.0-beta.2")
        check(new is not None and new is not old, "asked again")
        old.emit("response", "later")       # the replaced one answers late
        check(beta_dialog() is new
              and config.get_setting("beta_notified") == "2.5.0-beta.1",
              "a replaced question counts nothing")
        pages = len(beta_pages)
        config.set_setting("beta_notify", False)    # off, without withdrawing
        new.emit("response", "view")
        new.force_close()
        check(len(beta_pages) == pages
              and config.get_setting("beta_notified") == "2.5.0-beta.1",
              "an answer after switching off counts nothing")
        config.set_setting("beta_notify", True)
        answer_beta("later")
        check(offer("2.5.0-beta.2") is not None, "still to be told")
        answer_beta("later")
        check(config.get_setting("beta_notified") == "2.5.0-beta.2", "told")
    yield "beta user: late answers", beta_user_late_answers

    def stable(version):
        return {"version": version, "url": updates.RELEASES_URL + "/tag/v" + version}

    def told():
        return (config.get_setting("beta_handled"),
                config.get_setting("beta_notified"),
                win._beta_handled, win._beta_notified)

    def beta_user_stable_while_asking():
        before, pages = told(), len(beta_pages)
        d = offer("2.5.0-beta.3")
        check(d is not None, "told about beta.3")
        win._update_found(stable("2.4.0"), None)    # found while it is open
        check(beta_dialog() is None, "the stable update withdraws the question")
        check(win.update_banner.get_revealed()
              and "2.4.0" in win.update_banner.get_title(),
              "the stable update is shown")
        if d is not None:
            d.emit("response", "view")              # late answers of it
            d.emit("response", "later")
        check(len(beta_pages) == pages, "a late View on GitHub opens nothing")
        check(told() == before, "late answers count nothing")
        win._offer_beta()
        check(beta_dialog() is None, "not asked while the stable update is there")
        config.set_setting("update_latest", None)
        win._show_update_banner()

        d = offer("2.5.0-beta.3")
        check(d is not None, "asked again without a stable update")
        config.set_setting("update_latest", stable("2.4.0"))   # banner not yet
        if d is not None:
            d.emit("response", "view")
            d.force_close()
        check(len(beta_pages) == pages and told() == before,
              "an answer doesn't get past a stable update")
        config.set_setting("update_latest", None)
        win._show_update_banner()

        d = offer("2.5.0-beta.3")
        win._update_found(stable("2.3.3"), None)    # older than the running beta
        check(d is not None and beta_dialog() is d
              and not win.update_banner.get_revealed(),
              "an older stable release withdraws nothing")
        win._update_found(stable("2.4.0-beta.9"), None)     # no stable version
        check(beta_dialog() is d, "a beta as stable update withdraws nothing")
        answer_beta("later")
        check(config.get_setting("beta_notified") == "2.5.0-beta.3"
              and config.get_setting("beta_handled") == before[0],
              "answered as usual")
        check(offer("2.5.0-beta.3") is None, "not asked twice")
        config.set_setting("update_latest", None)
        config.set_setting("beta_latest", None)
        win._show_update_banner()
        close_dialogs(win)
        session_log.version = beta_answer["version"]
    yield "beta user: stable update while asking", beta_user_stable_while_asking

    def update_check_off():
        win._show_preferences("general")
        row = find_row(win.prefs, "Look for New Versions")
        check(row is not None and row.get_sensitive() and row.get_active(),
              "preference on after agreeing")
        row.set_active(False)
        check(config.get_setting("update_check") is False, "switched off")
        check(not win.update_banner.get_revealed(), "banner gone when off")
        beta_row = find_row(win.prefs, "Notify About Test Versions")
        check(beta_row is not None and not beta_row.get_sensitive()
              and not beta_row.get_active(), "beta preference off with it")
        check(config.get_setting("beta_notify") is True,
              "the beta choice itself is kept")
        config.set_setting("beta_latest", beta("99.5.0-beta.1"))
        win._look_for_beta()
        win.prefs.close()
        win._offer_beta()
        check(len(beta_fetched) == 6 and beta_dialog() is None,
              "no beta looked for or asked about without looking for versions")
        updates.fetch_beta = beta_answer.pop("fetch")
        close_dialogs(win)
        Gtk.UriLauncher.launch = beta_answer.pop("launch")
        del os.environ["APPIMAGE"]
        win._show_update_banner()
    yield "update check off", update_check_off

    # -- wheelbase and steering wheel ---------------------------------------
    yield "hardware shown", lambda: (
        win._show_preferences("wheelbase"),
        check(win.base_row.get_subtitle() == "CSL DD · Firmware 1234",
              f"wheelbase row: {win.base_row.get_subtitle()!r}"),
        check(win.rim_row.get_visible() and win.rim_row.get_subtitle() ==
              "ClubSport Steering Wheel Formula V2 · Firmware 52",
              f"wheel row: {win.rim_row.get_subtitle()!r}"),
        check("Formula V2" in dict(win.report_details()).get(
            "Steering wheel model", ""),
              "wheel in the report"),
        check("display w" in dict(win.report_details()).get("Hardware functions", "")
              and "advanced_mode -" in dict(win.report_details())["Hardware functions"],
              "hardware functions in the report"),
        check(dict(win.report_details()).get("Driver generation")
              == "October 2026 or newer (rim_id)", "driver generation in the report"))
    yield "wheel changed", lambda: (hid / "rim_id").write_text("15\n")
    yield "wait for the wheel", lambda: None
    yield "new wheel shown", lambda: (
        check(win.rim_row.get_subtitle().startswith("Podium Steering Wheel BMW M4 GT3"),
              f"changed wheel: {win.rim_row.get_subtitle()!r}"),
        win.prefs.close())

    # -- running in the background ------------------------------------------
    application = win.get_application()

    def background_on():
        win._show_preferences("games")
        run = find_row(win.prefs, "Run in the Background")
        login = find_row(win.prefs, "Start at Login")
        check(run is not None and login is not None, "background switches found")
        check(not login.get_sensitive(), "start at login needs the background")
        notify = find_row(win.prefs, "Notify When a Game Starts")
        check(notify is not None and not notify.get_sensitive()
              and notify.get_active(), "game notifications on, need the background")
        run.set_active(True)
        check(login.get_sensitive(), "start at login can be switched on")
        check(notify.get_sensitive(), "game notifications can be switched")
        login.set_active(True)
        check(background.autostart_enabled(), "autostart file written")
        if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            check(application.tray.running, "tray icon up while in the background")
        win.prefs.close()
    yield "background on", background_on
    yield "close the window", lambda: win.close()
    yield "runs on hidden", lambda: (
        check(not win.get_visible(), "window hidden"),
        check(win._in_background and win in application.get_windows(),
              "still running"),
        check(not win.inputs.axes, "live input stopped"),
        check(config.get_setting("background_hint_shown"), "hint shown once"))
    yield "games still watched", lambda: check(win._check_games() is True,
                                               "games watch runs on")

    notes, active = [], []
    bg_preset = config.preset_path("Background Test")

    def game_in_background():
        active.append((win.active_preset, dict(win.active_values)))
        config.write_preset(bg_preset, "Background Test", {"FF": 64})
        win._desktop_notify = lambda *note: notes.append(note)
        win._apply_preset(bg_preset, game="BeamNG")
        check((dev / "FF").read_text().strip() == "64", "applied in the background")
        check(notes == [("game-preset", "BeamNG started",
                         "Preset “Background Test” applied.")], f"notified: {notes}")
        notes.clear()
        path, win.device_path = win.device_path, None
        try:
            win._apply_preset(bg_preset, game="BeamNG")
        finally:
            win.device_path = path
        check(notes and "as soon as the wheelbase is connected" in notes[0][2],
              f"applied once connected: {notes}")
        notes.clear()
        config.set_setting("game_notifications", False)
        win._apply_preset(bg_preset, game="BeamNG")
        check(not notes, "no notification when switched off")
        config.set_setting("game_notifications", None)
    yield "game starts in the background", game_in_background

    def connected_while_game_runs():
        games_before = win.games_page.games
        win.games_page.games = [dict(game="test-game", name="BeamNG", auto=True,
                                     preset=bg_preset.name)]
        win._game_watch.running.add("test-game")
        path, win.device_path = win.device_path, None
        try:
            win._apply_preset(bg_preset, game="BeamNG")     # no wheelbase yet
            (dev / "FF").write_text("20\n")                 # its own value
            notes.clear()
            win._plug_tick = -1                             # look right now
            win._check_plugged()
            check(win.device_path == path, "wheelbase found again")
            check((dev / "FF").read_text().strip() == "64",
                  "preset of the running game written once connected")
            check(notes == [("game-preset", "Wheelbase connected, BeamNG runs",
                             "Preset “Background Test” applied.")], f"told: {notes}")
        finally:
            win.device_path = win.device_path or path
            win.games_page.games = games_before
            win._game_watch.running.discard("test-game")
            notes.clear()
    yield "connected while a game runs", connected_while_game_runs

    def preset_from_tray():
        tray_preset = config.preset_path("Tray Test")
        config.write_preset(tray_preset, "Tray Test", {"FF": 30})
        try:
            listed = {name: (key, on) for name, key, on in application._tray_presets()}
            check(listed.get("Background Test") == (str(bg_preset), True)
                  and listed.get("Tray Test") == (str(tray_preset), False),
                  f"presets in the tray menu, the active one checked: {listed}")
            notes.clear()
            application._tray_apply_preset(str(tray_preset))
            check((dev / "FF").read_text().strip() == "30", "applied from the tray")
            check(win._in_background and not win.get_visible(), "window stays closed")
            check(win.active_preset == tray_preset, "now the active preset")
            check(notes == [("tray-preset", "Understeer",
                             "Preset “Tray Test” applied.")], f"told: {notes}")
            check(dict((n, on) for n, _k, on in application._tray_presets())
                  .get("Tray Test") is True, "checked in the tray menu now")
            notes.clear()
            path, win.device_path = win.device_path, None
            try:
                application._tray_apply_preset(str(bg_preset))
            finally:
                win.device_path = path
            check(notes and "was not written" in notes[0][2],
                  f"told it was not written without a wheelbase: {notes}")
            # Unsaved changes: the window opens and asks before they are lost
            application._tray_apply_preset(str(tray_preset))
            win._set_setting("FF", 55)           # written, as by the user
            win.flush_live()
            check((dev / "FF").read_text().strip() == "55", "change written")
            notes.clear()
            application._tray_apply_preset(str(bg_preset))
            check(win.get_visible() and win._save_dialog is not None,
                  "window shown to ask about unsaved changes")
            check(win.active_preset == tray_preset and not notes,
                  "nothing applied before the answer")
            win._save_dialog.force_close()
            win._save_dialog = None
        finally:
            tray_preset.unlink()
            win._rebuild_preset_menu()
            notes.clear()
    yield "preset from the tray menu", preset_from_tray
    yield "started again", lambda: application.activate()
    def window_back():
        check(win.get_visible() and not win._in_background, "window shown again")
        win._apply_preset(bg_preset, game="BeamNG")
        check(not notes, "no notification with the window open")
        del win._desktop_notify
        bg_preset.unlink()
        win._set_active_preset(*active[0])     # as the next steps expect
    yield "window back", window_back

    def background_off():
        win._show_preferences("games")
        find_row(win.prefs, "Run in the Background").set_active(False)
        check(not background.autostart_enabled(), "autostart removed with it")
        check(not application.tray.running, "tray icon gone")
        win.prefs.close()
    yield "background off", background_off

    # -- export, import, layout ---------------------------------------------
    def export_import():
        dest = scratch / "export.zip"
        config.set_setting("theme", "carbon")
        config.set_setting("background", True)
        counts = backup.export(dest)
        config.set_setting("theme", None)
        config.set_setting("background", None)
        theme.apply()
        application.update_tray()
        check(counts["presets"] == 1, f"export counts {counts}")
        win._import(backup.read(dest))
        check(Adw.StyleManager.get_default().get_color_scheme()
              == Adw.ColorScheme.FORCE_DARK, "imported theme shown right away")
        check(application.tray.running, "tray icon of the import shown right away")
        config.set_setting("theme", None)
        config.set_setting("background", None)
        theme.apply()
        application.update_tray()
    yield "export/import", export_import
    yield "after import", lambda: check(config.preset_path("Renamed").is_file(),
                                        "preset still there after import")

    # -- tile grids of a page share their columns ------------------------
    shared_grids = {}

    def shared_columns():
        from understeer.ui import layout
        win._select_page("presets")
        columns = layout.columns()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        short_grid = layout.tile_grid(columns=columns)
        long_grid = layout.tile_grid(columns=columns)
        for grid, texts in ((short_grid, ["A", "B"]),
                            (long_grid, ["A much longer name than the others",
                                         "C", "D"])):
            for text in texts:
                # vexpand, like the line above the buttons of a preset tile
                grid.append(Gtk.Label(label=text, vexpand=True,
                                      css_classes=["card", "tile"]))
            box.append(grid)
        win.presets_box.append(box)     # on a page, measured once idle
        shared_grids.update(box=box, grids=(short_grid, long_grid))
    yield "shared columns", shared_columns

    def shared_columns_measured():
        def places():
            for grid in shared_grids["grids"]:
                child = grid.get_first_child()
                while child is not None:
                    yield child
                    child = child.get_next_sibling()
        widths = {p.measure(Gtk.Orientation.HORIZONTAL, -1)[1] for p in places()}
        lines = {g.get_child_at_index(0).get_width()
                 for g in shared_grids["grids"]}
        check(len(widths) == 1, f"every tile asks for the same width: {widths}")
        check(len(lines) == 1, f"both grids have the same columns: {lines}")
        check(not any(g.compute_expand(Gtk.Orientation.VERTICAL)
                      for g in shared_grids["grids"]),
              "a grid doesn't take the free height of a short page")
        win.presets_box.remove(shared_grids["box"])
    yield "shared columns measured", shared_columns_measured

    # --- Community Library: browsing only ------------------------------
    library = {"calls": 0, "gate": threading.Event()}
    preset_entry = {"understeer_preset": 1, "name": "x", "values": {"FF": 50}}
    library_raw = json.dumps({"understeer_library": 1, "presets": [
        {"id": "demo", "meta": {"author": "A", "game": "G", "wheelbase": "CSL DD",
                                "description": "First line\nSecond line",
                                "tags": ["demo"]},
         "preset": dict(preset_entry, name="Demo Preset")},
        {"id": "markup", "meta": {"description": "<a href='x'>link</a> &amp;"},
         "preset": dict(preset_entry, name="<b>Not bold</b> & co")},
        {"id": "bare", "preset": dict(preset_entry, name="Bare",
                                      values={"SEN": 905, "NEW": 1})},
        {"id": "broken", "preset": dict(preset_entry, values={"FF": 500})},
    ]}).encode()

    def sysfs_state():
        return {f.name: f.read_text() for f in dev.iterdir() if f.is_file()}

    def library_widgets():
        dialog = library["dialog"]
        stack = next(w for w in walk(dialog) if isinstance(w, Gtk.Stack)
                     and w.get_child_by_name("loading") is not None)
        rows = [w for w in walk(dialog) if isinstance(w, Adw.ActionRow)
                and w.get_activatable()]
        return stack, rows

    def library_refresh():
        return next(w for w in walk(library["dialog"]) if isinstance(w, Gtk.Button)
                    and w.get_icon_name() == "view-refresh-symbolic")

    def library_state():
        """What the library dialog shows, for a failed check."""
        stack, rows = library_widgets()
        return (f"page {stack.get_visible_child_name()!r}, loading "
                f"{not library_refresh().get_sensitive()}, rows {len(rows)}, "
                f"downloads {library.get('calls')}")

    def library_settled():
        """Wait until the library's load (a thread) has ended: Refresh is
        usable again once its result reached the dialog."""
        if not settle(lambda: library_refresh().get_sensitive()):
            check(False, f"the library still loads after {SETTLE_S} s: "
                         f"{library_state()}")

    def library_opens():
        library["sysfs"] = sysfs_state()
        library["presets"] = sorted(p.name for p in config.CONFIG_DIR.glob("*.json"))

        def slow_download():
            library["calls"] += 1
            library["gate"].wait(10)
            return library_raw
        community.download = slow_download
        check(not community.CACHE_FILE.exists(), "no cached catalog yet")
        library["dialog"] = win._show_library()
    yield "library opens", library_opens

    def library_loading():
        stack, _rows = library_widgets()
        check(stack.get_visible_child_name() == "loading",
              f"loading shown first: {stack.get_visible_child_name()}")
        library["gate"].set()
    yield "library loading", library_loading

    def library_listed():
        library_settled()
        stack, rows = library_widgets()
        check(stack.get_visible_child_name() == "list",
              f"list shown: {stack.get_visible_child_name()}")
        titles = sorted(r.get_title() for r in rows)
        check(titles == ["<b>Not bold</b> & co", "Bare", "Demo Preset"],
              f"the usable presets listed: {titles}")
        check(not any(r.get_use_markup() for r in rows), "names are plain text")
        by = {r.get_title(): r for r in rows}
        demo_labels = [w.get_label() for w in walk(by["Demo Preset"])
                       if isinstance(w, Gtk.Label)]
        check("Example" in demo_labels, f"demo preset marked: {demo_labels}")
        check(by["Demo Preset"].get_subtitle() == "G · CSL DD · by A\nFirst line",
              f"game, wheelbase, author, description: {by['Demo Preset'].get_subtitle()!r}")
        check(by["Bare"].get_subtitle() in ("", None), "no metadata, no subtitle")
        status = [w.get_label() for w in walk(library["dialog"])
                  if isinstance(w, Gtk.Label) and "Catalog of" in w.get_label()]
        check(status and "left out" in status[0] and ": 1" in status[0],
              f"skipped preset counted: {status}")
        check(community.CACHE_FILE.read_bytes() == library_raw, "catalog cached")
        by["Bare"].emit("activated")
    yield "library listed", library_listed

    def library_details():
        nav = next(w for w in walk(library["dialog"])
                   if isinstance(w, Adw.NavigationView))
        page = nav.get_visible_page()
        check(page.get_title() == "Bare", f"details shown: {page.get_title()}")
        texts = [w.get_label() for w in walk(page) if isinstance(w, Gtk.Label)]
        texts += [w.get_subtitle() or "" for w in walk(page)
                  if isinstance(w, Adw.ActionRow)]
        check(any("Shared as 905°, kept as 900°" in t for t in texts),
              f"adjusted value shown: {texts}")
        check(any(t.startswith("NEW") for t in texts), "unknown setting shown")
        check(find_row(page, "Steering Angle") is not None, "values shown")
        buttons = [w.get_label() for w in walk(library["dialog"])
                   if isinstance(w, Gtk.Button) and w.get_label()]
        check(not {"Apply", "Import", "Add Preset", "Save"} & set(buttons),
              f"no action on a community preset: {buttons}")
        nav.pop()
        markup = next(r for r in library_widgets()[1]
                      if r.get_title().startswith("<b>"))
        markup.emit("activated")
    yield "library details", library_details

    def library_markup_details():
        nav = next(w for w in walk(library["dialog"])
                   if isinstance(w, Adw.NavigationView))
        page = nav.get_visible_page()
        labels = [w for w in walk(page) if isinstance(w, Gtk.Label)
                  and "link" in w.get_label()]
        check(labels and labels[0].get_label() == "<a href='x'>link</a> &amp;"
              and not labels[0].get_use_markup(), "description is plain text")
        check(page.get_title() == "<b>Not bold</b> & co", "title as it is")
        close_dialogs(win)
        library["dialog"] = win._show_library()
    yield "library details as text", library_markup_details

    def library_cached():
        stack, rows = library_widgets()
        check(library["calls"] == 1 and stack.get_visible_child_name() == "list"
              and len(rows) == 3, "opened again: from the cache, no download")
        community.download = library_offline
        refresh = next(w for w in walk(library["dialog"]) if isinstance(w, Gtk.Button)
                       and w.get_icon_name() == "view-refresh-symbolic")
        refresh.emit("clicked")
    yield "library cached", library_cached

    def library_offline_shown():
        library_settled()
        stack, rows = library_widgets()
        status = [w.get_label() for w in walk(library["dialog"])
                  if isinstance(w, Gtk.Label) and "Offline" in w.get_label()]
        check(status and stack.get_visible_child_name() == "list" and len(rows) == 3,
              f"offline: the cached presets stay: {status}; {library_state()}")
        check(community.CACHE_FILE.read_bytes() == library_raw, "cache kept")
        community.download = lambda *a, **k: json.dumps(
            {"understeer_library": 1, "presets": []}).encode()
        next(w for w in walk(library["dialog"]) if isinstance(w, Gtk.Button)
             and w.get_icon_name() == "view-refresh-symbolic").emit("clicked")
    yield "library offline", library_offline_shown

    def library_empty():
        library_settled()
        stack, _rows = library_widgets()
        check(stack.get_visible_child_name() == "empty",
              f"empty catalog shown: {library_state()}")
        close_dialogs(win)
        community.CACHE_FILE.write_bytes(b"broken")
        community.download = library_offline
        library["dialog"] = win._show_library()
    yield "library empty", library_empty

    def library_unavailable():
        library_settled()
        stack, _rows = library_widgets()
        check(stack.get_visible_child_name() == "failed",
              f"no usable cache, offline: unavailable: {library_state()}")
        close_dialogs(win)
        check(sysfs_state() == library["sysfs"], "the wheelbase was not written")
        check(sorted(p.name for p in config.CONFIG_DIR.glob("*.json"))
              == library["presets"], "the user's presets are as they were")
    yield "library unavailable", library_unavailable

    def library_closed_while_loading():
        library["calls"], library["gate"] = 0, threading.Event()

        def slow_download():
            library["calls"] += 1
            library["gate"].wait(10)
            return library_raw
        community.download = slow_download
        library["dialog"] = win._show_library()     # broken cache: loads
        close_dialogs(win)                          # closed while loading
        library["dialog"] = win._show_library()     # and opened again
    yield "library closed while loading", library_closed_while_loading

    def library_worker_started():
        """Wait until the download thread has reached the (gated) download:
        the dialog shows it at once, the thread counts it when it runs.
        A second download still shows as calls == 2 in the checks."""
        settle(lambda: library["calls"] >= 1)

    def library_reopened_waits():
        stack, _rows = library_widgets()
        check(stack.get_visible_child_name() == "loading",
              f"opened again while loading: waits for it: {library_state()}")
        library_worker_started()
        check(library["calls"] == 1,
              f"one download only: {library['calls']}; {library_state()}")
        library["gate"].set()
    yield "library reopened waits", library_reopened_waits

    def library_result_after_close():
        library_settled()
        stack, rows = library_widgets()
        check(stack.get_visible_child_name() == "list" and len(rows) == 3,
              f"the result reaches the dialog opened again: {library_state()}")
        check(library["calls"] == 1, "still one download")
        check(community.CACHE_FILE.read_bytes() == library_raw,
              "the broken cache was replaced by the checked catalog")
        close_dialogs(win)
        # Again with a fresh cache: opened again while Refresh still loads
        library["calls"], library["gate"] = 0, threading.Event()
        library["dialog"] = win._show_library()
        next(w for w in walk(library["dialog"]) if isinstance(w, Gtk.Button)
             and w.get_icon_name() == "view-refresh-symbolic").emit("clicked")
        close_dialogs(win)
        library["dialog"] = win._show_library()
    yield "library refresh, closed, opened again", library_result_after_close

    def library_reopened_joins():
        spinning = [w for w in walk(library["dialog"]) if isinstance(w, Gtk.Spinner)
                    and w.get_mapped() and w.get_spinning()]
        refresh = next(w for w in walk(library["dialog"]) if isinstance(w, Gtk.Button)
                       and w.get_icon_name() == "view-refresh-symbolic")
        library_worker_started()
        check(spinning and not refresh.get_sensitive() and library["calls"] == 1,
              "opened again with a fresh cache: shows the download under way: "
              f"spinning {bool(spinning)}, {library_state()}")
        library["gate"].set()
    yield "library reopened joins", library_reopened_joins

    def library_joined_result():
        library_settled()
        spinning = [w for w in walk(library["dialog"]) if isinstance(w, Gtk.Spinner)
                    and w.get_mapped() and w.get_spinning()]
        check(not spinning and library["calls"] == 1,
              "the result reached the dialog opened again")
        close_dialogs(win)
        community.download = library_offline
        check(sysfs_state() == library["sysfs"], "the wheelbase was not written")
    yield "library joined result", library_joined_result

    # --- Community Library: search, filters, compatibility ---------------
    def lib_entry(entry_id, name, **meta):
        return {"id": entry_id, "meta": meta,
                "preset": {"understeer_preset": 1, "name": name, "values": {"FF": 50}}}
    filter_catalog = [
        lib_entry("gt3", "GT3 Endurance", game="Assetto Corsa Competizione",
                  wheelbase="CSL DD", tags=["gt3"]),
        lib_entry("rally", "Gravel Rally", game="BeamNG.drive",
                  wheelbase="Podium Wheel Base DD1", tags=["rally"]),
        lib_entry("drift", "Drift Fun", game="BeamNG.drive",
                  wheelbase="GT DD Pro", tags=["Rally"]),
        lib_entry("bare", "Bare"),
    ]
    search_ui = {"downloads": 0}

    def counting(raw):
        def download(*_a, **_k):
            search_ui["downloads"] += 1
            return raw
        return download

    def ui():
        d = library["dialog"]
        find = lambda kind: [w for w in walk(d) if isinstance(w, kind)]
        rows = {r.entry.id: r for r in find(Adw.ActionRow) if hasattr(r, "entry")}
        return {"search": find(Gtk.SearchEntry)[0], "pickers": find(Gtk.DropDown),
                "mine": next(w for w in find(Gtk.CheckButton)
                             if w.get_label() == "Only my wheelbase"),
                "reset": next(w for w in find(Gtk.Button)
                              if w.get_label() == "Reset Filters"),
                "rows": rows,
                "shown": sorted(i for i, r in rows.items() if r.get_child_visible()),
                "nav": find(Adw.NavigationView)[0]}

    def filters_open():
        raw = json.dumps({"understeer_library": 1, "presets": filter_catalog}).encode()
        community.CACHE_FILE.write_bytes(raw)           # fresh: no download
        community.download = counting(raw)
        library["sysfs"] = sysfs_state()
        library["dialog"] = win._show_library()
    yield "library filters open", filters_open

    def filters_compatibility():
        u = ui()
        levels = {i: r.level_label.get_label() for i, r in u["rows"].items()}
        check(levels == {"gt3": "Same wheelbase model",
                         "rally": "Different wheelbase model",
                         "drift": "Compatibility unknown",
                         "bare": "Compatibility unknown"},
              f"compatibility per row: {levels}")
        check(u["mine"].get_sensitive() and not u["mine"].get_active(),
              "only my wheelbase: offered, not on by default")
        check(u["shown"] == ["bare", "drift", "gt3", "rally"], "all shown at first")
        check(not u["reset"].get_sensitive(), "nothing to reset yet")
        u["search"].set_text("RALLY")
    yield "library compatibility", filters_compatibility

    def filters_search():
        u = ui()
        check(u["shown"] == ["drift", "rally"], f"search finds name and tag: {u['shown']}")
        check(u["reset"].get_sensitive(), "reset offered")
        game = u["pickers"][0]
        model = game.get_model()
        names = [model.get_string(i) for i in range(model.get_n_items())]
        check(names == ["All games", "Assetto Corsa Competizione", "BeamNG.drive"],
              f"games from the catalog: {names}")
        game.set_selected(2)
        u["mine"].set_active(True)
    yield "library search", filters_search

    def filters_no_match():
        u = ui()
        check(u["shown"] == [], f"rally + BeamNG + only mine: none: {u['shown']}")
        placeholder = next(w for w in walk(library["dialog"])
                           if isinstance(w, Adw.StatusPage)
                           and w.get_title() == "No Matching Presets")
        check(placeholder.get_mapped(), "no-results message shown")
        check(not u["pickers"][1].get_sensitive(),
              "wheelbase choice off while only mine is on")
        status = [w.get_label() for w in walk(library["dialog"])
                  if isinstance(w, Gtk.Label) and "Shown: 0 of 4" in w.get_label()]
        check(status, "count of shown presets")
        u["reset"].emit("clicked")
    yield "library no match", filters_no_match

    def filters_reset():
        u = ui()
        check(u["shown"] == ["bare", "drift", "gt3", "rally"]
              and u["search"].get_text() == "" and not u["mine"].get_active()
              and all(p.get_selected() == 0 for p in u["pickers"]), "all reset")
        u["pickers"][2].set_selected(
            [u["pickers"][2].get_model().get_string(i)
             for i in range(u["pickers"][2].get_model().get_n_items())].index("gt3"))
        u["rows"]["gt3"].emit("activated")
    yield "library filter, details", filters_reset

    def filters_details():
        u = ui()
        page = u["nav"].get_visible_page()
        texts = [w.get_title() for w in walk(page) if isinstance(w, Adw.ActionRow)]
        texts += [w.get_subtitle() or "" for w in walk(page)
                  if isinstance(w, Adw.ActionRow)]
        check("Same wheelbase model" in texts
              and any("USB product ID" in t and "variants" in t for t in texts),
              f"details: model match, not a guarantee: {texts}")
        u["nav"].pop()
    yield "library details compatibility", filters_details

    def filters_kept():
        u = ui()
        check(u["shown"] == ["gt3"] and u["pickers"][2].get_selected() > 0,
              "tag filter kept after the details")
        u["pickers"][2].set_selected(0)
        u["mine"].set_active(True)
        check(ui()["shown"] == ["gt3"], f"only mine on: {ui()['shown']}")
        # The wheelbase goes away
        library["glob"] = device.SYSFS_GLOB
        device.SYSFS_GLOB = str(scratch / "sysfs" / "none" / "*")
        win._detect_device()
    yield "library wheelbase gone", filters_kept

    def filters_disconnected():
        u = ui()
        levels = {r.level_label.get_label() for r in u["rows"].values()}
        check(levels == {"Compatibility unknown"}, f"no wheelbase: unknown: {levels}")
        check(not u["mine"].get_sensitive()
              and "No wheelbase" in (u["mine"].get_tooltip_text() or ""),
              "only mine off, with the reason")
        check(u["mine"].get_active() and u["shown"] == ["bare", "drift", "gt3", "rally"]
              and u["reset"].get_sensitive(),
              f"only mine stays ticked, greyed, not filtering: {u['shown']}")
        device.SYSFS_GLOB = library["glob"]
        win._detect_device()
    yield "library wheelbase disconnected", filters_disconnected

    def filters_reconnected():
        u = ui()
        check(u["rows"]["gt3"].level_label.get_label() == "Same wheelbase model"
              and u["mine"].get_sensitive(), "wheelbase back: compared again")
        check(u["mine"].get_active() and u["shown"] == ["gt3"],
              f"only mine ticked and filtering again: {u['shown']}")
        u["mine"].set_active(False)
        # A refresh that drops the chosen game: falls back to all games
        u["pickers"][2].set_selected(0)
        u["pickers"][0].set_selected(2)                 # BeamNG.drive
        check(ui()["shown"] == ["drift", "rally"], f"game filter: {ui()['shown']}")
        raw = json.dumps({"understeer_library": 1,
                          "presets": filter_catalog[:1]}).encode()
        community.download = counting(raw)
        next(w for w in walk(library["dialog"]) if isinstance(w, Gtk.Button)
             and w.get_icon_name() == "view-refresh-symbolic").emit("clicked")
    yield "library refresh with a filter", filters_reconnected

    def filters_after_refresh():
        library_settled()
        u = ui()
        check(u["pickers"][0].get_selected() == 0 and u["shown"] == ["gt3"],
              f"chosen game gone: all games: {u['shown']}")
        check(search_ui["downloads"] == 1, f"only Refresh downloaded: {search_ui}")
        close_dialogs(win)
        i18n.set_language("de")
        library["dialog"] = win._show_library()
    yield "library after refresh", filters_after_refresh

    def filters_german():
        d = library["dialog"]
        flow = next(w for w in walk(d) if isinstance(w, Gtk.FlowBox))
        labels = [w.get_label() for w in walk(flow) if isinstance(w, (Gtk.CheckButton, Gtk.Button))
                  and w.get_label()]
        check("Nur meine Wheelbase" in labels and "Filter zurücksetzen" in labels,
              f"German labels: {labels}")
        minimum = flow.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
        check(minimum <= 400, f"filters wrap to fit a narrow window: {minimum} px")
        close_dialogs(win)
        i18n.set_language("en")
        community.download = library_offline
        check(sysfs_state() == library["sysfs"], "the wheelbase was not written")
    yield "library filters in German", filters_german

    # --- Community Library: importing a preset ------------------------------
    import_catalog = [
        {"id": "imp-same", "meta": {"author": "Ana", "game": "ACC",
                                     "wheelbase": "CSL DD", "tags": ["demo"]},
         "preset": {"understeer_preset": 1, "name": "Community GT3",
                    "values": {"SEN": 905, "FF": 55, "XYZ": 3}}},
        {"id": "imp-other", "meta": {"wheelbase": "Podium Wheel Base DD1"},
         "preset": {"understeer_preset": 1, "name": "Community Rally",
                    "values": {"FF": 60}}},
    ]
    imp = {}

    def imp_files():
        return sorted(f.name for f in config.CONFIG_DIR.iterdir())

    def imp_page():
        nav = next(w for w in walk(library["dialog"]) if isinstance(w, Adw.NavigationView))
        return nav, nav.get_visible_page()

    def imp_button():
        _nav, page = imp_page()
        return next((w for w in walk(page) if isinstance(w, Gtk.Button)
                     and w.get_label() == "Import Preset"), None)

    def imp_alert():
        d = win.get_visible_dialog()
        return d if isinstance(d, Adw.AlertDialog) else None

    def imp_texts(d):
        return [w.get_label() for w in walk(d.get_extra_child())
                if isinstance(w, Gtk.Label)]

    def imp_confirm():
        imp_button().emit("clicked")
        d = imp_alert()
        d.emit("response", "import")
        d.force_close()

    def imp_open(entry_id):
        u = ui()
        u["rows"][entry_id].emit("activated")

    def import_open():
        raw = json.dumps({"understeer_library": 1, "presets": import_catalog}).encode()
        community.CACHE_FILE.write_bytes(raw)           # the cached catalog
        community.download = library_offline            # offline: no download
        search_ui["downloads"] = 0
        imp.update(sysfs=sysfs_state(), files=imp_files(),
                   cache=community.CACHE_FILE.read_bytes(),
                   active=win.active_preset, values=win._collect_values())
        imp["write"], window_module.write_values = window_module.write_values, \
            lambda writes: imp.setdefault("hw", []).append(writes) or []
        library["dialog"] = win._show_library()
    yield "library import open offline", import_open

    def import_details():
        u = ui()
        check(sorted(u["rows"]) == ["imp-other", "imp-same"],
              f"cached catalog listed offline: {sorted(u['rows'])}")
        u["search"].set_text("community")               # kept after the import
        imp_open("imp-same")
        button = imp_button()
        check(button is not None and button.get_sensitive(),
              "import button on the details page")
        check(imp_files() == imp["files"], "opening the details saves nothing")
        button.emit("clicked")
    yield "library import details", import_details

    def import_preview():
        d = imp_alert()
        check(d is not None and d.get_heading() == "Import “Community GT3”?",
              f"import asked: {d and d.get_heading()}")
        if d is None:
            return
        texts = "\n".join(imp_texts(d))
        for part in ("Example:", "Same wheelbase model:",
                     "Steering Angle: 905° becomes 900°", "XYZ"):
            check(part in texts, f"preview tells {part!r}: {texts!r}")
        check(d.get_response_enabled("import"), "same model: import allowed")
        d.emit("response", "cancel")
        d.force_close()
        check(imp_files() == imp["files"], "cancelled: nothing saved")
        imp_button().emit("clicked")
        d = imp_alert()
        d.emit("response", "import")
        d.force_close()
    yield "library import preview", import_preview

    def import_saved():
        path = config.preset_path("Community GT3")
        check(path.exists(), f"preset saved: {imp_files()}")
        if path.exists():
            name, values = config.read_preset(path)
            check((name, values) == ("Community GT3", {"SEN": 900, "FF": 55}),
                  f"saved as normalised, without unknown settings: {name} {values}")
        check(not any(f.endswith(".part") for f in imp_files()), "no part files")
        check(win.get_visible_dialog() is library["dialog"],
              "the library stays open")
        labels = [w.get_label() for w in walk(library["dialog"])
                  if isinstance(w, Gtk.Label)]
        check(any("Community GT3" in l and "imported" in l for l in labels),
              f"success told in the library: {labels[-3:]}")
        check(win.active_preset == imp["active"], "not made the active preset")
        imp_button().emit("clicked")                    # the same again
    yield "library import saved", import_saved

    def import_same_again():
        d = imp_alert()
        texts = "\n".join(imp_texts(d)) if d else ""
        check("already have these settings: “Community GT3”" in texts,
              f"same preset told: {texts!r}")
        d.emit("response", "import")
        d.force_close()
        d = imp_alert()
        check(d is not None and d.has_response("replace") and d.has_response("keep"),
              "name taken: replace or keep both")
        d.emit("response", "cancel")
        d.force_close()
        check(imp_files() == sorted(imp["files"] + ["Community GT3.json"]),
              f"cancelled replacement: unchanged {imp_files()}")
        config.write_preset(config.preset_path("Community GT3"), "Community GT3",
                            {"FF": 10})                 # the user's own change
        imp_confirm()
    yield "library import same again", import_same_again

    def import_keep_both():
        d = imp_alert()
        check(d is not None and d.has_response("keep"), "asked about the name")
        d.emit("response", "keep")
        d.force_close()
        _n, own = config.read_preset(config.preset_path("Community GT3"))
        check(own == {"FF": 10}, f"own preset kept: {own}")
        both = config.preset_path("Community GT3 (2)")
        check(both.exists() and config.read_preset(both)[1] == {"SEN": 900, "FF": 55},
              f"kept both: {imp_files()}")
        imp_confirm()
    yield "library import keep both", import_keep_both

    def import_replace():
        d = imp_alert()
        check(d is not None and d.has_response("replace"), "asked again")
        d.emit("response", "replace")
        d.force_close()
        _n, own = config.read_preset(config.preset_path("Community GT3"))
        check(own == {"SEN": 900, "FF": 55}, f"replaced after confirming: {own}")
        check(not config.preset_path("Community GT3 (3)").exists(), "no third copy")
        nav, _page = imp_page()
        nav.pop()
        check(ui()["shown"] == ["imp-other", "imp-same"]
              and ui()["search"].get_text() == "community",
              "back in the list, search kept")
        imp_open("imp-other")
        imp_button().emit("clicked")
    yield "library import replace", import_replace

    def import_other_model():
        d = imp_alert()
        texts = "\n".join(imp_texts(d)) if d else ""
        check("Different wheelbase model:" in texts, f"other model told: {texts!r}")
        check(not d.get_response_enabled("import"), "import needs the acknowledgement")
        tick = next(w for w in walk(d.get_extra_child()) if isinstance(w, Gtk.CheckButton))
        tick.set_active(True)
        check(d.get_response_enabled("import"), "acknowledged: import allowed")
        # The disk is full: nothing is saved, no part file stays
        imp["replace"] = pathlib.Path.replace

        def full(*_a, **_k):
            raise OSError("Disk full")
        pathlib.Path.replace = full
        d.emit("response", "import")
        d.force_close()
        pathlib.Path.replace = imp.pop("replace")
    yield "library import other model, disk full", import_other_model

    def import_disk_full():
        d = imp_alert()
        check(d is not None and d.get_heading() == "Could not save preset",
              f"error told: {d and d.get_heading()}")
        if d is not None:
            d.force_close()
        check(not config.preset_path("Community Rally").exists()
              and not any(f.endswith(".part") for f in imp_files()),
              f"nothing half written: {imp_files()}")
        check(win.get_visible_dialog() is library["dialog"], "library still open")
        imp_button().emit("clicked")
        d = imp_alert()
        next(w for w in walk(d.get_extra_child())
             if isinstance(w, Gtk.CheckButton)).set_active(True)
        d.emit("response", "import")
        d.force_close()
    yield "library import disk full", import_disk_full

    def import_done():
        check(config.read_preset(config.preset_path("Community Rally"))[1] == {"FF": 60},
              "other model imported after acknowledging")
        check(search_ui["downloads"] == 0, "no download while importing")
        check(community.CACHE_FILE.read_bytes() == imp["cache"], "cache unchanged")
        check(sysfs_state() == imp["sysfs"], "the wheelbase was not written")
        check(not imp.get("hw"), f"nothing applied: {imp.get('hw')}")
        check(win._collect_values() == imp["values"], "tuning values unchanged")
        window_module.write_values = imp.pop("write")
        close_dialogs(win)
        win._select_page("presets")
        tiles = [w for w in walk(win) if hasattr(w, "get_title")
                 and w.get_title() in ("Community GT3", "Community Rally")]
        check(len(tiles) >= 2, "imported presets in the preset list")
        for name in ("Community GT3", "Community GT3 (2)", "Community Rally"):
            config.preset_path(name).unlink()
        win._presets_changed()
        check(imp_files() == imp["files"], f"other presets untouched: {imp_files()}")
    yield "library import done", import_done

    # --- Share with Community: up to the form on GitHub ----------------------
    from understeer import github_form
    from understeer.ui import share_dialog as share_module
    import urllib.parse
    share = {}

    def share_dialog():
        return win.get_visible_dialog()

    def share_nav():
        return next(w for w in walk(share_dialog()) if isinstance(w, Adw.NavigationView))

    def share_page():
        return share_nav().get_visible_page()

    def share_rows():
        page = share_page()
        rows = {w.get_title(): w for w in walk(page)
                if isinstance(w, (Adw.EntryRow, Adw.ComboRow))}
        text = next(w for w in walk(page) if isinstance(w, Gtk.TextView))
        return rows, text

    def share_button(label):
        return next(w for w in walk(share_page()) if isinstance(w, Gtk.Button)
                    and w.get_label() == label)

    def share_errors():
        return [w.get_title() for w in walk(share_page())
                if isinstance(w, Adw.ActionRow) and w.has_css_class("error")
                and w.get_visible()]

    def share_fill(game="Test Game", base="CSL DD", author="Tester",
                   description="Calm for long stints.", tags=""):
        rows, text = share_rows()
        rows["Game"].set_text(game)
        rows["Author"].set_text(author)
        rows["Tags"].set_text(tags)
        names = [rows["Wheelbase"].get_model().get_string(i)
                 for i in range(rows["Wheelbase"].get_model().get_n_items())]
        rows["Wheelbase"].set_selected(names.index(base) if base else 0)
        text.get_buffer().set_text(description)

    def share_open(path):
        win.activate_action("win.share-community", GLib.Variant.new_string(str(path)))

    def share_opens():
        path = config.preset_path("Share Me")
        config.write_preset(path, "Share Me", {"FOR": 100, "FF": 75, "SEN": 540},
                            folder="Shared")
        win._presets_changed()
        win.rows["FF"].set(66, silent=True)             # unsaved live value
        share.update(path=path, bytes=path.read_bytes(), sysfs=sysfs_state(),
                     cache=community.CACHE_FILE.read_bytes(), downloads=[],
                     browser=[], live=win._collect_values())
        share["download"], community.download = community.download, \
            lambda *a, **k: share["downloads"].append(a) or library_offline()
        share["launch"] = Gtk.UriLauncher.launch
        Gtk.UriLauncher.launch = lambda *a, **k: share["browser"].append(a)
        share.update(opened=[], result=None, open_uri=share_module.open_uri)

        def fake_open(parent, uri, done):               # answers later, like GTK
            share["opened"].append(uri)
            result = share["result"]
            GLib.timeout_add(50, lambda: done(result) or False)
        share_module.open_uri = fake_open
        win.get_clipboard().set("private before")
        share["write"], window_module.write_values = window_module.write_values, \
            lambda writes: share.setdefault("hw", []).append(writes) or []
        win.prepared_submission = None
        menu = win._share_menu(path)
        labels = [menu.get_item_attribute_value(0, "label").get_string()] + [
            menu.get_item_link(i, "section").get_item_attribute_value(
                0, "label").get_string()
            for i in range(menu.get_n_items())
            if menu.get_item_link(i, "section") is not None]
        check("Share with Community…" in labels, f"in the Share menu: {labels}")
        share_open(path)
    yield "share opens", share_opens

    def share_required():
        d = share_dialog()
        check(isinstance(d, Adw.Dialog) and d.get_title() == "Share with Community",
              f"share dialog shown: {d and d.get_title()}")
        rows, text = share_rows()
        check(rows["Preset Name"].get_text() == "Share Me", "name from the saved preset")
        check(rows["Author"].get_text() == "" and rows["Game"].get_text() == "",
              "author and game not filled in from the system")
        check(rows["Wheelbase"].get_selected() == 0,
              "the wheelbase isn't assumed from the connected one")
        check(text.get_buffer().get_char_count() == 0, "no description yet")
        share_button("Review").emit("clicked")
        errors = share_errors()
        for part in ("Game is required.", "Author is required.",
                     "Description is required.",
                     "Choose the wheelbase the preset was made on."):
            check(part in errors, f"required told: {part!r} in {errors}")
        check(share_page().get_tag() == "form", "stays on the form")
        combo = share_rows()[0]["Wheelbase"]
        names = [combo.get_model().get_string(i)
                 for i in range(combo.get_model().get_n_items())]
        combo.set_selected(names.index("CSL Elite Wheel Base (PS4)"))
    yield "share required fields", share_required

    def share_invalid():
        shown = [w for w in walk(share_rows()[0]["Wheelbase"])
                 if isinstance(w, Gtk.Label)
                 and w.get_label() == "CSL Elite Wheel Base (PS4)"]
        check(shown and not shown[0].get_layout().is_ellipsized(),
              "the longest wheelbase name is shown whole")
        share_fill(game="G" * 81, author="me@example.org",
                   description="From /home/someone/presets", tags="two words")
        share_button("Review").emit("clicked")
        errors = share_errors()
        for part in ("Game is too long: at most 80 characters.",
                     "Author must not contain an e-mail address.",
                     "Description must not contain a file path.",
                     "Tags are short words of a–z, 0–9 and -, separated by commas."):
            check(part in errors, f"problem told: {part!r} in {errors}")
        check(share_page().get_tag() == "form", "still on the form")
    yield "share invalid input", share_invalid

    def share_preview():
        share_fill(description="<b>Not bold</b> & co\nBase 0123ABCD4567EF89",
                   tags="GT3, endurance")
        share_button("Review").emit("clicked")
        page = share_page()
        check(page.get_tag() == "preview", f"preview shown: {page.get_tag()}")
        labels = [w.get_label() for w in walk(page) if isinstance(w, Gtk.Label)]
        rows = {w.get_title(): w.get_subtitle() for w in walk(page)
                if isinstance(w, Adw.ActionRow)}
        text = "\n".join(labels + [f"{k}|{v}" for k, v in rows.items()])
        for part in ("meant to be shared publicly", "Nothing has been published",
                     "looks like a serial number",
                     "Description|<b>Not bold</b> & co\nBase 0123ABCD4567EF89",
                     "Wheelbase|CSL DD", "Drive|Direct drive", "Author|Tester",
                     "Tags|gt3, endurance",
                     "Preset Name|Share Me", "test-game-share-me|Only a proposal",
                     "The catalog is checked again", "3 settings",
                     "Steering Angle|", "Force Feedback Strength|", "Force Effects|"):
            check(part in text, f"preview shows {part!r}")
        values = [w.get_label() for w in walk(page) if isinstance(w, Gtk.Label)
                  and w.has_css_class("numeric")]
        check(values == ["540°", "75 %", "100 %"], f"saved values, not live ones: {values}")
        check(not share_button("Confirm").get_sensitive(), "confirm needs the tick")
        titles = [w.get_title() for w in walk(page) if isinstance(w, Adw.ActionRow)]
        check("Wheelbase" in titles and titles[titles.index("Wheelbase") + 1:][:1]
              == ["Drive"], f"the drive right below the wheelbase: {titles[:8]}")
    yield "share preview", share_preview

    def share_preview_rows():
        return {w.get_title(): w.get_subtitle() for w in walk(share_page())
                if isinstance(w, Adw.ActionRow)}

    def share_back_to_form():
        share_nav().pop()                   # back to the form
        check(share_page().get_tag() == "form", "back on the form")
        # The review page leaves the navigation once its animation is over
        check(settle(lambda: share_nav().find_page("preview") is None),
              "the earlier review page is gone")
    yield "share back to the form", share_back_to_form

    def share_preview_other_wheelbase():
        share_fill(base="ClubSport Wheel Base V2.5",
                   description="<b>Not bold</b> & co\nBase 0123ABCD4567EF89",
                   tags="GT3, endurance")
        share_button("Review").emit("clicked")
        check(share_page().get_tag() == "preview",
              f"preview of the new choice: {share_page().get_tag()} {share_errors()}")
        rows = share_preview_rows()
        check(rows.get("Wheelbase") == "ClubSport Wheel Base V2.5"
              and rows.get("Drive") == "Belt",
              f"the drive of the wheelbase chosen now: {rows.get('Wheelbase')!r} "
              f"{rows.get('Drive')!r}")
        shown = [w.get_label() for w in walk(share_page())
                 if isinstance(w, Gtk.Label) and w.get_visible()]
        check("Direct drive" not in shown and "CSL DD" not in shown,
              "nothing left of the earlier review")
        pages = []
        page = share_page()
        while page is not None:
            pages.append(page.get_tag())
            page = share_nav().get_previous_page(page)
        check(pages == ["preview", "form"], f"one review page only: {pages}")
    yield "share preview after another wheelbase", share_preview_other_wheelbase
    yield "share back to the form again", share_back_to_form

    def share_preview_first_wheelbase_again():
        share_fill(description="<b>Not bold</b> & co\nBase 0123ABCD4567EF89",
                   tags="GT3, endurance")              # CSL DD, as at first
        share_button("Review").emit("clicked")
        rows = share_preview_rows()
        check(share_page().get_tag() == "preview" and rows.get("Wheelbase")
              == "CSL DD" and rows.get("Drive") == "Direct drive",
              f"direct drive again: {rows.get('Wheelbase')!r} {rows.get('Drive')!r}")
        check("Belt" not in [w.get_label() for w in walk(share_page())
                             if isinstance(w, Gtk.Label) and w.get_visible()],
              "no belt left from the review before")
    yield "share preview of the first wheelbase again", \
        share_preview_first_wheelbase_again

    def share_labels():
        return [w.get_label() for w in walk(share_page())
                if isinstance(w, Gtk.Label) and w.get_visible()]

    def share_read_clipboard():
        share["clip"] = []
        win.get_clipboard().read_text_async(
            None, lambda c, r: share["clip"].append(c.read_text_finish(r)))

    def share_confirm():
        tick = next(w for w in walk(share_page()) if isinstance(w, Gtk.CheckButton))
        tick.set_active(True)
        share_button("Confirm").emit("clicked")
        page = share_page()
        check(page.get_tag() == "done", f"GitHub page: {page.get_tag()}")
        text = "\n".join(share_labels())
        for part in ("opens in your default browser", "need to sign in",
                     "Nothing has been submitted yet", "tick the boxes yourself",
                     "may accept it, ask for changes or decline it",
                     "browser history"):
            check(part in text, f"GitHub page tells {part!r}")
        check("Too Long for the Link" not in text, "everything fits into the link")
        check("future update" not in text and "submitted." not in text,
              "nothing claimed as submitted")
        result = win.prepared_submission
        check(result is not None and result.entry["preset"]["values"]
              == {"SEN": 540, "FF": 75, "FOR": 100}, "kept in memory")
        check(share["path"].read_bytes() == share["bytes"], "saved preset unchanged")
        share["result"] = "No browser here"             # the first launch fails
        go = share_button("Continue on GitHub…")
        go.emit("clicked")
        go.emit("clicked")                              # a quick second click
        check(len(share["opened"]) == 1, f"opened once: {len(share['opened'])}")
        check(not go.get_sensitive(), "no second launch while opening")
        share_read_clipboard()
    yield "share confirmed, GitHub asked", share_confirm

    def share_launch_failed():
        url = share["opened"][0] if share["opened"] else ""
        check(url == github_form.for_submission(win.prepared_submission).url,
              f"the prepared submission's link: {url[:80]}")
        q = dict(urllib.parse.parse_qsl(url.partition("?")[2]))
        check(q.get("template") == "community-preset.yml"
              and q.get("preset-name") == "Share Me" and q.get("author") == "Tester"
              and q.get("catalog-id") == "test-game-share-me"
              and json.loads(q.get("preset-json", "{}"))
              == win.prepared_submission.entry
              and json.loads(q.get("preset-json", "{}")).get("preset") == {
                  "understeer_preset": 1, "name": "Share Me",
                  "values": {"SEN": 540, "FF": 75, "FOR": 100}}
              and json.loads(q.get("preset-json", "{}")).get("meta", {}).get(
                  "drive") == "direct_drive"
              and "acknowledgement" not in q,
              f"fields filled in, complete entry, no box ticked: {sorted(q)}")
        text = "\n".join(share_labels())
        check("The browser could not be opened: No browser here" in text,
              f"failure told: {text[-200:]!r}")
        check("GitHub opened" not in text, "no success claimed")
        check(share_button("Copy Link").get_visible(), "link can be copied instead")
        check(share_button("Continue on GitHub…").get_sensitive(), "can try again")
        check(share["clip"] == ["private before"],
              f"nothing copied without asking: {share['clip']}")
        share["result"] = None                          # now it opens
        share_button("Continue on GitHub…").emit("clicked")
    yield "share browser failed", share_launch_failed

    def share_launched():
        check(len(share["opened"]) == 2, f"opened again: {len(share['opened'])}")
        text = "\n".join(share_labels())
        check("GitHub opened. Review the information and submit the issue there."
              in text, "launch told only after it worked")
        go = share_button("Continue on GitHub…")
        check(not go.get_sensitive(), "opened once is enough")
        go.emit("clicked")
        check(len(share["opened"]) == 2, "no further launch")
        share_button("Copy Link").emit("clicked")       # the user asks for it
        share_read_clipboard()
    yield "share browser opened", share_launched

    def share_link_copied():
        check(share["clip"] == [share["opened"][-1]], "link copied on request")
        share_button("Close").emit("clicked")
        share_open(share["path"])
        share_fill(base="ClubSport Wheel Base V2.5",        # a belt-driven one
                   description=("Fahrgefühl für Übungsrunden " * 40)[:1000].strip())
        share_button("Review").emit("clicked")
        next(w for w in walk(share_page()) if isinstance(w, Gtk.CheckButton)).set_active(True)
        share_button("Confirm").emit("clicked")
        text = "\n".join(share_labels())
        check("Too Long for the Link" in text, "too long for the link told")
        rows = [w for w in walk(share_page()) if isinstance(w, Adw.ActionRow)
                and w.get_title() == "Catalog Entry (JSON)"]
        check(len(rows) == 1, "the catalog entry to copy by hand")
        if rows:
            next(w for w in walk(rows[0]) if isinstance(w, Gtk.Button)).emit("clicked")
        share_read_clipboard()
    yield "share too long for the link", share_link_copied

    def share_json_copied():
        entry = win.prepared_submission.entry
        check(share["clip"] == [github_form.entry_text(entry)]
              and json.loads(share["clip"][0]) == entry,
              f"complete catalog entry copied: {share['clip'][:1]}")
        copied = json.loads(share["clip"][0]) if share["clip"] else {}
        check(entry["meta"]["drive"] == "belt"
              and copied.get("meta", {}).get("drive") == "belt"
              and "Belt" not in share["clip"][0],
              f"the drive as its identifier: {entry['meta'].get('drive')!r}")
        check("Copied: Catalog Entry (JSON)" in share_labels(), "copy told")
        share_button("Continue on GitHub…").emit("clicked")
        url = share["opened"][-1]
        q = dict(urllib.parse.parse_qsl(url.partition("?")[2]))
        check(len(url) <= github_form.MAX_URL_CHARS and "preset-json" not in q
              and q.get("preset-name") == "Share Me",
              f"short link without the JSON: {len(url)} {sorted(q)}")
        share_dialog().close()
    yield "share JSON copied", share_json_copied

    def share_cancel():
        check(win.get_visible_dialog() is None, "closed")
        win.prepared_submission = None
        share_open(share["path"])
        rows, text = share_rows()
        check(rows["Author"].get_text() == "" and not share_errors(),
              "opened again: a fresh form")
        share_fill()
        share_button("Review").emit("clicked")
        check(share_page().get_tag() == "preview", "preview again")
        share_dialog().close()                          # cancelled
    yield "share cancelled", share_cancel

    def share_adjusted():
        check(win.get_visible_dialog() is None, "cancelled: closed")
        check(win.prepared_submission is None, "cancelled: nothing prepared")
        odd = config.preset_path("Share Odd")
        config.write_preset(odd, "Share Odd", {"SEN": 905, "FF": 75, "ZZZ": 1})
        share["odd"] = (odd, odd.read_bytes())
        share_open(odd)
        share_fill()
        share_button("Review").emit("clicked")
        errors = share_errors()
        for part in ("Steering Angle is 905°, which the wheelbase keeps as 900°. "
                     "Save the preset with 900° first.",
                     "The preset has a setting this version can't share: ZZZ."):
            check(part in errors, f"values told: {part!r} in {errors}")
        check(share_page().get_tag() == "form", "not shareable as it is")
        share_dialog().close()
    yield "share adjusted values", share_adjusted

    def share_nothing_else():
        odd, odd_bytes = share["odd"]
        check(odd.read_bytes() == odd_bytes, "odd preset unchanged")
        check(share["path"].read_bytes() == share["bytes"], "preset unchanged")
        check(sysfs_state() == share["sysfs"], "the wheelbase was not written")
        check(not share.get("hw"), f"nothing applied: {share.get('hw')}")
        check(win._collect_values() == share["live"], "tuning values unchanged")
        check(community.CACHE_FILE.read_bytes() == share["cache"], "cache unchanged")
        check(share["downloads"] == [] and share["browser"] == [],
              f"no network, no browser: {share['downloads']} {share['browser']}")
        check(win.prepared_submission is None, "nothing prepared")
        community.download = share.pop("download")
        Gtk.UriLauncher.launch = share.pop("launch")
        share_module.open_uri = share.pop("open_uri")
        window_module.write_values = share.pop("write")
        win.rows["FF"].set(share["live"]["FF"], silent=True)
        odd.unlink()
        win._presets_changed()
    yield "share leaves everything as it was", share_nothing_else

    def layout_and_language():
        win._set_layout("compact")
        win._set_language("de")
    yield "compact + German", layout_and_language
    yield "German shown", lambda: (
        check(win.active_preset == config.preset_path("Renamed"),
              "active preset kept over relocalize"),
        win._select_page("tuning"))

    def share_german():
        menu = win._share_menu(share["path"])
        section = menu.get_item_link(menu.get_n_items() - 1, "section")
        label = section.get_item_attribute_value(0, "label").get_string()
        check(label == "In Community teilen…", f"menu in German: {label!r}")
        share_open(share["path"])
        d = share_dialog()
        check(d.get_title() == "In Community teilen", f"German title: {d.get_title()}")
        share_button("Überprüfen").emit("clicked")
        errors = share_errors()
        check("Spiel wird benötigt." in errors, f"German problems: {errors}")
        d.close()
        share["path"].unlink()
        win._presets_changed()
    yield "share in German", share_german

    def delete():
        path = config.preset_path("Renamed")
        path.unlink()
        if win.active_preset == path:
            win.active_preset, win.active_values = None, {}
        win._presets_changed()
        win._select_page("games")
    yield "delete preset", delete
    yield "reload", lambda: win._load_from_device()


def main():
    application = app.TunerApplication()
    session_log.log.addHandler(Collect())

    def run_steps():
        if started:     # activated again, e.g. by showing the window
            return False
        started.append(True)
        win = application.get_active_window()
        check(isinstance(win, Adw.ApplicationWindow), "main window shown")
        it = steps(win)

        def next_step():
            try:
                name, fn = next(it)
                if os.environ.get("SMOKE_TRACE"):
                    print("step:", name, file=sys.stderr, flush=True)
            except StopIteration:
                finished.append(True)
                application.quit()
                return False
            try:
                fn()
                steps_done.append(name)
            except Exception:
                failures.append(f"step {name}: " + traceback.format_exc())
            return True
        GLib.timeout_add(STEP_MS, next_step)
        return False

    application.connect("activate", lambda a: GLib.timeout_add(1500, run_steps))
    # The steps alone take STEP_MS each (about 71 s), more on a busy machine;
    # a hang still ends here, well before test_ui.py's 150 s for the process
    GLib.timeout_add_seconds(120, lambda: (failures.append("timeout"),
                                           application.quit()))
    session_log.setup()
    config.migrate_config()
    application.run([])
    if not finished and "timeout" not in failures:
        failures.append("the app ended before all steps ran")
    print(f"steps done: {len(steps_done)}")
    print(f"failures: {len(failures)}")
    for f in failures:
        print("  -", f)
    # Counted apart from the failures: the code that got the refusal may
    # have caught it and gone on as if nothing happened.
    violations = list(guard.violations)
    print(f"guard violations: {len(violations)}")
    for v in violations:
        print("  !", v)
    return min(len(failures) + len(violations), 100)


sys.exit(main())
