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
import ctypes
import errno
import json
import logging
import os
import pathlib
import stat
import struct
import xml.etree.ElementTree as ET
import sys
import threading
import time
import traceback
import zipfile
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
# The error gate right after it, before anything of Understeer is imported
# too: every ERROR record of the app counts, from the start on (see
# smoke_errors.py and STEP_ERRORS below).
import smoke_errors  # noqa: E402  (tests/, as isolation)

error_gate = smoke_errors.ErrorGate().install()

# A fake wheelbase: one sysfs folder with every setting as a plain file, as
# hid-fanatecff 0.3.0 has it: SLOT, advanced_mode (Advanced), CENTER and
# RESET (both never opened by the app, see _watch_forbidden() below), and
# rim_id in its HID folder (below), no wheel_id.
# S-D1: synthetic superset; DRI is present only for the D1 scenario, not
# evidence that a CSL DD provides it (S-F9 in "value states" has no DRI).
dev = scratch / "sysfs" / "ftec_tuning" / "0003:0EB7:0020.0005"
dev.mkdir(parents=True, exist_ok=True)
VALUES = {"SEN": 900, "FF": 70, "FOR": 100, "SPR": 0, "DPR": 0, "FFS": 1,
          "FEI": 30, "INT": 0, "NDP": 0, "NFR": 0, "NIN": 0, "SHO": 80,
          "DRI": 0, "brF": 50, "BLI": 0, "FUL": 0, "ACP": 1, "SLOT": 1}
FORBIDDEN = ("CENTER", "RESET")         # never written; CENTER never opened
for k, v in {**VALUES, "advanced_mode": 1, "CENTER": 0, "RESET": 0}.items():
    (dev / k).write_text(f"{v}\n")


def center_signature(folder=dev):
    """CENTER of a fake tuning folder, looked at without opening it (never
    opened, see _watch_forbidden() below): (file type, st_dev, st_ino,
    size, mtime_ns) of os.lstat(), no link followed. Not its bytes: that
    it was never opened is for _watch_forbidden() and drv.opened to show."""
    st = os.lstat(os.path.join(str(folder), "CENTER"))
    return (stat.S_IFMT(st.st_mode), st.st_dev, st.st_ino, st.st_size,
            st.st_mtime_ns)


def tuning_state(folder=dev):
    """What is in a fake tuning folder, to compare before and after: each
    plain file by its whole text, CENTER by center_signature() only."""
    return {p.name: center_signature(folder) if p.name == "CENTER"
            else p.read_text()
            for p in pathlib.Path(folder).iterdir()
            if p.name == "CENTER" or p.is_file()}


# CENTER as made, taken before _watch_forbidden() is in place: a plain file
CENTER_MADE = center_signature()
if CENTER_MADE[0] != stat.S_IFREG:
    raise AssertionError(f"CENTER not made as a plain file: {CENTER_MADE}")

# CENTER and RESET of the second fake wheelbase ("device context"), made
# now, before _watch_forbidden() is in place (it refuses opening CENTER at
# all and RESET to write, the test's own opens too): in a folder of their
# own in the fake sysfs, each a plain file with no other name, moved into
# that wheelbase's tuning folder by place_staged() only, never opened again.
STAGED = scratch / "sysfs" / "staged-other"
STAGED_REAL = os.path.join(os.path.realpath(scratch / "sysfs"), "staged-other")
STAGED.mkdir(mode=0o700)                # an error if it is there already
if os.path.islink(STAGED) or os.path.realpath(STAGED) != STAGED_REAL:
    raise AssertionError(f"staged files: folder not where made: {STAGED}")
STAGED_IDS = {}                         # name -> (st_dev, st_ino) as made
for _name in FORBIDDEN:
    with open(os.path.join(STAGED_REAL, _name), "x") as _f:
        _f.write("0\n")
    _st = os.lstat(os.path.join(STAGED_REAL, _name))
    if not stat.S_ISREG(_st.st_mode) or _st.st_nlink != 1:
        raise AssertionError(f"staged {_name} not made as a plain file")
    STAGED_IDS[_name] = (_st.st_dev, _st.st_ino)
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

# The driver behind the fake tuning folders, for what device.py writes
# there (and only there: device.os below is the os module with open, write
# and close of its own). As hid-fanatecff 0.3.0 does: a setting written
# changes the driver's copy at once (the file shows it, also when sending
# fails: fail; not for a value rejected, EINVAL); SLOT and advanced_mode written change nothing: the driver
# asks the wheelbase, and only its report changes them (wb_report(), which a
# step calls as the wheelbase would). So a write taken by the driver is no
# switch: the steps report one or don't. Every open to write by device.py
# is confined to the fake tuning folders by this stand-in itself, apart
# from the isolation guard: one elsewhere fails the run (a violation) and
# is never passed on.
# The folders of tuning folders: that of dev, that of the second fake
# wheelbase of "device context" (made there, gone when unplugged), and that
# of the S-F9 wheelbase of "value states" (a root of its own)
FAKE_TUNING = (os.path.realpath(scratch / "sysfs" / "ftec_tuning"),
               os.path.realpath(scratch / "sysfs" / "other" / "ftec_tuning"),
               os.path.realpath(scratch / "sysfs" / "f9" / "ftec_tuning"))
_SWITCHES = ("SLOT", "advanced_mode")
# The tuning folder of the second fake wheelbase, as resolved
OTHER_TUNING_REAL = os.path.join(FAKE_TUNING[1], dev.name)


def place_staged(folder):
    """CENTER and RESET into folder, the tuning folder of the second fake
    wheelbase only: the files made for it in STAGED, each still that very
    plain file with no other name, given its second name there (os.link,
    no link followed, never over a file) and, both names checked to be
    that file, its first name removed. Never opened. Anything not so is an
    AssertionError at once: nothing tried another way, nothing tidied up."""
    folder = str(folder)
    if (os.path.islink(folder) or not os.path.isdir(folder)
            or os.path.realpath(folder) != OTHER_TUNING_REAL
            or os.path.islink(STAGED) or os.path.realpath(STAGED) != STAGED_REAL):
        raise AssertionError(f"staged files not placed, not where made: {folder}")
    for name in FORBIDDEN:
        src = os.path.join(STAGED_REAL, name)
        dst = os.path.join(OTHER_TUNING_REAL, name)
        was = os.lstat(src)
        if (not stat.S_ISREG(was.st_mode) or was.st_nlink != 1
                or (was.st_dev, was.st_ino) != STAGED_IDS[name]
                or os.path.lexists(dst)):
            raise AssertionError(f"{name} not placed, not as made: {src} -> {dst}")
        os.link(src, dst, follow_symlinks=False)    # an error if dst is there
        a, b = os.lstat(src), os.lstat(dst)
        if not (stat.S_ISREG(a.st_mode) and stat.S_ISREG(b.st_mode)
                and (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino) == STAGED_IDS[name]
                and a.st_nlink == b.st_nlink == 2):
            raise AssertionError(f"{name} not placed as asked: {src} -> {dst}")
        os.unlink(src)
        now = os.lstat(dst)
        if (os.path.lexists(src) or not stat.S_ISREG(now.st_mode)
                or (now.st_dev, now.st_ino) != STAGED_IDS[name]
                or now.st_nlink != 1):
            raise AssertionError(f"{name} not placed as asked: {dst}")


def fake_tuning_files(folder, slot, hid_folder):
    """The files of a fake tuning folder made new, as dev has them (each
    one new: an error if it is there already), slot its SLOT, CENTER and
    RESET those made for it before (place_staged(): the second fake
    wheelbase's folder only), and its HID device linked: hid_folder, made
    new with rim_id only (no display, no firmware told)."""
    for k, v in {**VALUES, "SLOT": slot, "advanced_mode": 1}.items():
        with open(folder / k, "x") as f:
            f.write(f"{v}\n")
    place_staged(folder)
    hid_folder.mkdir()
    with open(hid_folder / "rim_id", "x") as f:
        f.write("10\n")
    (folder / "device").symlink_to(hid_folder)


class _FakeDriver:
    """writes: (folder name, attribute, text) of every write() it got, in
    order; fail {attribute: errno}: that write() fails, after its bytes
    went in (the driver changed its copy before sending), or with EINVAL
    before (a value the driver rejects: its copy stays); otherwise
    {attribute: text}: such a write() goes well, but the driver's copy
    holds text then (a driver that rounds or limits it); opened:
    (attribute, flags) of every open to write it passed on; fail_open
    {attribute: errno}: that open to write fails (before any write(), so
    none is recorded in writes), each such open noted in open_failed."""

    def __init__(self):
        self.writes, self.fail, self.opened, self.fds = [], {}, [], {}
        self.otherwise = {}
        self.fail_open, self.open_failed = {}, []
        self.spoil = {}

    def switches(self):
        """The writes of SLOT and advanced_mode: (attribute, text)."""
        return [(a, t) for _f, a, t in self.writes if a in _SWITCHES]

    def values(self):
        """The writes of settings: (attribute, text)."""
        return [(a, t) for _f, a, t in self.writes if a not in _SWITCHES]

    def mark(self):
        """Where the writes are now: drv.writes[mark:] are those after it."""
        return len(self.writes)


drv = _FakeDriver()


def _confined(path, dir_fd):
    """(folder, attribute, full path) of an open to write, if it is a file
    right in a fake tuning folder (as the kernel tells the folder of
    dir_fd, or as resolved: no link in it), else None."""
    try:
        path = os.fsdecode(os.fspath(path))
        if dir_fd is not None:
            if os.sep in path or path in ("", ".", ".."):
                return None
            parent = os.readlink(f"/proc/self/fd/{dir_fd}")
        else:
            parent, path = os.path.split(os.path.normpath(path))
            parent = os.path.realpath(parent)
    except (OSError, TypeError, ValueError):
        return None
    if os.path.dirname(parent) not in FAKE_TUNING or path in ("", ".", ".."):
        return None
    return os.path.basename(parent), path, os.path.join(parent, path)


def _still_bound(fd, full, name, ident):
    """None if full is still the attribute name right in a fake tuning
    folder (no link in the folder's path) and fd and full are still the
    plain file bound at the open (st_dev, st_ino ident), else what is
    wrong. Looked at now: no guarantee for the moment after it."""
    parent = os.path.dirname(full)
    try:
        real = os.path.realpath(parent, strict=True)
        by_fd = os.fstat(fd)
        by_path = os.stat(full, follow_symlinks=False)
    except (OSError, ValueError) as e:
        return f"can't be looked at: {e}"
    if (real != parent or os.path.dirname(parent) not in FAKE_TUNING
            or os.path.basename(full) != name):
        return "no longer right in a fake tuning folder"
    if not (stat.S_ISREG(by_fd.st_mode) and stat.S_ISREG(by_path.st_mode)):
        return "not a plain file"
    if not (ident is not None and (by_fd.st_dev, by_fd.st_ino)
            == (by_path.st_dev, by_path.st_ino) == ident):
        return "not the file bound at the open"
    return None


class _DeviceOs:
    """os as device.py sees it: the same, but writing goes to _FakeDriver."""

    def __getattr__(self, name):
        return getattr(os, name)

    @staticmethod
    def open(path, flags, mode=0o777, *, dir_fd=None):
        if not flags & (os.O_WRONLY | os.O_RDWR):
            fd = os.open(path, flags, mode, dir_fd=dir_fd)
            drv.fds.pop(fd, None)       # a number used again: no binding kept
            return fd
        where = _confined(path, dir_fd)
        if where is None:
            guard.violations.append(f"device.py opened to write outside the "
                                    f"fake tuning folders: {path!r}")
            raise PermissionError(errno.EACCES, "refused (test)", path)
        if where[1] in drv.fail_open:
            # Synthetic: the open fails before any write() (BETA5-5b.2b)
            code = drv.fail_open[where[1]]
            drv.open_failed.append(where[1])
            raise OSError(code, os.strerror(code))
        drv.opened.append((where[1], flags))
        fd = os.open(path, flags, mode, dir_fd=dir_fd)
        # Bound once it is open: the descriptor to the path _confined()
        # told and to the file it has open; none told, nothing written
        try:
            st = os.fstat(fd)
            ident = (st.st_dev, st.st_ino)
        except OSError:
            ident = None
        drv.fds[fd] = (*where, ident)
        return fd

    @staticmethod
    def write(fd, data):
        where = drv.fds.get(fd)
        if where is None:
            return os.write(fd, data)
        folder, name, full, ident = where
        data = bytes(data)
        drv.writes.append((folder, name, data.decode("ascii", "replace")))
        if name not in _SWITCHES and drv.fail.get(name) != errno.EINVAL:
            # The driver's copy changes: emptied by its path, which the
            # isolation guard checks as any path, never through the
            # descriptor; only while path and descriptor are still the file
            # bound at the open, else refused (fail closed)
            why = _still_bound(fd, full, name, ident)
            if why:
                guard.violations.append(f"fake driver, {name}: {why}")
                raise PermissionError(errno.EACCES, "refused (test)", full)
            os.truncate(full, 0)
            copy = drv.otherwise.get(name)
            os.write(fd, (data if copy is None else copy.encode("ascii")) + b"\n")
        if name in drv.fail:
            code = drv.fail[name]
            if name in drv.spoil:
                # Synthetic: the folder can't be read right after the failure
                other, text = drv.spoil[name]
                pathlib.Path(os.path.join(os.path.dirname(full), other)).write_text(text)
            raise OSError(code, os.strerror(code))
        return len(data)

    @staticmethod
    def close(fd):
        drv.fds.pop(fd, None)
        return os.close(fd)


device.os = _DeviceOs()


def wb_report(folder=None, **attrs):
    """A report of the wheelbase coming in: its attributes (SLOT,
    advanced_mode, settings) show the values given, as the driver copies
    them; nothing else."""
    folder = pathlib.Path(folder or dev)
    for name, value in attrs.items():
        (folder / name).write_text(f"{value}\n")


def _watch_forbidden(event, args):
    """CENTER is never opened, RESET never opened to write, by anyone in
    this process: refused and counted (also apart from device.os)."""
    if event != "open" or not args:
        return
    path, mode, flags = (tuple(args) + (None, None))[:3]
    if isinstance(path, int):
        return
    try:
        name = os.path.basename(os.fsdecode(path))
    except (TypeError, ValueError):
        return
    if name not in FORBIDDEN:
        return
    writing = (isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR)) \
        or (isinstance(mode, str) and any(c in mode for c in "wax+"))
    if name == "CENTER" or writing:
        guard.violations.append(f"{name} opened: {path!r} {mode!r} {flags!r}")
        raise PermissionError(errno.EACCES, f"{name} refused (test)")


sys.addaudithook(_watch_forbidden)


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


def _refused(what, error):
    def stub(*_args, **_kwargs):
        guard.violations.append(f"not replaced by the step: {what}")
        raise error("refused by the isolation guard (test)")
    return stub


device.run_privileged = _privileged
_updates.fetch_latest = _refused("updates.fetch_latest", _updates.Error)
_updates.fetch_beta = _refused("updates.fetch_beta", _updates.Error)
_updates.download = _refused("updates.download", _updates.Error)
_updates.restart = _refused("updates.restart", RuntimeError)
games.download_cover = _refused("games.download_cover", OSError)

from understeer import app, background, backup, config, inputs, releases, sharing, trash, updates, log as session_log  # noqa: E402
from understeer import i18n  # noqa: E402
from understeer.names import short  # noqa: E402
from understeer.settings import SETTINGS_BY_ID, format_value  # noqa: E402
from understeer.ui import cover_search, files, look_prefs, theme  # noqa: E402
from understeer.ui.edge_scroll import speed  # noqa: E402
from understeer.ui.setting_tile import SettingTile  # noqa: E402
from understeer.ui import window as window_module  # noqa: E402

# The udev rule of older versions is looked for in the scratch folder, not
# in /etc: nothing of the system is read
OLD_RULE = scratch / "etc" / "99-fanatec-tuner.rules"
_real_old_udev_rule = device.old_udev_rule
window_module.old_udev_rule = lambda path=str(OLD_RULE): _real_old_udev_rule(path)
from understeer.ui.report_dialog import ReportDialog  # noqa: E402
from understeer import report as report_module  # noqa: E402
from understeer.ui import tasks as _tasks  # noqa: E402
from gi.repository import Adw, Gio, GLib, Graphene, Gtk  # noqa: E402


def x11_window_with_title(x11, connection, root, title):
    """Find the window by its title on the isolated X server without a WM."""
    xid = ctypes.c_ulong
    children = ctypes.POINTER(xid)()
    count = ctypes.c_uint()
    tree_root, parent = xid(), xid()
    assert x11.XQueryTree(connection, root, ctypes.byref(tree_root),
                         ctypes.byref(parent), ctypes.byref(children), ctypes.byref(count))
    try:
        found = []
        for index in range(count.value):
            name = ctypes.c_char_p()
            if x11.XFetchName(connection, children[index], ctypes.byref(name)):
                try:
                    if name.value == title.encode("ascii"):
                        found.append(children[index])
                finally:
                    x11.XFree(name)
        assert len(found) == 1, f"expected one X11 window titled {title!r}, found {found}"
        return found[0]
    finally:
        x11.XFree(children)


def click_x11_widget(widget, window):
    """Deliver real pointer events to the isolated Xvfb window."""
    display = os.environ["DISPLAY"]
    assert display.startswith(":") and display[1:].isascii() and display[1:].isdigit()
    assert widget.get_mapped() and widget.is_sensitive()
    valid, bounds = widget.compute_bounds(window)
    assert valid and bounds.get_width() > 0 and bounds.get_height() > 0
    x = int(bounds.get_x() + bounds.get_width() / 2)
    y = int(bounds.get_y() + bounds.get_height() / 2)
    x11 = ctypes.CDLL("libX11.so.6")
    xtest = ctypes.CDLL("libXtst.so.6")
    pointer, xid, integer = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = pointer
    x11.XDefaultRootWindow.argtypes = [pointer]
    x11.XDefaultRootWindow.restype = xid
    x11.XQueryTree.argtypes = [
        pointer, xid, ctypes.POINTER(xid), ctypes.POINTER(xid),
        ctypes.POINTER(ctypes.POINTER(xid)), ctypes.POINTER(ctypes.c_uint),
    ]
    x11.XFetchName.argtypes = [pointer, xid, ctypes.POINTER(ctypes.c_char_p)]
    x11.XFree.argtypes = [pointer]
    x11.XTranslateCoordinates.argtypes = [
        pointer, xid, xid, integer, integer,
        ctypes.POINTER(integer), ctypes.POINTER(integer), ctypes.POINTER(xid),
    ]
    x11.XSync.argtypes = [pointer, integer]
    x11.XCloseDisplay.argtypes = [pointer]
    xtest.XTestFakeMotionEvent.argtypes = [pointer, integer, integer, integer, xid]
    xtest.XTestFakeButtonEvent.argtypes = [pointer, ctypes.c_uint, integer, xid]
    connection = x11.XOpenDisplay(display.encode("ascii"))
    assert connection, "could not connect to the isolated Xvfb"
    try:
        root = x11.XDefaultRootWindow(connection)
        target = x11_window_with_title(x11, connection, root, window.get_title())
        root_x, root_y, child = integer(), integer(), xid()
        assert x11.XTranslateCoordinates(
            connection, target, root,
            x, y, ctypes.byref(root_x), ctypes.byref(root_y), ctypes.byref(child),
        )
        assert xtest.XTestFakeMotionEvent(connection, -1, root_x.value, root_y.value, 0)
        assert xtest.XTestFakeButtonEvent(connection, 1, True, 0)
        assert xtest.XTestFakeButtonEvent(connection, 1, False, 0)
        x11.XSync(connection, False)
    finally:
        x11.XCloseDisplay(connection)

# Work started for later stays with the scenario that started it (K3 of the
# error gate): the threads of tasks.in_thread() (the only threads the app
# starts) and what is put on the main loop (GLib.idle_add, timeout_add,
# timeout_add_seconds), bound when started. An ERROR it logs after its
# scenario ended counts as a failure, never for another. The fd watch of
# inputs.py (GLib.unix_fd_add_full) isn't bound: it is never made here, as
# find_input_devices() finds nothing (above).


class _BoundThreading:
    """threading for tasks.py: its threads' targets bound."""

    @staticmethod
    def Thread(*args, target=None, **kwargs):
        if target is not None:
            target = error_gate.bind(target)
        return threading.Thread(*args, target=target, **kwargs)


def _bound_schedule(real, at):
    """real (a GLib function), its callback (argument at) bound."""
    def schedule(*args, **kwargs):
        args = list(args)
        args[at] = error_gate.bind(args[at])
        return real(*args, **kwargs)
    return schedule


_tasks.threading = _BoundThreading
GLib.idle_add = _bound_schedule(GLib.idle_add, 0)
GLib.timeout_add = _bound_schedule(GLib.timeout_add, 1)
GLib.timeout_add_seconds = _bound_schedule(GLib.timeout_add_seconds, 1)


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
PROBE_STEP = "error gate probe"        # K5, see error_gate_probe()


# The ERROR records steps cause on purpose: per step (by its name), the
# exact text and how many times; judged when the step ends (smoke_errors.py).
# Those of a text that holds a path or an error made at run time are
# expected in their step itself (expect_error()), made from what it knows.
STEP_ERRORS = {
    # JSON-3: presets nested too deeply, shown on purpose
    "preset nested too deeply not applied": {
        "Could not load preset: Deep Smoke.json is nested too deeply "
        "to be a preset": 1},
    "game preset nested too deeply": {
        "Could not load preset: Deep Game.json is nested too deeply "
        "to be a preset": 1},
    "damaged presets": {"Could not load preset: Broken.json holds no preset": 1},
    "preset results": {
        # R5-12b: saving stopped on purpose
        "Could not save preset: The settings or the preset file have "
        "changed since saving was started. Nothing was saved. Please "
        "review them and try again.": 3,
        "Could not load preset: C3 Renamed.json holds no preset": 1,
        # R5-14: renaming stopped on purpose
        "Could not rename preset: The preset could not be renamed "
        "completely: test: stopped\n\nThe preset file of “C3 U1 G” is "
        "kept unchanged.\n\nNo game assignments were changed by this "
        "operation.\n\nPlease review your presets and game assignments "
        "before trying again.": 1,
        "Could not rename preset: The preset could not be renamed: "
        "test: stopped\n\nWhat was changed for it was undone.": 1,
        "Could not rename preset: The preset could not be renamed "
        "completely. Some files or game assignments may have changed. "
        "Please review your presets and game assignments before trying "
        "again.\n\nThe preset file of “C3 U1 G” is kept unchanged.\n\nNo "
        "game assignments were changed by this operation.": 1,
        "Could not rename preset: The list of games can't be read, so the "
        "games that use this preset can't be updated. Nothing was "
        "renamed.\n\ntest: unreadable": 1,
        "Could not rename preset: The preset could not be renamed "
        "completely. Some files or game assignments may have changed. "
        "Please review your presets and game assignments before trying "
        "again.\n\nThe preset file of “C3 U1 G” is kept unchanged.": 1,
        "Could not rename preset: The preset could not be renamed "
        "completely: test: stopped\n\nA preset file for “C3 U1 H2” was "
        "made and is kept.\n\nThe preset file of “C3 U1 H” is kept "
        "unchanged.\n\nGames that used “C3 U1 H” now use “C3 U1 H2”."
        "\n\nPlease review your presets and game assignments before "
        "trying again.": 1,
        # PresetApply made to fail on purpose (untold(), 4 times: R1-A, R1-B
        # and R1-D twice; R1-C is gone)
        "What became of the values of a preset can't be told": 4},
    # PresetApply made to fail on purpose once each (no_model())
    "pending preset context": {
        "What became of the values of a preset can't be told": 1},
    "slot return": {
        "What became of the values of a preset can't be told": 1},
    "folder deleted in part": {"Could not delete preset: Disk full": 1},
    "rename preset": {
        "Name Already Used: Another preset is already called "
        "“Rename Taken”.": 1,
        "Could not rename preset: The preset file or the list of games "
        "changed while renaming. Please review them and try again.": 1},
    "open dialogs": {"Could not save: Disk full": 1},      # shown on purpose
    "library import other model, disk full": {"Could not save preset: Disk full": 1},
    # 10.5e: showing the state after an import fails on purpose
    "import stopped, showing it failed": {
        "Showing the state after the import: tray icon failed": 1,
        "Showing the state after the import: window failed": 1},
    "import refused while a change is written": {
        "Could not import: Nothing was imported.\n\na change was still being "
        "written to the wheelbase: import again once it is written": 1},
    "import saves the typed key first": {
        "Could not import: Nothing was imported.\n\nsmoke: planned no further": 1,
        "Could not import: Nothing was imported.\n\nthe SteamGridDB API key "
        "entered couldn't be saved in app.json": 1},
}
step_errors_bound = {}      # step name -> how often its STEP_ERRORS were bound


def step_errors(name):
    """STEP_ERRORS of the step name, each step's once: a name that runs
    again would leave it unclear which run they belong to."""
    if name not in STEP_ERRORS:
        return {}
    step_errors_bound[name] = step_errors_bound.get(name, 0) + 1
    if step_errors_bound[name] > 1:
        failures.append(f"the step {name!r} ran again: its expected ERROR "
                        "records belong to the first run only")
        return {}
    return STEP_ERRORS[name]


def expect_error(text, count=1):
    """The step running now causes the ERROR record text (exact), count
    times: made from what the step knows (paths, errors it caused), never
    from what was logged or shown."""
    error_gate.current().expect(text, count)


def _uncaught(kind, value, tb):
    """An uncaught exception is a failure, once: after session_log.setup()
    its excepthook logs it first (an ERROR record the gate judges), then
    calls this one with that very incident."""
    if error_gate.claim_hook(value):
        return
    failures.append(
        "exception: " + "".join(traceback.format_exception(kind, value, tb)))


def _uncaught_in_thread(args):
    """The same for a thread (session_log's threading.excepthook)."""
    if error_gate.claim_hook(args.exc_value):
        return
    failures.append("exception in a thread: " + "".join(traceback.format_exception(
        args.exc_type, args.exc_value, args.exc_traceback)))


sys.excepthook = _uncaught
threading.excepthook = _uncaught_in_thread


def check(cond, what):
    if not cond:
        failures.append(f"check failed: {what}")


def save_into(win, path, name):
    """Save the current settings into the preset path as the window's own
    ways do once asked: a new file, or into the file as it is now (as the
    overwrite question showed it), keeping what else it holds."""
    path = pathlib.Path(path)
    expected = path.read_bytes() if os.path.lexists(path) else config.NEW_PRESET
    return win._write_preset(path, name, win._collect_values(), expected)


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


def tiny_png(text=None):
    """A picture of one pixel that GTK can show; with text (bytes) in a
    tEXt chunk, so that pictures can be told apart by their bytes."""
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00"))
            + (chunk(b"tEXt", b"Comment\x00" + text) if text is not None else b"")
            + chunk(b"IEND", b""))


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


# The safety texts as binding (BETA5-5b.2b, V-1 to V-6b), written out here on
# purpose: what is told is compared to these, never to the function that
# makes the text, so a change of that text can't make a check pass by itself.
V1_HOLD_NOTE = (
    "For safety, further tuning value writes are blocked. The failed value "
    "may still be held by the driver and reach the wheelbase with a later "
    "change. Nothing is retried automatically. This restriction does not "
    "itself block slot or tuning menu changes. Writing values may become "
    "possible again if the required state checks pass.")
V2_DESKTOP_NOTE = ("Further tuning value writes are blocked for safety. Open "
                   "Understeer for details.")
V3_LOCKED = (
    "Not written: tuning value writes are blocked for safety after an "
    "earlier write failure. The failed value may still be held by the "
    "driver. This restriction does not itself block slot or tuning menu "
    "changes. Restarting Understeer does not establish that the driver's "
    "state is safe.")
V4_BUSY = (
    "Not written: a tuning slot or tuning menu change is still held. Tuning "
    "value writes and further changes are blocked until the required state "
    "checks pass. Tuning value writes may still be refused afterwards.")
V5A_SLOT_HELD = (
    "Could not switch slot. The change may still have occurred. Tuning value "
    "writes and further slot or tuning menu changes are blocked until the "
    "required state checks pass.")
V5B_MODE_HELD = (
    "Could not switch the tuning menu. The change may still have occurred. "
    "Tuning value writes and further slot or tuning menu changes are blocked "
    "until the required state checks pass.")
V6A_TIMED_OUT = (
    "The requested change was not observed in the driver values in time. "
    "Tuning value writes and further slot or tuning menu changes remain "
    "blocked until the required state checks pass. A timeout does not "
    "establish that the device state is safe.")
V6B_UNREADABLE = (
    "The tuning slot or tuning menu could not be read reliably from the "
    "driver. Tuning value writes and further slot or tuning menu changes "
    "remain blocked until the required state checks pass.")


def with_hold(text):
    """text of a value write that failed from write() on, as told with what
    follows from it: further tuning value writes blocked (H1), nothing tried
    again (V-1, the binding text above)."""
    return f"{text} {V1_HOLD_NOTE}"


# What a read stand-in gives for a value not read back (D2a): a passing
# read error (EIO), as the driver gives it for a value it took and can't
# read back; the window keeps such a value usable (D1) only then
UNREAD_EIO = (device.VALUE_UNREADABLE, None, errno.EIO)


def tile_states(win):
    """What the window knows of every value (D2a) and how its tiles show
    it: (value_states, {id: (state, cause)} of the tiles, the tiles that
    show a stand-in for a value read, the context of the last full read)."""
    return (dict(win.value_states),
            {a: (r.state, r.cause) for a, r in win.rows.items()},
            frozenset(win._shown_otherwise), win._read_context)


def put_tile_states(win, kept):
    """tile_states() put back as kept: the tiles' state set again (also
    their sensitivity, which only set_state() decides), the window's own
    facts replaced; no value set, nothing read or written."""
    values, tiles, otherwise, context = kept
    win.value_states = dict(values)
    for a, row in win.rows.items():
        vars(row).pop("set_state", None)        # a stand-in of a step
        SettingTile.set_state(row, *tiles[a])
    win._shown_otherwise = set(otherwise)
    win._read_context = context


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
    read_stage = "read"

    def complete_preset_readback(*, dispatch_display=True):
        """Deliver the scheduled observation for scenarios that need its
        outcome within a single smoke step. The dedicated RT-17 scenario
        exercises the actual timer and observes the intermediate state."""
        nonlocal read_stage
        result = []
        real_read_check = win._read_preset_check

        def watch_read_check(verification):
            facts = real_read_check(verification)
            result.append(facts[0])
            return facts

        try:
            verification = win._preset_check
            if verification is not None:
                win._read_preset_check = watch_read_check
                try:
                    read_stage = "later read"
                    win._check_preset(verification)
                finally:
                    del win._read_preset_check
            display_request = win._preset_display_request
            if dispatch_display and display_request is not None:
                read_stage = "display recheck"
                win._display_checked_preset(display_request)
        finally:
            read_stage = "read"
        return result[0] if result else None

    """Each step runs on its own main loop turn, so the UI can settle."""
    yield "start", lambda: check(win.device_path is not None, "fake wheelbase found")

    def error_gate_probe():
        """K5: the gate works where the app logs: one ERROR record of a
        text of its own (no other one has it), logged through an app
        logger, comes once, to this step; nothing else changed by it.
        Counted apart from the records of the scenarios."""
        here = error_gate.current()
        text = f"smoke: error gate probe {time.monotonic_ns()} {id(here)}"
        before = (list(failures), list(error_gate.failures), here.seen[:])
        here.expect(text)
        logging.getLogger("understeer.window").error("%s", text)
        check(here.probe and not here.closed and before[2] == []
              and here.seen == [text],
              f"error gate probe: received once, in its own step: {here.seen}")
        check((failures, error_gate.failures) == before[:2],
              "error gate probe: no failure added, none taken away")
    yield PROBE_STEP, error_gate_probe
    yield "hardware functions", lambda: check(
        win.capabilities.can_write(capabilities.DISPLAY)
        and win.capabilities.has(capabilities.ADVANCED_MODE),
        "display and advanced_mode found in the fake wheelbase")

    def permission_hints():
        """DRV-3e.2: banner and the row in the preferences say what the hint
        of device says, never a password; joining "games" is all that is
        offered, and only a click does it; the rule of older versions is
        told, never touched. DRV-3e.2c: for input devices, joining is
        offered only where it helps, and partly helping is told as such;
        a rule that can't be checked is told as that."""
        kept = (win.writable, getattr(win, "_old_rule", None),
                window_module.permission_hint, window_module.join_group,
                window_module.input_permission_hint, list(win.inputs.denied))
        joined = []
        hint = ["join", "games"]
        input_hint = ["none", None, False]
        window_module.join_group = lambda: joined.append(True) or True
        window_module.permission_hint = lambda path: tuple(hint)
        window_module.input_permission_hint = lambda devnodes: tuple(input_hint)
        try:
            win.writable = False
            win._old_rule = None
            for kind, group in (("join", "games"), ("relogin", "games"),
                                ("driver", None)):
                hint[:] = [kind, group]
                win._update_banner()
                label = win.banner.get_button_label()
                title = win.banner.get_title()
                check(win.banner.get_revealed() and "password" not in title
                      and (label == "Join Group" if kind == "join" else not label),
                      f"banner {kind}: {title!r} {label!r}")
                check(win.perm_row.get_visible()
                      and win.perm_btn.get_visible() == (kind == "join")
                      and "password" not in win.perm_row.get_subtitle(),
                      f"row {kind}: {win.perm_row.get_subtitle()!r}")
                check(joined == [], f"{kind}: nothing joined by showing it")
            hint[:] = ["driver", None]
            win.banner.emit("button-clicked")
            win._fix_permissions()
            check(joined == [], "driver: a click joins nothing")
            hint[:] = ["join", "games"]
            win._update_banner()
            win.banner.emit("button-clicked")
            check(joined == [True], f"join: joined once, by the click: {joined}")

            win.writable = True
            # Input devices that can't be read (the hint is faked, nothing
            # of the system is looked at)
            win.inputs.denied[:] = ["/dev/input/event-smoke"]
            for kind, group, complete in (
                    ("join", "games", True), ("join", "games", False),
                    ("relogin", "games", True), ("relogin", "games", False),
                    ("none", None, False)):
                input_hint[:] = [kind, group, complete]
                win._update_banner()
                subtitle = win.perm_row.get_subtitle()
                partly = ("not to all" in subtitle or "Even then" in subtitle)
                check(win.perm_row.get_visible() and not win.banner.get_revealed()
                      and win.perm_btn.get_visible() == (kind == "join")
                      # all but a complete relogin name the input devices
                      and ("input device" in subtitle) == (
                          kind != "relogin" or not complete)
                      and partly == (kind != "none" and not complete)
                      and "password" not in subtitle,
                      f"inputs {kind} {complete}: {subtitle!r}")
            input_hint[:] = ["none", None, False]
            win._fix_permissions()
            check(joined == [True], f"inputs none: a click joins nothing: {joined}")
            input_hint[:] = ["join", "games", False]
            win._update_banner()
            win._fix_permissions()
            check(joined == [True, True],
                  f"inputs partly: joined once, by the click: {joined}")
            win.inputs.denied[:] = []

            OLD_RULE.parent.mkdir(exist_ok=True)
            for content, told, detail in (
                    (device.OLD_UDEV_RULES[2].encode(), "README tells how to check",
                     "of an older Understeer"),
                    (device.OLD_UDEV_RULES[0].encode(), "README tells how to check",
                     "of an older Understeer"),
                    (b"# a rule of my own\n", "is not a udev rule of an older",
                     "another file"),
                    (None, "can't check", "can't be checked")):
                if content is None:     # a link can't be checked
                    OLD_RULE.unlink()
                    OLD_RULE.symlink_to(OLD_RULE.parent / "elsewhere.rules")
                else:
                    OLD_RULE.write_bytes(content)
                win._old_rule = window_module.old_udev_rule()
                win._update_banner()
                subtitle = win.perm_row.get_subtitle()
                check(win.perm_row.get_visible() and not win.perm_btn.get_visible()
                      and not win.banner.get_revealed() and told in subtitle
                      and device.OLD_UDEV_RULE_PATH in subtitle
                      and (OLD_RULE.is_symlink() if content is None
                           else OLD_RULE.read_bytes() == content),
                      f"old rule ({told}): told, left as it is: {subtitle!r}")
                check(dict(win.report_details()).get("Old udev rule") == detail,
                      f"old rule in the report: {dict(win.report_details())}")
            check(not (OLD_RULE.parent / "elsewhere.rules").exists(),
                  "the link was not followed")
            OLD_RULE.unlink()
            win._old_rule = window_module.old_udev_rule()
            win._update_banner()
            check(win._old_rule is None
                  and (not win.perm_row.get_visible() or win.inputs.denied),
                  "no old rule: nothing told")
            check(joined == [True, True], f"nothing joined meanwhile: {joined}")
        finally:
            (win.writable, win._old_rule, window_module.permission_hint,
             window_module.join_group, window_module.input_permission_hint,
             win.inputs.denied[:]) = kept
            win._update_banner()
    yield "permission hints", permission_hints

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

    # Standard / Advanced tuning menu, offered by the fake driver from the
    # start (hid-fanatecff 0.3.0 has advanced_mode). A switch is one write
    # under the app's guard (device.ModeChange, SlotChange); only a report
    # of the wheelbase (wb_report()) switches anything. The guard holds the
    # switch until the app has read the wheelbase anew and it is let go.
    mode_file = dev / "advanced_mode"
    others = {}

    def other_settings():
        return {p.name: p.read_text().strip() for p in dev.iterdir()
                if p.is_file() and p.name not in ("advanced_mode", "SLOT",
                                                  *FORBIDDEN)}

    def shown():
        """(what the mode switch shows as asked for, as reached)"""
        return win.mode_switch.get_active(), win.mode_switch.get_state()

    def held():
        return win.tuning_guard.busy

    def since(mark):
        return drv.writes[mark:]

    def toast():
        return win._toast_text.get_label() if win._toast is not None else ""

    def driver_with_mode():
        # The steps below play the wheelbase and follow the switch
        # themselves. The window's own watch would also poll between two
        # steps and could take a mode event (and the reload after it) away
        # from the step that checks it; on a slow runner it does.
        GLib.source_remove(win._watch)
        win._watch = 0
        win._check_capabilities()
        check(win.mode_row.get_visible() and win.mode_row.get_sensitive(),
              "mode switch shown and usable")
        check(shown() == (True, True), f"Advanced shown: {shown()}")
        check(not held() and isinstance(win.tuning_switch,
                                        window_module.SwitchFollow),
              "the app's guard and switch state, nothing held")
    yield "driver with tuning mode", driver_with_mode

    pointer = {}

    def show_mode_switch():
        settings = Gtk.Settings.get_default()
        pointer["animations"] = settings.get_property("gtk-enable-animations")
        settings.set_property("gtk-enable-animations", True)
        pointer["page"] = win.prefs.get_visible_page_name()
        win.prefs.set_visible_page_name("wheelbase")
        win.fit_dialog(win.prefs).present(win)
        wb_report(SLOT=2)
        win._load_from_device()
    yield "show the Advanced switch for pointer input", show_mode_switch

    def click_mode_switch(*, lose_context=False):
        switch = win.mode_switch
        pointer.update(mark=drv.mark(), releases=0, refreshed=False)
        check(win.tuning_mode.current is True and win.device_values["SLOT"] == 2
              and shown() == (True, True) and not held(),
              "pointer test starts in Advanced slot 2")
        events = Gtk.GestureClick(button=1)
        events.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def during_animation(_widget, _clock):
            check(shown() == (True, True) and since(pointer["mark"]) == [],
                  "the mouse was released but GTK has not committed the toggle")
            if lose_context:
                wb_report(advanced_mode="00")
                win._check_device()
                check(win.tuning_mode.current is None and not switch.is_sensitive()
                      and not win._tuning_context_ready() and not win._mode_action_ready(),
                      "loss of mode observation removes switch and write authority")
            else:
                win._check_capabilities(follow_mode=False)
                check(win.tuning_mode.current is True and shown() == (True, True),
                      "capability refresh still observes Advanced")
            pointer["refreshed"] = True
            return GLib.SOURCE_REMOVE

        def on_release(_gesture, _count, _x, _y):
            pointer["releases"] += 1
            # The frame callback runs after the gesture has started the
            # animation, before it completes. No wall-clock race with it.
            switch.add_tick_callback(during_animation)

        events.connect("released", on_release)
        switch.add_controller(events)
        pointer["controller"] = events
        click_x11_widget(switch, win)

    def pointer_refresh_seen():
        win.mode_switch.remove_controller(pointer.pop("controller"))
        check(pointer["releases"] == 1 and pointer["refreshed"],
              "the visible switch received one mouse release and a frame refresh")

    yield "click Advanced during a capability refresh", click_mode_switch

    def pointer_switch_requested():
        pointer_refresh_seen()
        check(since(pointer["mark"]) == [(dev.name, "advanced_mode", "0")],
              f"mouse click survived the refresh: {since(pointer['mark'])}")
        check(held() and win._mode_switching() and shown() == (False, True)
              and win.tuning_mode.current is True and win.device_values["SLOT"] == 2
              and not win.mode_switch.is_sensitive() and not win.slot_dropdown.is_sensitive(),
              "the switch shows the request while Advanced remains confirmed")
        wb_report(advanced_mode=0, SLOT="auto")
        win._follow_switch()
        check(not held() and win.tuning_mode.current is False and shown() == (False, False)
              and win.device_values["SLOT"] == 0
              and since(pointer["mark"]) == [(dev.name, "advanced_mode", "0")],
              "the Standard Auto report releases the guard without a second write")
        wb_report(advanced_mode=1, SLOT=2)
        win._check_device()
        win.tuning_switch.settle = 0
        win._check_tuning_mode()
    yield "confirm the pointer mode switch", pointer_switch_requested

    yield "lose the tuning context during a switch click", lambda: click_mode_switch(
        lose_context=True)

    def pointer_switch_refused():
        pointer_refresh_seen()
        check(since(pointer["mark"]) == [] and not held()
              and shown() == (True, True) and not win.mode_switch.is_sensitive()
              and not win._tuning_context_ready() and not win._mode_action_ready(),
              "the click cannot write or unlock after losing its context")
        wb_report(advanced_mode=1, SLOT=2)
        win._check_device()
        check(since(pointer["mark"]) == [] and shown() == (True, True)
              and win.tuning_mode.current is True and win._tuning_context_ready()
              and win.mode_switch.is_sensitive(),
              "a fresh Advanced report restores the display without replaying the click")
        wb_report(SLOT=1)
        win._load_from_device()
        win.prefs.close()
        win.prefs.set_visible_page_name(pointer["page"])
        Gtk.Settings.get_default().set_property("gtk-enable-animations", pointer["animations"])
    yield "restore the display after losing the pointer switch context", pointer_switch_refused

    def to_standard():
        others["settings"] = other_settings()   # apart from mark, seconds
        others["mark"] = drv.mark()
        win.mode_switch.set_active(False)       # as clicked
        check(since(others["mark"]) == [(dev.name, "advanced_mode", "0")],
              f"0 written once: {since(others['mark'])}")
        check(mode_file.read_text().strip() == "1",
              "the write switches nothing: the wheelbase hasn't reported")
        check(held() and win._mode_switching()
              and win.tuning_mode.advanced is True, "held, waiting for it")
        check(shown() == (False, True), f"asked for, not reached yet: {shown()}")
        check(not win.mode_row.get_sensitive()
              and not win.slot_dropdown.get_sensitive(),
              "no second switch and no slot meanwhile")
        check(win.device_values["SLOT"] == 1, "the slot shown is the one read")
        # The wheelbase reports it; a CSL DD leaves its slot for the Auto
        # setup when it switches
        wb_report(advanced_mode=0, SLOT="auto")
    yield "switch to Standard", to_standard

    yield "Standard reached", lambda: win._follow_switch()

    def standard_confirmed():
        check(not held() and win.tuning_mode.advanced is False,
              "read back, read anew, let go")
        check(shown() == (False, False), f"Standard shown: {shown()}")
        check((dev / "SLOT").read_text().strip() == "auto"
              and win.device_values["SLOT"] == 0,
              f"stays on the Auto setup, no slot chosen after the switch: "
              f"{(dev / 'SLOT').read_text()!r}")
        check(since(others["mark"]) == [(dev.name, "advanced_mode", "0")],
              f"one write, nothing asked again: {since(others['mark'])}")
        check("Slot changed" not in toast(), f"no change told: {toast()!r}")
        check(other_settings() == others["settings"], "other settings left alone")
        check(win.status_label.get_label() == "In sync with the driver",
              f"status: {win.status_label.get_label()!r}")
        check(all(not r.row.get_sensitive() and r.has_value for r in win.rows.values())
              and not win.apply_btn.get_sensitive() and not win.undo_btn.get_sensitive()
              and win.tuning_status.get_visible()
              and "Auto is selected" in win.tuning_status.get_label(),
              "Auto of Standard: valid, shown, read only, told")
        # The wheelbase ignores a request right after switching
        check(not win.mode_row.get_sensitive(),
              "not usable right after switching")
        win.tuning_switch.settle = 0
        win._check_tuning_mode()
        check(win.mode_row.get_sensitive() and win.slot_dropdown.get_sensitive(),
              "usable again later")
        wb_report(advanced_mode=1, SLOT="auto")     # switched on the wheelbase
    yield "Standard confirmed", standard_confirmed

    def changed_on_the_wheelbase():
        mark = drv.mark()
        win._check_tuning_mode()
        check(shown() == (True, True), f"switch follows the wheelbase: {shown()}")
        check(win.device_values["SLOT"] == 0 and since(mark) == [],
              f"stays on Auto, nothing written: {since(mark)}")
        check(toast() == "Tuning menu changed on the wheelbase: Advanced"
              and "Auto is selected" in win.tuning_status.get_label(),
              f"told: {toast()!r} {win.tuning_status.get_label()!r}")
        check(other_settings() == others["settings"],
              "other settings still left alone")
        check(not win.mode_row.get_sensitive(), "not usable right after that either")
        # Auto of Advanced is a valid state, read only: nothing is written there
        ff = win.rows["FF"].get()
        win.rows["FF"].set(ff + 1 if ff < 100 else ff - 1, silent=False)
        win.flush_live()
        check(since(mark) == [] and not win.pending and win.rows["FF"].get() == ff
              and not win.rows["FF"].row.is_sensitive()
              and win.tuning_status.get_visible(),
              f"Auto in Advanced: not queued, not written, told: {toast()!r}")
        wb_report(SLOT=1)                          # chosen on the wheelbase
        win._check_device()
        check(win.device_values["SLOT"] == 1 and since(mark) == [],
              "slot 1 read, nothing written")
        # A wheelbase that keeps its mode: the driver takes the write, no
        # report comes
        others["seconds"] = device.ModeChange.SECONDS
        device.ModeChange.SECONDS = 0.1
        win.tuning_switch.settle = 0
        win._check_tuning_mode()
        others["mark"] = drv.mark()
        win.mode_switch.set_active(False)
        check(held() and since(others["mark"])
              == [(dev.name, "advanced_mode", "0")], "written once, waiting")
    yield "mode changed on the wheelbase", changed_on_the_wheelbase

    def not_switched():
        device.ModeChange.SECONDS = others.pop("seconds")
        win._follow_switch()
        check(held(), "not read back in time: still held, never let go by time")
        check(shown() == (True, True),
              f"switch back at the mode of the wheelbase: {shown()}")
        check(toast() == V6A_TIMED_OUT,
              f"told, V-6a: {toast()!r}")
        check(not win.mode_row.get_sensitive()
              and not win.slot_dropdown.get_sensitive()
              and win.status_label.get_label() == i18n._(
                  "Switch held: choose a tuning slot or tuning menu on the "
                  "wheelbase"),
              f"nothing usable while held: {win.status_label.get_label()!r}")
        ff = win.rows["FF"].get()
        win.rows["FF"].set(ff + 1 if ff < 100 else ff - 1, silent=False)
        win.flush_live()
        check(not win.pending and win.rows["FF"].get() == ff,
              "no value queued while held")
        loads = []
        real_load = win._load_from_device
        win._load_from_device = lambda: loads.append(True) or real_load()
        try:
            win._follow_switch()
            win._follow_switch()
        finally:
            del win._load_from_device
        check(loads == [] and held(),
              f"nothing new read: not read anew each tick: {len(loads)}")
        check(since(others["mark"]) == [(dev.name, "advanced_mode", "0")],
              f"never asked again: {since(others['mark'])}")
        # Another slot chosen on the wheelbase: a new state, let go then
        wb_report(SLOT=2)
        win._follow_switch()
        check(not held() and win.device_values["SLOT"] == 2
              and win.tuning_mode.advanced is True
              and since(others["mark"]) == [(dev.name, "advanced_mode", "0")],
              "let go once another slot is read; nothing written for it")
        wb_report(SLOT=1)
        win._check_device()
        win.tuning_switch.settle = 0
        mode_file.chmod(0o444)
        win._check_capabilities()
        check(win.mode_row.get_visible() and not win.mode_row.get_sensitive(),
              "read only: shown, not usable")
        check(win.slot_dropdown.get_sensitive(), "read-only mode still allows slot choice")
    yield "wheelbase keeps its mode", not_switched

    def menu():
        model = win.slot_dropdown.get_model()
        return ([model.get_string(i) for i in range(model.get_n_items())],
                win.slot_dropdown.get_selected())

    def slots_per_mode():
        """Standard offers Auto and Custom only. A slot chosen is written
        once and shown once the wheelbase reports it; switching the menu,
        here or on the wheelbase, chooses no slot (DRV-3f.9: no slot kept
        per menu)."""
        mode_file.chmod(0o644)
        win._check_capabilities()
        mark = drv.mark()
        win.slot_dropdown.set_selected(4)               # slot 5, Advanced
        check(since(mark) == [(dev.name, "SLOT", "5")] and held()
              and win.device_values["SLOT"] == 1
              and (dev / "SLOT").read_text().strip() == "1",
              f"5 written once; the slot read is shown until reported: "
              f"{since(mark)}")
        wb_report(SLOT=5)
        win._follow_switch()
        check(not held() and win.device_values["SLOT"] == 5, "slot 5 reported")
        wb_report(advanced_mode=0, SLOT="auto")    # Standard on the wheelbase
        win._check_tuning_mode()
        check(since(mark) == [(dev.name, "SLOT", "5")]
              and win.device_values["SLOT"] == 0,
              f"on Auto as reported, nothing written: {since(mark)}")
        check(menu() == (["Auto", "Custom"], 0), f"Standard menu: {menu()}")
        # A window opened while the wheelbase is in Standard mode
        other = window_module.TunerWindow(application=win.get_application())
        try:
            model = other.slot_dropdown.get_model()
            names = [model.get_string(i) for i in range(model.get_n_items())]
            check(names == ["Auto", "Custom"], f"new window, Standard menu: {names}")
            check(other.tuning_guard is win.tuning_guard
                  and other.tuning_switch is win.tuning_switch,
                  "the new window has the app's guard and switch state")
        finally:
            other.shut_down()
            other.destroy()
            win._listen_for_refusals()      # the first window is told again
        win.standard_name_rows[1].set_text("C SET")
        check(menu()[0] == ["Auto", "C SET"], f"named: {menu()}")
        win.tuning_switch.settle = 0
        mark = drv.mark()
        win.slot_dropdown.set_selected(1)               # C SET
        check(since(mark) == [(dev.name, "SLOT", "1")], "Custom is slot 1")
        wb_report(SLOT=1)
        win._follow_switch()
        check(not held() and win.device_values["SLOT"] == 1, "C SET reported")
        wb_report(advanced_mode=1, SLOT=1)         # Advanced on the wheelbase
        win._check_tuning_mode()
        check(since(mark) == [(dev.name, "SLOT", "1")]
              and win.device_values["SLOT"] == 1,
              "no slot chosen after the menu changed")
        check(menu()[0][:2] == ["Slot 1", "Slot 2"], f"Advanced menu: {menu()}")
        check(sorted(win.slot_name_rows) == [0, 1, 2, 3, 4, 5],
              f"names for Auto and slots 1-5: {sorted(win.slot_name_rows)}")
        win.standard_name_rows[1].set_text("")
        win.tuning_switch.settle = 0
        win._check_tuning_mode()
    yield "slots per mode", slots_per_mode

    # -- the guard against everything else (DRV-3f.10d.6) --------------------
    # Steps below play the wheelbase themselves, the window's own watch is
    # still off. A state "seen" is what the window's own look at the
    # wheelbase reads (_observe_state(), the first thing each tick of its
    # watch does; _detect_device() for one gone or plugged in).
    held_kept = {}

    def other_ff():
        ff = win.rows["FF"].get()
        return next(v for v in (41, 43, 47, 53, 59) if v != ff
                    and v != win.device_values.get("FF"))

    def held_preset(name, values):
        path = config.preset_path(name)
        config.write_preset(path, name, values)
        held_kept.setdefault("presets", []).append(path)
        win._presets_changed()
        return path

    def not_applied(name, why=None):
        text = f"Preset “{name}” was not applied."
        if why is not None:
            text += " " + window_module.refusal_text(why)
            return toast() == text
        return toast().startswith(text)

    def seen_away_and_back(**away):
        """Another state on the wheelbase, seen by the window, then the
        state of before again, seen too; nothing written for either."""
        back = {k: (dev / k).read_text().strip() for k in away}
        wb_report(**away)
        win._observe_state()
        wb_report(**back)
        win._observe_state()

    def app_guard_shared():
        """TunerApplication makes one guard and one switch state; each
        window acts only under them."""
        from understeer.settings import SIM_DEFAULTS
        held_kept["before"] = (win.active_preset, dict(win.active_values),
                               {a: win.device_values[a] for a in SIM_DEFAULTS
                                if a in win.rows and a in win.device_values})
        application = win.get_application()
        check(isinstance(application, app.TunerApplication)
              and isinstance(application.tuning_guard, device.TuningGuard)
              and isinstance(application.tuning_switch, window_module.SwitchFollow)
              and win.tuning_guard is application.tuning_guard
              and win.tuning_switch is application.tuning_switch,
              "the window has the guard and switch state of TunerApplication")
        seen = win.tuning_guard.observed
        win._observe_state()
        win._observe_state()
        win._check_tuning_mode()            # no event: nothing seen changed
        check(win.tuning_guard.observed == seen,
              f"C19: the same state polled again changes nothing: "
              f"{seen} {win.tuning_guard.observed}")
    yield "the app's guard, shared", app_guard_shared

    def switch_held_nothing_else():
        """C5/C13/C14/C18: while the guard holds a slot switch, its one
        write and nothing else: no value, no preset, no game's preset (and
        that one isn't caught up once the switch is let go); the language
        changed (the window built anew) and the window in the background
        leave it held; the display stays usable."""
        win.tuning_switch.settle = 0
        p = held_preset("Held Smoke", {"FF": other_ff()})
        start = win.device_values["SLOT"]
        mark = drv.mark()
        win.slot_dropdown.set_selected(1)               # slot 2
        one = [(dev.name, "SLOT", "2")]
        check(since(mark) == one and held() and win.device_values["SLOT"] == start,
              f"C5: the slot written once, held: {since(mark)}")
        win.rows["FF"].set(other_ff(), silent=False)
        win.flush_live()
        check(since(mark) == one and not win.pending
              and win.tuning_status.get_visible()
              and not win.rows["FF"].row.is_sensitive(),
              f"no value while held (V-4): {since(mark)} {toast()!r}")
        win._apply_preset(p, bound=win._capture_values())
        check(since(mark) == one and win.active_preset != p
              and not win.apply_preset_action.get_enabled(),
              f"no preset while held: {since(mark)} {toast()!r}")
        win.slot_dropdown.set_selected(2)               # slot 3: a second switch
        check(since(mark) == one and held(), f"no second switch: {since(mark)}")
        # C18: the display isn't the guard's
        sent = win._display_text_sent
        win.display_entry.set_text("P2.")
        win._show_display_text()
        check(display_text() == "P2.", f"C18: the display usable: {display_text()!r}")
        win._clear_display()
        display_file.write_text("")
        win._display_text_sent = sent
        # C13: a game starts meanwhile: refused, told, never caught up
        real_running, real_watch = games.running_games, win._game_watch
        games_before, running = win.games_page.games, set()
        try:
            win._game_watch = games.StartWatch(gone_seconds=0)
            games.running_games = lambda: set(running)
            win.games_page.games = [dict(game="process:heldsmoke", name="Held Racer",
                                         preset=p.name, auto=True)]
            running.add("process:heldsmoke")
            win._check_games()
            check(since(mark) == one and win.active_preset != p
                  and win.tuning_status.get_visible(),
                  f"C13: a game's preset not applied while held: {toast()!r}")
            wb_report(SLOT=2)
            win._follow_switch()
            check(not held() and win.device_values["SLOT"] == 2,
                  "let go once slot 2 is reported")
            win._check_games()                          # still running
            check(since(mark) == one and win.active_preset != p,
                  f"C13: not applied later for the same start: {since(mark)}")
        finally:
            games.running_games = real_running
            win._game_watch = real_watch
            win.games_page.games = games_before
        # C14: held across another language, the window built anew, and
        # in the background; let go there by the report only
        mark = drv.mark()
        win.slot_dropdown.set_selected(0)               # slot 1
        win.relocalize()
        check(held() and since(mark) == [(dev.name, "SLOT", "1")]
              and not win.slot_dropdown.get_sensitive()
              and not win.mode_row.get_sensitive(),
              f"C14: held after the window was built anew: {since(mark)}")
        win.go_to_background(announce=False)
        win._follow_switch()
        check(held() and since(mark) == [(dev.name, "SLOT", "1")],
              "C14: held in the background, nothing written again")
        wb_report(SLOT=1)
        win._follow_switch()
        check(not held() and win.device_values["SLOT"] == 1
              and since(mark) == [(dev.name, "SLOT", "1")],
              f"C14: let go in the background by the report: {since(mark)}")
        win.show_again()
        check(not win._in_background and not held(), "shown again, nothing held")
    yield "switch held, nothing else written", switch_held_nothing_else

    def release_lock():
        """As the user is told after a value write that failed: another
        slot on the wheelbase (read by the window, then checked as a value
        write is, which lets a lock after a failure go: the next state the
        guard sees), and back; nothing written for it."""
        wb_report(SLOT=2)
        win._check_device()
        expected, why = device.expect_tuning(win.tuning_guard, str(dev),
                                             win.slot_count)
        if why is None:
            _permit, why = device.check_tuning(win.tuning_guard, expected,
                                               device.OP_VALUES, {"FF"})
        wb_report(SLOT=1)
        win._check_device()
        win._check_tuning_mode()
        win.tuning_switch.settle = 0
        return why

    def flush_failed_no_switch():
        """C4: changes pending before a slot or menu switch, not all
        written and read back as written: failed (the driver rejects
        FF), refused (bound to a state seen to change since), partly (FF
        written, SHO rejected), read back otherwise or not read back.
        Each time: the switch isn't
        written, the slot or menu shown stays the one read, it isn't
        tried again later, nothing tells of a switch, and what was written
        stays (not set back)."""
        win.tuning_switch.settle = 0
        choices = {"slot": lambda: win.slot_dropdown.set_selected(1),     # slot 2
                   "menu": lambda: win.mode_switch.set_active(False)}     # Standard
        for how, choose in choices.items():
            for case in ("failed", "refused", "partly", "read back otherwise",
                         "not read back"):
                ff = other_ff()
                sho = next(v for v in (30, 50, 70, 90)
                           if v != win.device_values.get("SHO"))
                win.writable = False
                win.rows["FF"].set(ff, silent=False)            # pending
                if case == "partly":
                    win.rows["SHO"].set(sho, silent=False)
                win.writable = True
                if case == "refused":
                    seen_away_and_back(SLOT=2)  # what FF is bound to is stale
                other = next(v for v in (40, 60, 80) if v != ff)
                if case == "failed":
                    drv.fail["FF"] = errno.EINVAL
                elif case == "partly":
                    drv.fail["SHO"] = errno.EINVAL
                elif case == "read back otherwise":
                    drv.otherwise["FF"] = str(other)
                elif case == "not read back":
                    drv.otherwise["FF"] = "unreadable"
                pending = dict(win.pending)
                mark = drv.mark()
                try:
                    choose()
                finally:
                    drv.fail.clear()
                    drv.otherwise.clear()
                values = [(a, t) for _f, a, t in drv.writes[mark:] if a not in _SWITCHES]
                switched = [(a, t) for _f, a, t in drv.writes[mark:] if a in _SWITCHES]
                expected = {"failed": [("FF", str(ff))], "refused": [],
                            "partly": [("FF", str(ff)), ("SHO", str(sho))],
                            "read back otherwise": [("FF", str(ff))],
                            "not read back": [("FF", str(ff))]}[case]
                not_switched = ("Not switched: the changes made before weren't all "
                                "read back as written. Switch again if you still "
                                "want to.")
                told = {"failed": with_hold("Could not write: FF."),
                        "partly": with_hold("Written: FF. Could not write: SHO."),
                        "refused": window_module.refusal_text(
                            device.REFUSED_GENERATION),
                        "read back otherwise": not_switched,
                        "not read back": not_switched}[case]
                on_file = (dev / "FF").read_text().strip()
                kept = {"failed": on_file != str(ff), "refused": on_file != str(ff),
                        "partly": on_file == str(ff)
                        and win.device_values["FF"] == ff,
                        "read back otherwise": on_file == str(other)
                        and win.device_values["FF"] == other,
                        "not read back": on_file == "unreadable"
                        and win.device_values["FF"] is None}[case]
                check(switched == [] and values == expected and not held()
                      and win.device_values["SLOT"] == 1
                      and win.slot_dropdown.get_selected() == 0
                      and win.tuning_mode.advanced is True and shown() == (True, True)
                      and toast() == told and kept,
                      f"C4 {how}, {case}: no switch: {pending} {drv.writes[mark:]} "
                      f"{shown()} {toast()!r} {on_file}")
                win._cancel_pending()
                again = drv.mark()
                win._follow_switch()
                win._check_device()
                win._check_tuning_mode()
                check(drv.writes[again:] == [] and not held()
                      and win.device_values["SLOT"] == 1 and shown() == (True, True),
                      f"C4 {how}, {case}: not tried again later: {drv.writes[again:]}")
                if case == "not read back":
                    wb_report(FF=other)
                why = release_lock()
                check(why is None and win.device_values["SLOT"] == 1,
                      f"C4 {how}, {case}: let go by another slot: {why}")
    yield "changes not all written, no switch", flush_failed_no_switch

    def guard_missing():
        """C15: without the guard or without its switch state nothing is
        written (fail closed): no value, preset or switch."""
        p = held_preset("Held Smoke", {"FF": other_ff()})
        kept_guard, kept_follow = win.tuning_guard, win.tuning_switch
        try:
            for gone in ("tuning_guard", "tuning_switch"):
                setattr(win, gone, None)
                mark = drv.mark()
                win.rows["FF"].set(other_ff(), silent=False)
                win.flush_live()
                refused_value = toast() == window_module.refusal_text(
                    window_module.NO_GUARD)
                win._apply_preset(p, bound=win._capture_values())
                refused_preset = not_applied("Held Smoke", window_module.NO_GUARD)
                win.slot_dropdown.set_selected(1)
                win._observe_state()
                check(since(mark) == [] and not win.pending and refused_value
                      and refused_preset and win.active_preset != p
                      and win.device_values["SLOT"] == 1,
                      f"C15: without {gone}: nothing written: {since(mark)} {toast()!r}")
                win.tuning_guard, win.tuning_switch = kept_guard, kept_follow
        finally:
            win.tuning_guard, win.tuning_switch = kept_guard, kept_follow
    yield "no guard, nothing written", guard_missing

    def stale_after_a_state_seen():
        """C19: what the user started is bound when it is started; another
        slot, tuning menu or a wheelbase gone and back, seen meanwhile,
        refuses it, though the state is as before again. A window built
        anew without such a change refuses nothing."""
        base = held_preset("Held Base", {"FF": other_ff()})
        p = held_preset("Held Smoke", {"FF": 61})
        win._apply_preset(base, bound=win._capture_values())
        check(win.active_preset == base, "C19: a preset active to ask about")

        def unsaved_dialog(path):
            """A change by hand (unsaved, written, a value of neither
            preset), then path chosen: asked."""
            win.rows["FF"].set(next(v for v in (42, 44, 46, 48)
                                    if v != win.rows["FF"].get()), silent=False)
            win.flush_live()
            win._ask_apply_preset(path)
            return win._save_dialog

        def answer_discard():
            d = win._save_dialog
            if d is not None:
                d.emit("response", "discard")
                d.force_close()

        # A slot, then the tuning menu, seen there and back while asking
        for away in (dict(SLOT=2), dict(advanced_mode=0, SLOT="auto")):
            win._load_from_device()
            asking = unsaved_dialog(p)
            mark = drv.mark()
            seen_away_and_back(**away)
            answer_discard()
            check(asking is not None and since(mark) == [] and win.active_preset == base
                  and not_applied("Held Smoke", device.REFUSED_GENERATION),
                  f"C19: {away} there and back while asking: refused: "
                  f"{since(mark)} {toast()!r}")
        win._load_from_device()
        win.tuning_switch.settle = 0
        # A change by hand waiting to be written (live), and a preset
        # waiting for Apply
        ff = other_ff()
        win.rows["FF"].set(ff, silent=False)
        check(win.pending == {"FF": ff} and win._live_timer,
              "the live write is queued in the verified context")
        mark = drv.mark()
        seen_away_and_back(SLOT=2)
        win.flush_live()
        check(since(mark) == []
              and toast() == window_module.refusal_text(device.REFUSED_GENERATION),
              f"C19: a live change across another slot seen: {since(mark)} {toast()!r}")
        win._cancel_pending()
        win._load_from_device()
        win.writable = False
        win._apply_preset(p, bound=win._capture_values())
        placed = win._pending_preset is not None
        mark = drv.mark()
        seen_away_and_back(SLOT=2)
        next(w for w in walk(win.pending_bar) if isinstance(w, Gtk.Button)
             and w.get_label() == i18n._("Apply")).emit("clicked")
        check(placed and not since(mark) and not win.pending
              and win.preset_state not in ("applied", "pending", "checking"),
              f"C19: a preset waiting across another slot seen: not written: "
              f"{since(mark)} {win.preset_state}")
        win.writable = True
        win._cancel_pending()
        # Gone and plugged in again while asking: the old choice stays stale
        win._load_from_device()
        active = win.active_preset
        asking = unsaved_dialog(p if active != p else base)
        mark = drv.mark()
        glob = device.SYSFS_GLOB
        try:
            device.SYSFS_GLOB = str(scratch / "sysfs" / "none" / "*")
            win._detect_device()
        finally:
            device.SYSFS_GLOB = glob
        win._detect_device()
        answer_discard()
        check(asking is not None and win.device_path == str(dev) and since(mark) == []
              and win.active_preset == active,
              f"C19: connected again while asking: nothing written: {since(mark)}")
        # Built anew in another language, nothing seen changed: still bound
        win._cancel_pending()
        bound = win._capture_values()
        win.relocalize()
        mark = drv.mark()
        win._apply_preset(p, bound=bound)
        check(win.active_preset == p and (dev.name, "FF", "61") in since(mark),
              f"C19: the window built anew refuses nothing: {since(mark)} {toast()!r}")
    yield "stale after a state seen", stale_after_a_state_seen

    def sim_defaults_guarded():
        """C1: Sim Racing Defaults, the Apply of its tile as clicked:
        bound when clicked, written under the app's guard in one batch,
        each setting once, as shown; refused while a switch is held and
        while a failed write may linger (H1), told so, and never applied
        later for such a click."""
        from understeer.settings import SIM_DEFAULTS
        def defaults_button():
            return next(b for tile in walk(win.presets_box)
                        if tile.has_css_class("preset-tile")
                        and any(isinstance(w, Gtk.Label)
                                and w.get_label() == "Sim Racing Defaults"
                                for w in walk(tile))
                        for b in walk(tile)
                        if isinstance(b, Gtk.Button) and b.get_label() == "Apply")

        button = defaults_button()
        permits = []
        real_write = window_module.write_tuning

        def recording(permit, values):
            guard = win.tuning_guard
            permits.append((permit.guard is guard and permit.op == device.OP_VALUES,
                            permit.expectation.observed == guard.observed,
                            permit.expectation.slot, dict(values)))
            return real_write(permit, values)
        window_module.write_tuning = recording
        try:
            mark = drv.mark()
            drv.otherwise["FF"] = "65"
            try:
                button.emit("clicked")
            finally:
                drv.otherwise.pop("FF")
            asked = [(a, str(win.rows[a].get()) if a != "FF" else str(v))
                     for a, v in SIM_DEFAULTS.items()
                     if a in win.rows and win.rows[a].row.get_sensitive()]
            check(since(mark) == [(dev.name, a, v) for a, v in asked]
                  and permits == [(True, True, 1, {a: int(v) for a, v in asked})]
                  and win.device_values["FF"] == win.rows["FF"].get() == 65
                  and not win.pending and not win._live_timer
                  and toast() == "Sim Racing Defaults — Written, read back otherwise: FF",
                  f"C1: mismatch at the real Apply button: {since(mark)} {toast()!r}")
            permits.clear()
            # A valid click: written as bound, read back as written
            mark = drv.mark()
            button.emit("clicked")
            asked = [(a, str(win.rows[a].get())) for a in SIM_DEFAULTS
                     if a in win.rows and win.rows[a].row.get_sensitive()]
            check(asked and since(mark) == [(dev.name, a, v) for a, v in asked]
                  and permits == [(True, True, 1, {a: int(v) for a, v in asked})]
                  and all((dev / a).read_text().strip() == v for a, v in asked)
                  and all(win.device_values[a] == int(v) for a, v in asked)
                  and not win.pending and toast() == (
                      "Sim Racing Defaults — The driver accepted the changes and readback matched."),
                  f"C1: sim defaults written under the guard: {since(mark)} "
                  f"{permits} {toast()!r}")
            # While a switch is held: refused, told, never caught up
            n = len(permits)
            mark = drv.mark()
            win.tuning_switch.settle = 0
            win.slot_dropdown.set_selected(1)               # slot 2
            button.emit("clicked")
            check(held() and since(mark) == [(dev.name, "SLOT", "2")]
                  and len(permits) == n and not win.pending
                  and win.tuning_status.get_visible() and not win.apply_btn.get_sensitive(),
                  f"C1: refused while held: {since(mark)} {toast()!r}")
            # The slot can't be read meanwhile: the switch can't be followed,
            # told once (V-6b), still held, nothing written
            wb_report(SLOT="unreadable")
            win._follow_switch()
            check(held() and since(mark) == [(dev.name, "SLOT", "2")]
                  and len(permits) == n and toast() == V6B_UNREADABLE,
                  f"C1: held, not readable (V-6b): {since(mark)} {toast()!r}")
            wb_report(SLOT=2)
            win._follow_switch()
            win.slot_dropdown.set_selected(0)               # slot 1
            wb_report(SLOT=1)
            win._follow_switch()
            win._check_device()
            check(not held() and win.device_values["SLOT"] == 1
                  and since(mark) == [(dev.name, "SLOT", "2"), (dev.name, "SLOT", "1")]
                  and len(permits) == n,
                  f"C1: not applied once let go: {since(mark)}")
            # While a failed write may linger (H1): refused, told, never
            # applied once the lock is let go
            from understeer.ui import presets as presets_module
            check(window_module.failed_write_note() == V1_HOLD_NOTE
                  and presets_module.desktop_hold_note() == V2_DESKTOP_NOTE
                  and window_module.refusal_text(device.REFUSED_LOCKED) == V3_LOCKED
                  and window_module.refusal_text(device.REFUSED_BUSY) == V4_BUSY,
                  "C1: the texts of the guard are the binding ones (V-1 to V-4)")
            mark = drv.mark()
            failed_ff = other_ff()
            drv.fail["FF"] = errno.EINVAL
            try:
                win.rows["FF"].set(failed_ff, silent=False)
                win.flush_live()
            finally:
                drv.fail.clear()
            check(since(mark) == [(dev.name, "FF", str(failed_ff))]
                  and toast() == "Could not write: FF. " + V1_HOLD_NOTE,
                  f"C1: failed from write() on, V-1: {since(mark)} {toast()!r}")
            check(win.tuning_status.get_visible()
                  and win.tuning_status.get_label() == V1_HOLD_NOTE,
                  f"C1: the lock stays told: {win.tuning_status.get_label()!r}")
            n = len(permits)
            mark = drv.mark()
            button.emit("clicked")
            check(since(mark) == [] and len(permits) == n,
                  "the retired Apply button cannot act after switching slots")
            defaults_button().emit("clicked")
            check(since(mark) == [] and len(permits) == n and not win.pending
                  and toast() == window_module.refusal_text(device.REFUSED_LOCKED)
                  and toast() == V3_LOCKED,
                  f"C1: refused while locked: {since(mark)} {toast()!r}")
            # Both locks (E2, G3): the lock of the values doesn't block a
            # slot switch itself; while that switch is held every value write
            # is refused as held (V-4); let go as it is regularly (the
            # wheelbase reports it), the lock stays while slot and menu are as
            # they were when the write failed (V-3); nothing is written
            win.tuning_switch.settle = 0
            win.slot_dropdown.set_selected(1)               # slot 2
            check(held() and since(mark) == [(dev.name, "SLOT", "2")],
                  f"C1: a slot switch under the lock of the values: {since(mark)}")
            defaults_button().emit("clicked")
            check(held() and since(mark) == [(dev.name, "SLOT", "2")]
                  and len(permits) == n and win.tuning_status.get_visible(),
                  f"C1: lock and switch held, V-4: {since(mark)} {toast()!r}")
            wb_report(SLOT=2)
            win._follow_switch()
            win.slot_dropdown.set_selected(0)               # slot 1
            wb_report(SLOT=1)
            win._follow_switch()
            win._check_device()
            defaults_button().emit("clicked")
            check(not held() and win.device_values["SLOT"] == 1
                  and since(mark) == [(dev.name, "SLOT", "2"), (dev.name, "SLOT", "1")]
                  and len(permits) == n and toast() == V3_LOCKED,
                  f"C1: the lock stays after the switch let go, V-3: "
                  f"{since(mark)} {toast()!r}")
            mark = drv.mark()
            why = release_lock()
            win._follow_switch()
            win._check_device()
            check(why is None and since(mark) == [] and len(permits) == n,
                  f"C1: not applied once the lock is let go: {why} {since(mark)}")
            # --- BETA5-5b.2b. A value write that failed before write() (the
            # open to write fails, nothing reaches the driver): told as
            # failed, but without V-1, and no lock is set: the next write
            # is made (a value write of its own, no lock lifted before)
            mark = drv.mark()
            opened = len(drv.open_failed)
            drv.fail_open["FF"] = errno.EACCES
            try:
                win.rows["FF"].set(other_ff(), silent=False)
                win.flush_live()
            finally:
                drv.fail_open.clear()
            check(since(mark) == [] and drv.open_failed[opened:] == ["FF"]
                  and not win.pending and toast() == "Could not write: FF.",
                  f"C1: failed before write(): no V-1: {since(mark)} "
                  f"{drv.open_failed[opened:]} {toast()!r}")
            next_ff = other_ff()
            win.rows["FF"].set(next_ff, silent=False)
            win.flush_live()
            check(since(mark) == [(dev.name, "FF", str(next_ff))]
                  and drv.open_failed[opened:] == ["FF"]
                  and V1_HOLD_NOTE not in toast()
                  and (dev / "FF").read_text().strip() == str(next_ff),
                  f"C1: no lock after a failure before write(): {since(mark)} "
                  f"{toast()!r}")
            # A batch of two: FF written (write() called), SHO fails before
            # write(): no V-1 for it, the write of FF as it was
            mark = drv.mark()
            opened = len(drv.open_failed)
            sho_a = next(v for v in (30, 50, 70, 90)
                         if v != win.device_values.get("SHO"))
            ff_a = other_ff()
            drv.fail_open["SHO"] = errno.EACCES
            try:
                win.rows["FF"].set(ff_a, silent=False)
                win.rows["SHO"].set(sho_a, silent=False)
                win.flush_live()
            finally:
                drv.fail_open.clear()
            check(since(mark) == [(dev.name, "FF", str(ff_a))]
                  and drv.open_failed[opened:] == ["SHO"] and not win.pending
                  and toast() == "Written: FF. Could not write: SHO.",
                  f"C1: FF written, SHO before write(): no V-1: {since(mark)} "
                  f"{drv.open_failed[opened:]} {toast()!r}")
            sho_b = next(v for v in (30, 50, 70, 90)
                         if v not in (win.device_values.get("SHO"), sho_a))
            win.rows["SHO"].set(sho_b, silent=False)
            win.flush_live()
            check(since(mark) == [(dev.name, "FF", str(ff_a)),
                                  (dev.name, "SHO", str(sho_b))]
                  and V1_HOLD_NOTE not in toast(),
                  f"C1: no lock after that either: {since(mark)} {toast()!r}")
            # No readable baseline (synthetic: the slot of the folder can't be
            # read right after the failed write): the lock stays for good,
            # also after a regular switch (V-3), while a switch stays allowed
            # and holds as usual (V-4). A guard of its own, so that the app's
            # isn't locked for the rest of the run; real device functions
            lone = device.TuningGuard()
            exp, why_e = device.expect_tuning(lone, str(dev), win.slot_count)
            permit, why_p = (device.check_tuning(lone, exp, device.OP_VALUES, {"FF"})
                             if exp is not None else (None, why_e))
            mark = drv.mark()
            lone_ff = other_ff()
            drv.fail["FF"] = errno.EINVAL
            drv.spoil["FF"] = ("SLOT", "unreadable\n")
            try:
                lone_result = device.write_tuning(permit, {"FF": lone_ff})
            finally:
                drv.fail.clear()
                drv.spoil.clear()
                wb_report(SLOT=1)
            check(why_e is None and why_p is None and lone_result.failed
                  and lone_result.attempted == ("FF",)
                  and since(mark) == [(dev.name, "FF", str(lone_ff))],
                  f"C1: no baseline: failed from write() on: {why_e} {why_p} "
                  f"{lone_result} {since(mark)}")
            exp2, why_e2 = device.expect_tuning(lone, str(dev), win.slot_count)
            _p, locked = (device.check_tuning(lone, exp2, device.OP_VALUES, {"FF"})
                          if exp2 is not None else (None, why_e2))
            slot_permit, why_s = (device.check_tuning(lone, exp2, device.OP_SLOT,
                                                      {"SLOT"}, 2)
                                  if exp2 is not None else (None, why_e2))
            change = device.SlotChange.start(slot_permit)
            _p, busy = (device.check_tuning(lone, exp2, device.OP_VALUES, {"FF"})
                        if exp2 is not None else (None, why_e2))
            wb_report(SLOT=2)
            change.poll()
            let_go = lone.release(change, folder=str(dev))
            exp3, why_e3 = device.expect_tuning(lone, str(dev), win.slot_count)
            _p, locked_after = (device.check_tuning(lone, exp3, device.OP_VALUES,
                                                    {"FF"})
                                if exp3 is not None else (None, why_e3))
            wb_report(SLOT=1)
            win._check_device()
            check(locked == device.REFUSED_LOCKED
                  and window_module.refusal_text(locked) == V3_LOCKED
                  and why_s is None and change.result.written == ("SLOT",)
                  and busy == device.REFUSED_BUSY
                  and window_module.refusal_text(busy) == V4_BUSY
                  and let_go is None and change.state == device.CHANGE_CONFIRMED
                  and locked_after == device.REFUSED_LOCKED
                  and window_module.refusal_text(locked_after) == V3_LOCKED
                  and since(mark) == [(dev.name, "FF", str(lone_ff)),
                                      (dev.name, "SLOT", "2")],
                  f"C1: no baseline: {locked} {why_s} {busy} {let_go} "
                  f"{locked_after} {since(mark)}")
            # A switch whose write failed: before write() it isn't held and
            # the words stay as they were; from write() on it is held and
            # told so (V-5a, V-5b), let go as it is regularly
            win.tuning_switch.settle = 0
            mark = drv.mark()
            opened = len(drv.open_failed)
            drv.fail_open["SLOT"] = errno.EACCES
            try:
                win.slot_dropdown.set_selected(1)           # slot 2
            finally:
                drv.fail_open.clear()
            check(not held() and since(mark) == []
                  and drv.open_failed[opened:] == ["SLOT"]
                  and toast() == "Could not switch slot",
                  f"C1: slot switch failed before write(): not held, as told "
                  f"before: {held()} {since(mark)} {toast()!r}")
            win.tuning_switch.settle = 0
            drv.fail_open["advanced_mode"] = errno.EACCES
            try:
                win.mode_switch.set_active(False)
            finally:
                drv.fail_open.clear()
            check(not held() and since(mark) == []
                  and drv.open_failed[opened:] == ["SLOT", "advanced_mode"]
                  and toast() == "Could not switch the tuning menu"
                  and shown() == (True, True),
                  f"C1: menu switch failed before write(): not held, as told "
                  f"before: {held()} {since(mark)} {toast()!r} {shown()}")
            for attr, choose, told in (
                    ("SLOT", lambda: win.slot_dropdown.set_selected(1),
                     V5A_SLOT_HELD),
                    ("advanced_mode", lambda: win.mode_switch.set_active(False),
                     V5B_MODE_HELD)):
                win.tuning_switch.settle = 0
                mark = drv.mark()
                drv.fail[attr] = errno.EIO
                try:
                    choose()
                finally:
                    drv.fail.clear()
                asked = "2" if attr == "SLOT" else "0"
                check(held() and since(mark) == [(dev.name, attr, asked)]
                      and toast() == told,
                      f"C1: {attr} switch failed from write() on: held, "
                      f"V-5: {held()} {since(mark)} {toast()!r}")
                wb_report(SLOT=2)
                win._follow_switch()
                wb_report(SLOT=1)
                win._check_device()
                win._check_tuning_mode()
                win.tuning_switch.settle = 0
                check(not held() and win.device_values["SLOT"] == 1
                      and shown() == (True, True)
                      and since(mark) == [(dev.name, attr, asked)],
                      f"C1: {attr} switch failed: let go as usual, nothing "
                      f"else written: {held()} {since(mark)} {shown()}")
        finally:
            window_module.write_tuning = real_write
    yield "sim defaults under the guard", sim_defaults_guarded

    def another_language_bound_before():
        """C19, part 1: an expectation bound now, then another language
        (the window built anew, after this step)."""
        held_kept["language"] = config.get_setting("language")
        held_kept["observed"] = win.tuning_guard.observed
        held_kept["bound"] = win._capture_values()
        check(held_kept["bound"][1] is None, f"bound: {held_kept['bound']}")
        win._set_language("de")
    yield "bound, then another language", another_language_bound_before

    def rebuilt_keeps_what_was_bound():
        """C19: the window built anew in German and another window made
        and closed, nothing seen changed: what was bound before isn't
        stale, the preset is applied with it."""
        check(any(isinstance(w, Gtk.Label) and w.get_label() == "Sim-Racing-Standardwerte"
                  for w in walk(win.presets_box)), "built anew in German")
        other = window_module.TunerWindow(application=win.get_application())
        try:
            check(other.tuning_guard is win.tuning_guard, "the new window, the same guard")
        finally:
            other.shut_down()
            other.destroy()
            win._listen_for_refusals()
        ff = other_ff()
        p = held_preset("Held Rebuilt", {"FF": ff})
        mark = drv.mark()
        win._apply_preset(p, bound=held_kept.pop("bound"))
        check(win.tuning_guard.observed == held_kept.pop("observed")
              and win.active_preset == p and since(mark) == [(dev.name, "FF", str(ff))],
              f"C19: built anew, nothing seen changed: applied: {since(mark)}")
    yield "built anew, still bound", rebuilt_keeps_what_was_bound

    def held_then_another_language():
        """C14, part 1: a slot switch held, then another language."""
        win.tuning_switch.settle = 0
        held_kept["mark"] = drv.mark()
        win.slot_dropdown.set_selected(1)               # slot 2
        check(held() and since(held_kept["mark"]) == [(dev.name, "SLOT", "2")],
              "held before the language changes")
        win._set_language("en")
    yield "held, then another language", held_then_another_language

    def held_in_a_window_made_anew():
        """C14: still held after the language changed (the window built
        anew by it), in another window made meanwhile (nothing chosen
        there is written) and in the background; let go there by the
        report only; nothing written but the one switch."""
        mark = held_kept.pop("mark")
        one = [(dev.name, "SLOT", "2")]
        check(held() and since(mark) == one
              and any(isinstance(w, Gtk.Label) and w.get_label() == "Sim Racing Defaults"
                      for w in walk(win.presets_box))
              and not win.slot_dropdown.get_sensitive()
              and not win.mode_row.get_sensitive(),
              f"C14: held after the language changed: {since(mark)}")
        other = window_module.TunerWindow(application=win.get_application())
        try:
            ff = other.rows["FF"].get()
            check(not other.slot_dropdown.get_sensitive()
                  and not other.mode_row.get_sensitive(),
                  "C14: a window made anew shows it held")
            other.slot_dropdown.set_selected(2)         # slot 3
            other.mode_switch.set_active(False)
            other.rows["FF"].set(ff + 1 if ff < 100 else ff - 1, silent=False)
            other.flush_live()
            check(held() and since(mark) == one and not other.pending,
                  f"C14: nothing written from the new window: {since(mark)}")
        finally:
            other.shut_down()
            other.destroy()
            win._listen_for_refusals()
        win.go_to_background(announce=False)
        win._follow_switch()
        check(held() and since(mark) == one, "C14: held in the background")
        wb_report(SLOT=2)
        win._follow_switch()
        check(not held() and win.device_values["SLOT"] == 2,
              "C14: let go in the background by the report")
        win.show_again()
        win.slot_dropdown.set_selected(0)               # slot 1
        wb_report(SLOT=1)
        win._follow_switch()
        check(not held() and win.device_values["SLOT"] == 1
              and since(mark) == one + [(dev.name, "SLOT", "1")],
              f"C14: back on slot 1, nothing else written: {since(mark)}")
        language = held_kept.pop("language")
        if language != "en":
            win._set_language(language)     # as before these steps
    yield "held in a window made anew", held_in_a_window_made_anew

    def held_presets_gone():
        active, values, before = held_kept.pop("before")
        win._apply_values(before)
        win._set_active_preset(active, values)
        for path in held_kept.pop("presets", []):
            path.unlink(missing_ok=True)
        win._presets_changed()
        check(all(win.device_values[a] == v for a, v in before.items())
              and win.active_preset == active,
              f"the preset and the values of before again: {before}")
        check(not held() and win.device_values["SLOT"] == 1
              and win.tuning_mode.advanced is True, "slot 1, Advanced, nothing held")
    yield "guard steps cleaned up", held_presets_gone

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
        """A known attribute can disappear without the device changing."""
        kept = mode_file.read_text()
        last = win.tuning_mode.current
        mode_file.unlink()
        try:
            win._check_capabilities()
            check(win.mode_row.get_visible() and not win.mode_switch.get_sensitive()
                  and not win.capabilities.has(capabilities.ADVANCED_MODE)
                  and "Last known mode:" in win.mode_row.get_subtitle(),
                  "missing capability, with a visibly historical mode")
            check(win.tuning_mode.path == str(mode_file)
                  and win.tuning_mode.poll() is None and win.tuning_mode.current is None
                  and win.tuning_mode.advanced is last,
                  "missing attribute has no current mode for the known folder")
            mark, before = drv.mark(), (dev / "FF").read_text()
            ff = win.rows["FF"].get()
            win.rows["FF"].set(ff + 1 if ff < 100 else ff - 1, silent=False)
            win.flush_live()
            check(since(mark) == [] and not win.pending
                  and (dev / "FF").read_text() == before,
                  f"nothing written without advanced_mode: {since(mark)}")
        finally:
            mode_file.write_text(kept)
            win._check_capabilities()
        check(win.mode_row.get_visible() and win.tuning_mode.current is last,
              "back with the same advanced_mode")
    yield "driver without tuning mode", driver_without_mode

    def mode_freshness_and_pending():
        mark = drv.mark()
        opened = len(drv.opened)
        mode = win.tuning_mode.current
        slot = (dev / "SLOT").read_text().strip()
        ff = int((dev / "FF").read_text())
        new_ff = ff + 1 if ff < 100 else ff - 1
        new_slot = 3 if slot == "2" else 2
        if not mode:
            new_slot = 1 if slot == "auto" else "auto"
        cancel, load_device, notify = win._cancel_pending, win._load_from_device, win._notify
        cancellations, reloads, messages = [], [], []
        read_failure_message = i18n._("Unapplied changes were discarded because the tuning "
                                      "menu mode could not be read.")

        def cancel_pending():
            cancellations.append(dict(win.pending))
            cancel()

        def load():
            reloads.append(True)
            load_device()

        def tell(text, *args):
            messages.append(text)
            notify(text, *args)

        win._cancel_pending, win._load_from_device, win._notify = cancel_pending, load, tell
        try:
            win._set_setting("FF", new_ff)
            check(win.pending == {"FF": new_ff} and win._live_timer,
                  "a genuine live write is waiting before the mode is lost")
            observed = dict(win.value_states)
            wb_report(advanced_mode="00")
            win._check_device()
            check(not win.pending and not win._live_timer and win._values_expected is None
                  and win._read_context is None and win._slot_unsure
                  and win.value_states == observed and win.rows["FF"].baseline is None,
                  "one context loss drops the pending write without faking tile observations")
            check(win.mode_row.get_visible() and not win.mode_switch.get_sensitive()
                  and not win.slot_dropdown.get_sensitive() and not win._slot_list
                  and not win.undo_btn.get_sensitive() and not win.apply_btn.get_sensitive()
                  and not win.rows["FF"].row.is_sensitive()
                  and "Last known mode:" in win.mode_row.get_subtitle()
                  and win.status_label.get_label() != "In sync with the driver",
                  "unknown mode is labelled, and dependent controls are disabled")
            win._on_mode_chosen(not mode)
            win._on_slot_selected()
            win.rows["FF"].revert()
            win._undo_all()
            win.apply_btn.emit("clicked")
            win._check_device()
            check(cancellations == [{"FF": new_ff}] and not reloads
                  and messages == [read_failure_message]
                  and not since(mark) and not win.pending,
                  "a repeated failure and programmatic actions cause no retry or extra cleanup")

            settle = win.tuning_switch.settle
            wb_report(advanced_mode=int(mode), FF=ff)
            win.lookup_action("reload").activate(None)
            check(win.tuning_mode.current is mode and win.slot_dropdown.get_sensitive()
                  and win.rows["FF"].baseline == ff and len(reloads) == 1
                  and win.tuning_switch.settle == settle
                  and messages == [read_failure_message] and not win.pending
                  and win._values_expected is None and not win._live_timer
                  and not since(mark) and len(drv.opened) == opened,
                  "same mode recovers after one fresh read, without a change message or a write")

            wb_report(advanced_mode="+1")
            win._check_device()
            wb_report(advanced_mode=int(mode), SLOT=new_slot)
            win._check_device()
            check(len(reloads) == 2 and messages[-1].startswith("Slot changed on the wheelbase")
                  and win.device_values["SLOT"] == (0 if new_slot == "auto" else new_slot)
                  and not since(mark), "a changed slot is reported as a slot change")

            wb_report(advanced_mode="auto")
            win._check_device()
            wb_report(advanced_mode=int(not mode), SLOT=1)
            win.lookup_action("reload").activate(None)
            win._check_device()
            check(win.tuning_mode.current is not mode and win.tuning_mode.current is not None
                  and len(reloads) == 3
                  and sum(text.startswith("Tuning menu changed on the wheelbase")
                          for text in messages) == 1
                  and messages.count(read_failure_message) == 1 and not win.pending
                  and not since(mark) and len(drv.opened) == opened,
                  "another mode is followed exactly once, with no switch write")
        finally:
            del win._cancel_pending, win._load_from_device, win._notify
            wb_report(advanced_mode=int(mode), SLOT=slot, FF=ff)
            win._check_device()
            win.tuning_switch.settle = 0
    yield "mode freshness and local pending changes", mode_freshness_and_pending

    def mode_freshness_of_preset():
        name = "Mode Freshness Fixture"
        path = config.preset_path(name)
        if os.path.lexists(path):
            raise AssertionError(f"not a fresh preset fixture: {path}")
        mode = win.tuning_mode.current
        ff = int((dev / "FF").read_text())
        value = ff + 1 if ff < 100 else ff - 1
        active = (win.active_preset, dict(win.active_values), win.preset_state,
                  dict(win.preset_adjusted))
        writable, unwritten = win.writable, win._preset_unwritten
        mark = drv.mark()
        config.write_preset(path, name, {"FF": value})
        original = path.read_bytes()
        try:
            win.writable = False
            win._apply_preset(path, bound=win._capture_values())
            complete_preset_readback()
            check(win.pending == {"FF": value} and win._pending_preset is not None
                  and win.preset_state == "pending", "the preset is waiting for Apply")
            wb_report(advanced_mode="auto")
            win._check_device()
            win.relocalize(flush=False)
            check(win.active_preset == path and win.preset_state == "unconfirmed"
                  and win.tuning_mode.current is None and win.tuning_mode.advanced is mode
                  and not win.pending and win._pending_preset is None
                  and win._confirmed_here is None and not win.apply_btn.get_sensitive(),
                  "the unknown mode survives a rebuild without rearming Apply")
            wb_report(advanced_mode=int(mode))
            win._check_device()
            win.apply_btn.emit("clicked")
            check(win.active_preset == path and win.preset_state == "unconfirmed"
                  and win._confirmed_here is None and not win.pending
                  and path.read_bytes() == original and not since(mark),
                  "same-mode recovery keeps selection, with no stale confirmation or write")

            win.writable = True
            win._apply_preset(path, bound=win._capture_values())
            complete_preset_readback()
            check(win._confirmed_here is not None and win.preset_state == "applied",
                  "a new regular Apply can confirm the preset")
            mark_after_apply = drv.mark()
            wb_report(advanced_mode="auto")
            win._check_device()
            win.relocalize(flush=False)
            wb_report(advanced_mode=int(mode))
            win._check_device()
            check(win.active_preset == path and win.preset_state == "unconfirmed"
                  and win._confirmed_here is None and not win._slot_confirmed
                  and path.read_bytes() == original and not since(mark_after_apply),
                  "a confirmed preset loses confirmation across the gap and rebuild")
        finally:
            win.writable = writable
            wb_report(advanced_mode=int(mode), FF=ff)
            win._check_device()
            win._load_from_device()
            win._set_active_preset(*active)
            win._preset_unwritten = unwritten
            path.unlink()
            win._presets_changed()
    yield "mode freshness of a preset waiting for Apply", mode_freshness_of_preset

    def advanced_auto_read_only():
        """Advanced Auto, read on the wheelbase or reached by the app's own
        switches, is a valid state whose values are read only (RT.6a): it
        is shown, the slot menu and the mode switch stay usable, and a slot
        or mode chosen is one regular, guarded write. (Formerly the guarded
        app slot recovery of RT.4.)"""
        old_mode, old_slot = win.tuning_mode.current, win.device_values["SLOT"]
        ff = int((dev / "FF").read_text())

        def read_only_shown(what):
            check(not held() and win.tuning_mode.current is True
                  and win.device_values["SLOT"] == 0
                  and win.slot_dropdown.get_sensitive()
                  and win.tuning_status.get_wrap() and win.tuning_status.get_visible()
                  and "Auto is selected" in win.tuning_status.get_label()
                  and not win.apply_btn.get_sensitive() and not win.undo_btn.get_sensitive()
                  and not win.lookup_action("apply-preset").get_enabled()
                  and all(not r.row.get_sensitive() and r.has_value
                          for r in win.rows.values()),
                  what)
        try:
            wb_report(advanced_mode=1, SLOT="auto")
            win._check_device()
            read_only_shown("Advanced Auto observed: a valid state, shown, read only")
            label = win.tuning_status
            narrow = label.measure(Gtk.Orientation.VERTICAL, 220)[0]
            wide = label.measure(Gtk.Orientation.VERTICAL, 900)[0]
            check(narrow > wide > 0, "the full status wraps at a narrow width")
            wb_report(advanced_mode=1, SLOT=2)
            win._check_device()
            win.tuning_switch.settle = 0
            mark = drv.mark()
            win._on_mode_chosen(False)
            wb_report(advanced_mode=0, SLOT="auto")
            win._check_device()
            win._follow_switch()
            check(not held() and win.tuning_mode.current is False,
                  "Standard Auto reached by a regular mode switch, let go")
            win.tuning_switch.settle = 0
            win._on_mode_chosen(True)
            wb_report(advanced_mode=1, SLOT="auto")
            for _ in range(3):
                win._check_device()
                win._follow_switch()
            read_only_shown("Standard Auto to Advanced Auto: a regular switch, let go")
            win._set_setting("FF", ff - 1 if ff else 1)
            win.apply_btn.emit("clicked")
            win.undo_btn.emit("clicked")
            check(not win.pending and not win._live_timer
                  and since(mark) == [(dev.name, "advanced_mode", "0"),
                                      (dev.name, "advanced_mode", "1")],
                  "nothing queued or written for values on Auto: the two mode writes only")
            win.slot_dropdown.set_selected(win._slot_list.index(2))
            check(held() and not win.slot_dropdown.get_sensitive()
                  and not win.pending and not win._live_timer
                  and since(mark) == [(dev.name, "advanced_mode", "0"),
                                      (dev.name, "advanced_mode", "1"),
                                      (dev.name, "SLOT", "2")],
                  "two requested mode writes and exactly one requested slot write")
            wb_report(SLOT=2, FF=ff)
            real_read = win._read_state

            def racing_read(attr_id):
                result = real_read(attr_id)
                if attr_id == "FF":
                    wb_report(SLOT=3)
                return result

            win._read_state = racing_read
            try:
                win._check_device()
            finally:
                del win._read_state
            check(held() and win.rows["FF"].baseline is None
                  and not win.rows["FF"].row.is_sensitive(),
                  "a different post-read probe keeps the guard and rejects the baselines")
            wb_report(SLOT=2, FF=ff)
            win._check_device()
            check(not held() and win.device_values["SLOT"] == 2
                  and win.rows["FF"].baseline == ff and win.rows["FF"].row.get_sensitive(),
                  "a fresh full read restores ordinary controls and baselines")
        finally:
            wb_report(advanced_mode=int(old_mode), SLOT=old_slot or "auto", FF=ff)
            win._check_device()
            win.tuning_switch.settle = 0
    yield "Advanced Auto is a valid read-only state", advanced_auto_read_only

    def auto_presets_tray_games_pending():
        """RT.6a: on Auto, in either menu, no preset reaches the wheelbase:
        chosen in the window or in the tray, or started for a game it is
        told once, never tried again, nothing queued, written or marked as
        confirmed; a preset can still be saved from the values read; changes
        waiting are written first when the app leaves a slot for Auto, and
        dropped, told, when the wheelbase goes to Auto on its own."""
        path = config.preset_path("Auto Fixture")
        saved = config.preset_path("Auto Saved Fixture")
        for fixture in (path, saved):
            if os.path.lexists(fixture):
                raise AssertionError(f"not a fresh preset fixture: {fixture}")
        old_mode, old_slot = win.tuning_mode.current, win.device_values["SLOT"]
        ff = int((dev / "FF").read_text())
        value = ff + 1 if ff < 100 else ff - 1
        real_running, real_watch = games.running_games, win._game_watch
        games_before, running = win.games_page.games, set()
        writable, unwritten = win.writable, win._preset_unwritten
        active = (win.active_preset, dict(win.active_values), win.preset_state,
                  dict(win.preset_adjusted))
        notes, desktop, tray_told = [], [], []
        config.write_preset(path, "Auto Fixture", {"FF": value})
        try:
            win._presets_changed()
            win._notify = lambda *a, **k: notes.append(a[0])
            win._desktop_notify = lambda *a, **k: desktop.append(a)
            win._notify_tray_preset = lambda *a, **k: tray_told.append(a)
            for mode, names in ((True, ["Auto", "Slot 1", "Slot 2", "Slot 3", "Slot 4",
                                        "Slot 5"]), (False, ["Auto", "Custom"])):
                wb_report(advanced_mode=int(mode), SLOT="auto", FF=ff)
                win._check_device()
                win.tuning_switch.settle = 0
                win._check_tuning_mode()
                what = "Advanced" if mode else "Standard"
                check(not held() and win.tuning_mode.current is mode
                      and win.device_values["SLOT"] == 0
                      and menu() == (names, 0) and win.slot_dropdown.get_sensitive()
                      and not win.apply_preset_action.get_enabled(),
                      f"{what} Auto: valid, listed first, the menu usable, "
                      f"presets off: {menu()}")
                check(win.get_application().tray._presets_enabled is False,
                      f"{what} Auto: presets off in the tray")
                check(not win.undo_action.get_enabled()
                      and not win.apply_defaults_action.get_enabled()
                      and not win.apply_btn.get_sensitive()
                      and not win.undo_btn.get_sensitive(),
                      f"{what} Auto: Undo, Defaults and Apply off")
                # the window started while the wheelbase is on Auto
                started = window_module.TunerWindow(application=win.get_application())
                try:
                    check(started.device_values.get("SLOT") == 0
                          and started.tuning_mode.current is mode
                          and not started._context_blocked() and started._values_read_only()
                          and not started.apply_preset_action.get_enabled()
                          and all(not r.row.get_sensitive() and r.has_value
                                  for r in started.rows.values()),
                          f"{what} Auto: a window started on Auto shows it, read only")
                finally:
                    started.destroy()
                mark = drv.mark()
                notes.clear()
                win._apply_preset(path, bound=win._capture_values())
                check(since(mark) == [] and not win.pending
                      and win.active_preset == active[0]
                      and win.preset_state == active[2]
                      and len(notes) == 1
                      and notes[0].startswith("Preset “Auto Fixture” was not applied.")
                      and "Auto is selected" in notes[0],
                      f"{what} Auto: chosen in the window, told once, nothing written: {notes}")
                notes.clear()
                win._ask_apply_preset(path, bound=win._capture_values())
                check(since(mark) == [] and len(notes) == 1
                      and "Auto is selected" in notes[0],
                      f"{what} Auto: asked for, told, nothing written: {notes}")
                # chosen in the tray, in the background
                win._in_background = True
                notes.clear()
                win._apply_preset(path)
                win._in_background = False
                check(len(tray_told) == 1 and tray_told[0][0] == "Auto Fixture"
                      and tray_told[0][1] == "refused" and since(mark) == [],
                      f"{what} Auto: chosen in the tray, told on the desktop: {tray_told}")
                tray_told.clear()
                # a game starts while on Auto: told once, a regular start
                win._game_watch = games.StartWatch(gone_seconds=0)
                games.running_games = lambda: set(running)
                win.games_page.games = [dict(game="process:autosmoke", name="Auto Racer",
                                             preset=path.name, auto=True)]
                notes.clear()
                running.add("process:autosmoke")
                win._check_games()
                win._check_games()                      # still running: not again
                check(since(mark) == [] and len(notes) == 1
                      and notes[0].startswith("Preset “Auto Fixture” was not applied.")
                      and win._game_watch.running == {"process:autosmoke"},
                      f"{what} Auto: a game's preset told once, nothing written: {notes}")
                wb_report(SLOT=2 if mode else 1)        # chosen on the wheelbase
                win._check_device()
                win._check_games()
                told_again = [n for n in notes if n.startswith("Preset ")]
                check(since(mark) == [] and len(told_again) == 1,
                      f"never applied or told again for the same start, also on "
                      f"another slot: {notes}")
                running.clear()
                win._check_games()
                win.games_page.games = games_before
                wb_report(SLOT="auto")
                win._check_device()
                # saving from the values read stays possible, without a mark
                notes.clear()
                win._save_preset("Auto Saved Fixture")
                check(saved.exists() and notes == ["Preset “Auto Saved Fixture” saved"]
                      and win.active_preset == saved
                      and win.preset_state not in ("applied", "limited")
                      and not win.tray_preset_mark()[0],
                      f"{what} Auto: saved from the values read, nothing confirmed: "
                      f"{notes} {win.active_preset} {win.preset_state} {active[2]} "
                      f"{win.tray_preset_mark()} {saved.exists()}")
                saved_values = config.read_preset(saved)[1]
                check(saved_values.get("FF") == ff,
                      f"{what} Auto: the values read are those saved: {saved_values}")
                saved.unlink()
                win._set_active_preset(*active)
                win._presets_changed()
            # a held switch or state not read: no live values saved
            wb_report(advanced_mode=0, SLOT=1, FF=ff)
            win._check_device()
            win.tuning_switch.settle = 0
            win._check_tuning_mode()
            win.writable = False
            win.rows["FF"].set(value, silent=False)
            win.flush_live()
            check(win.pending == {"FF": value}, "Standard slot 1: a change waits for Apply")
            mark = drv.mark()
            win.slot_dropdown.set_selected(0)       # Auto of Standard, chosen in the menu
            check(since(mark) == [(dev.name, "FF", str(value)),
                                  (dev.name, "SLOT", "auto")]
                  and held() and not win.pending,
                  f"leaving a slot for Auto: pending written first, then one slot write: "
                  f"{since(mark)}")
            wb_report(SLOT="auto", FF=value)
            win._follow_switch()
            check(not held() and win.device_values["SLOT"] == 0
                  and not win.rows["FF"].row.get_sensitive()
                  and win.rows["FF"].baseline is None
                  and win.tuning_status.get_visible(),
                  "Auto reached by the app: valid, read only, no undo baseline")
            # back to slot 1, regularly
            mark = drv.mark()
            win.slot_dropdown.set_selected(win._slot_list.index(1))
            check(since(mark) == [(dev.name, "SLOT", "1")] and held(),
                  f"Auto to slot 1: one regular slot write: {since(mark)}")
            wb_report(SLOT=1)
            win._follow_switch()
            check(not held() and win.device_values["SLOT"] == 1
                  and win.rows["FF"].row.get_sensitive()
                  and win.rows["FF"].baseline == value,
                  "slot 1 again: writable, baseline taken from what was read")
            # the wheelbase goes to Auto on its own with a change waiting
            notes.clear()
            other = value + 1 if value < 100 else value - 1
            win.rows["FF"].set(other, silent=False)
            win.flush_live()
            check(win.pending == {"FF": other}, "slot 1: a change waits for Apply")
            mark = drv.mark()
            wb_report(SLOT="auto")
            win._check_device()
            check(since(mark) == [] and not win.pending and not win._live_timer
                  and win.device_values["SLOT"] == 0
                  and any("Unapplied changes were discarded" in n for n in notes),
                  f"changed on the wheelbase: pending dropped, told: {notes}")
            win._check_device()
            win._check_device()
            check(since(mark) == [] and not win.pending,
                  "nothing written or revived later")
            # a failed flush: no switch to Auto
            wb_report(SLOT=1, FF=value)
            win._check_device()
            mark = drv.mark()
            win.rows["FF"].set(ff, silent=False)
            win.flush_live()
            drv.fail["FF"] = errno.EIO
            try:
                win.slot_dropdown.set_selected(0)
            finally:
                drv.fail.pop("FF", None)
            check(since(mark) == [(dev.name, "FF", str(ff))] and not held()
                  and win.device_values["SLOT"] == 1,
                  f"a failed flush: not switched to Auto, SLOT not written: {since(mark)}")
            win._load_from_device()
            # a failed value write holds values back until another state is
            # read and written in: slot 2, written once, lifts it again
            wb_report(SLOT=2, FF=ff)
            win._check_device()
            win.rows["FF"].set(value, silent=False)
            win.flush_live()
            win.apply_btn.emit("clicked")
            win.rows["FF"].set(ff, silent=False)
            win.flush_live()
            win.apply_btn.emit("clicked")
            check(not win.pending and (dev / "FF").read_text().strip() == str(ff),
                  "the value lock of the failed write lifted by another slot")
            # a tile is not what a preset is made of: values read, not tiles
            check(all(r.has_value for r in win.rows.values()),
                  "the values of Auto stay shown")
        finally:
            for name in ("_notify", "_desktop_notify", "_notify_tray_preset"):
                win.__dict__.pop(name, None)
            win._in_background = False
            games.running_games = real_running
            win._game_watch = real_watch
            win.games_page.games = games_before
            win.writable = writable
            path.unlink(missing_ok=True)
            saved.unlink(missing_ok=True)
            wb_report(advanced_mode=int(old_mode), SLOT=old_slot or "auto", FF=ff)
            win._check_device()
            win._load_from_device()
            win._set_active_preset(*active)
            win._preset_unwritten = unwritten
            win.tuning_switch.settle = 0
            win._presets_changed()
    yield "Auto: presets, tray, games, saving and pending changes", auto_presets_tray_games_pending

    def saving_is_bound_to_the_context_read():
        """RT.6b.1: the current settings are saved only from a wheelbase
        checked before and after reading them (device, tuning menu, slot,
        nothing seen changed), and a confirmation is bound to that context
        too: a change on the wheelbase before the next poll, a complete
        read that fails, or another state with the same values saves
        nothing and leaves the preset as it was. Saving reads only: no write
        reaches the wheelbase."""
        path = config.preset_path("Context Fixture")
        fresh = config.preset_path("Context New Fixture")
        for fixture in (path, fresh):
            if os.path.lexists(fixture):
                raise AssertionError(f"not a fresh preset fixture: {fixture}")
        old_mode, old_slot = win.tuning_mode.current, win.device_values["SLOT"]
        ff = int((dev / "FF").read_text())
        value = ff + 1 if ff < 100 else ff - 1
        active = (win.active_preset, dict(win.active_values), win.preset_state,
                  dict(win.preset_adjusted))
        writable, unwritten = win.writable, win._preset_unwritten
        opened, mark = len(drv.opened), drv.mark()
        unsaved = ("Not saved: the settings of the wheelbase aren't read reliably "
                   "right now. Try again once they are.")
        real = window_module.tuning_identity
        not_saved = i18n._("Could not save preset")
        notes = []
        # the three answers of "Overwrite" to a state that changed meanwhile
        expect_error("Could not save preset: The settings or the preset file have "
                     "changed since saving was started. Nothing was saved. Please "
                     "review them and try again.", 3)

        def heading():
            d = win.get_visible_dialog()
            return d.get_heading() if isinstance(d, Adw.AlertDialog) else None

        def answer(response, meanwhile):
            d = win.get_visible_dialog()
            if not isinstance(d, Adw.AlertDialog):
                return False
            meanwhile()
            d.emit("response", response)
            d.force_close()
            return True

        def on(mode, slot, **more):
            wb_report(advanced_mode=int(mode), SLOT=slot, FF=ff, **more)
            win._check_device()
            win.tuning_switch.settle = 0
            win._check_tuning_mode()

        def saved_as(file):
            return config.read_preset(file)[1]

        try:
            config.write_preset(path, "Context Fixture", {"FF": value})
            win._presets_changed()
            win._notify = lambda *a, **k: notes.append(a[0])
            # 7-9: saved from a valid Standard Auto, Advanced Auto, manual slots
            for mode, slot in ((False, "auto"), (True, "auto"), (False, 1), (True, 2)):
                on(mode, slot)
                notes.clear()
                win._save_preset("Context New Fixture")
                check(fresh.exists() and saved_as(fresh).get("FF") == ff
                      and notes == ["Preset “Context New Fixture” saved"],
                      f"saved from {'Advanced' if mode else 'Standard'} {slot}: {notes}")
                fresh.unlink()
                win._set_active_preset(*active)
                win._presets_changed()
            # 1, 2: another slot or menu on the wheelbase, not polled yet
            for what, change in (("slot", dict(SLOT=3)), ("menu", dict(advanced_mode=0)),
                                 ("Auto, now another slot", dict(SLOT=2, FF=value))):
                on(True, "auto" if what.startswith("Auto") else 2)
                notes.clear()
                wb_report(**change)
                win._save_preset("Context New Fixture")
                check(not fresh.exists() and notes == [unsaved],
                      f"{what} changed before the next poll: nothing saved: {notes}")
                win._check_device()
            # 3: the same values in another state while a question is open
            for how in ("not polled", "polled", "away and back"):
                on(True, 2)
                before = path.read_bytes()
                win._confirm_overwrite(path)
                check(heading() is not None, f"{how}: asked")
                if how == "not polled":
                    meanwhile = lambda: wb_report(SLOT=3)
                elif how == "polled":
                    def meanwhile():
                        wb_report(SLOT=3)
                        win._check_device()
                else:
                    def meanwhile():
                        wb_report(SLOT=3)
                        win._observe_state()
                        wb_report(SLOT=2)
                check(answer("overwrite", meanwhile) and heading() == not_saved
                      and path.read_bytes() == before,
                      f"{how}: same values, another state: preset kept")
                close_dialogs(win)
                on(True, 2)
            on(True, 2)
            notes.clear()
            win._confirm_overwrite(path)
            check(answer("overwrite", lambda: None) and path.read_bytes() != before
                  and saved_as(path).get("FF") == ff,
                  "the same state: overwritten as asked")
            path.write_bytes(before)
            # 4: the device is not the one read
            on(True, 2)
            window_module.tuning_identity = lambda folder: ("another",)
            try:
                notes.clear()
                win._save_preset("Context New Fixture")
            finally:
                window_module.tuning_identity = real
            check(not fresh.exists() and notes == [unsaved],
                  f"identity lost: nothing saved: {notes}")
            # 5, 6: Save Here on Auto with a value not read, a contradicting read
            on(False, "auto")
            before = path.read_bytes()
            notes.clear()
            (dev / "FF").write_text("not a number\n")
            try:
                win._confirm_overwrite(path)
                check(heading() is None and notes == [unsaved]
                      and path.read_bytes() == before,
                      f"Save Here, a value not read: nothing asked or saved: {notes}")
                check(win._save_active_changes(path, "Context Fixture", {}, None) is False
                      and path.read_bytes() == before,
                      "an empty set is no set to save")
            finally:
                wb_report(FF=ff)
            real_read = win._read_state

            def racing(attr_id):
                result = real_read(attr_id)
                if attr_id == "FF":
                    wb_report(SLOT=1, advanced_mode=0)
                return result

            win._read_state = racing
            try:
                notes.clear()
                win._save_preset("Context New Fixture")
            finally:
                del win._read_state
            check(not fresh.exists() and notes == [unsaved],
                  f"a read that contradicts itself: nothing saved: {notes}")
            wb_report(SLOT="auto")
            win._check_device()
            # 10: edited values and no wheelbase still save
            on(True, 2)
            win.writable = False
            win.rows["FF"].set(value, silent=False)
            win.flush_live()
            pending = dict(win.pending)
            notes.clear()
            win._save_preset("Context New Fixture")
            check(fresh.exists() and saved_as(fresh).get("FF") == value
                  and win.pending == pending == {"FF": value},
                  f"a value set here saved, still waiting for Apply: {win.pending}")
            fresh.unlink()
            win._cancel_pending()
            win.writable = writable
            device_path, win.device_path = win.device_path, None
            try:
                win._save_preset("Context New Fixture")
                check(fresh.exists() and "FF" in saved_as(fresh),
                      "saved without a wheelbase, as before")
            finally:
                win.device_path = device_path
                fresh.unlink(missing_ok=True)
            # 11, 12
            check(since(mark) == [] and len(drv.opened) == opened,
                  f"no write reached the wheelbase: {since(mark)}")
        finally:
            win.__dict__.pop("_notify", None)
            win.__dict__.pop("_read_state", None)
            close_dialogs(win)
            window_module.tuning_identity = real
            win.writable = writable
            path.unlink(missing_ok=True)
            fresh.unlink(missing_ok=True)
            wb_report(advanced_mode=int(old_mode), SLOT=old_slot or "auto", FF=ff)
            win._check_device()
            win._load_from_device()
            win._set_active_preset(*active)
            win._preset_unwritten = unwritten
            win.tuning_switch.settle = 0
            win._presets_changed()
    yield "Saving is bound to the context read", saving_is_bound_to_the_context_read

    def delayed_preset_confirmation():
        path = config.preset_path("Delayed Readback Fixture")
        if os.path.lexists(path):
            raise AssertionError(f"not a fresh preset fixture: {path}")
        old_mode, old_slot = win.tuning_mode.current, win.device_values["SLOT"]
        old_brf = int((dev / "brF").read_text())
        active = (win.active_preset, win.active_values, win.preset_state, win.preset_adjusted)
        config.write_preset(path, "Delayed Readback Fixture", {"brF": 90})
        try:
            wb_report(advanced_mode=1, SLOT=2, brF=70)
            win._check_device()
            independent = win.rows["FF"].baseline
            win._apply_preset(path, bound=win._capture_values())
            check(win.preset_state == "checking" and win._confirmed_here is None
                  and not win.tray_preset_mark()[0] and win.rows["brF"].baseline == 70,
                  "an immediate match does not confirm the preset or replace Undo")
            wb_report(brF=70)
            check(settle(lambda: win.preset_state == "unconfirmed", 2)
                  and not win.tray_preset_mark()[0] and win.rows["FF"].baseline == independent,
                  "a later 90 to 70 rollback invalidates this preset and keeps other baselines")
            wb_report(brF=90)
            win._check_device()
            check(win.preset_state == "unconfirmed" and win._confirmed_here is None,
                  "matching values do not resurrect that application")
            win._apply_preset(path, bound=win._capture_values())
            check(settle(lambda: win.preset_state == "applied", 2)
                  and win.tray_preset_mark()[0] and win.rows["brF"].baseline == 90,
                  "a fresh application can be confirmed by a complete later read")
            wb_report(brF=70)
            win._check_device()
            check(win.preset_state == "unconfirmed" and not win.tray_preset_mark()[0]
                  and win.rows["brF"].baseline is None and win.rows["FF"].baseline == independent,
                  "a later deviation removes only the affected baseline")
        finally:
            wb_report(advanced_mode=int(old_mode), SLOT=old_slot or "auto", brF=old_brf)
            win._check_device()
            win._set_active_preset(*active)
            path.unlink()
            win._presets_changed()
    yield "later preset readback, tray and Undo", delayed_preset_confirmation

    def display_preset_context_loss():
        path = config.preset_path("Display Readback Fixture")
        if os.path.lexists(path):
            raise AssertionError(f"not a fresh preset fixture: {path}")
        old_mode, old_slot = win.tuning_mode.current, win.device_values["SLOT"]
        ff = int((dev / "FF").read_text())
        active = (win.active_preset, win.active_values, win.preset_state, win.preset_adjusted)
        enabled = config.get_setting("preset_on_display")
        real_write = window_module.display.write
        writes = []
        expected_path = str(display_file.resolve())

        def display_failure(target, text):
            if (target != expected_path or display_file.is_symlink()
                    or not display_file.is_file()):
                raise AssertionError(f"display call outside the fake device: {target}")
            writes.append(text)
            return window_module.display.FAILED

        config.write_preset(path, "Display Readback Fixture", {"FF": ff + 1 if ff < 100 else ff - 1})
        try:
            wb_report(advanced_mode=1, SLOT=2, FF=ff)
            win._check_device()
            config.set_setting("preset_on_display", True)
            window_module.display.write = display_failure
            win._apply_preset(path, bound=win._capture_values())
            check(win.preset_state == "checking" and not writes
                  and win._preset_display_request is None,
                  "the display waits for the full readback")
            complete_preset_readback(dispatch_display=False)
            request = win._preset_display_request
            check(request is not None and win.preset_state == "applied" and not writes,
                  "the confirmed application alone can schedule its display action")
            wb_report(SLOT=1)
            win._display_checked_preset(request)
            win._check_device()
            check(not writes and win._preset_display_request is None,
                  "a changed slot consumes the request without writing")
            wb_report(SLOT=2)
            win._check_device()
            win._apply_preset(path, bound=win._capture_values())
            complete_preset_readback(dispatch_display=False)
            request = win._preset_display_request
            win._display_checked_preset(request)
            win._display_checked_preset(request)
            win._check_device()
            win._reload_from_device()
            check(writes == ["Dis"] and win.preset_state == "applied"
                  and win.tray_preset_mark()[0],
                  "a failed optional display write is consumed once and leaves the preset verified")
        finally:
            window_module.display.write = real_write
            config.set_setting("preset_on_display", enabled)
            wb_report(advanced_mode=int(old_mode), SLOT=old_slot or "auto", FF=ff)
            win._check_device()
            win._set_active_preset(*active)
            path.unlink()
            win._presets_changed()
    yield "preset display request is consumed once in its original context", display_preset_context_loss

    def mode_context_binding():
        own_mode = win.tuning_mode.current
        real_identity, detect = window_module.tuning_identity, capabilities.detect
        identity = real_identity(win.device_path)
        mark = drv.mark()
        foreign = str(scratch / "foreign-mode-capability")
        try:
            win.tuning_mode.attach(None)
            capabilities.detect = lambda: capabilities.Capabilities(
                tuning=foreign, features={capabilities.ADVANCED_MODE:
                    capabilities.Feature((os.path.join(foreign, "advanced_mode"),), True, True)})
            win._check_capabilities()
            check(win.tuning_mode.path is None and not win.mode_row.get_visible()
                  and not win.slot_dropdown.get_sensitive(),
                  "an unrelated capability does not attach a mode reader")
            capabilities.detect = detect
            win._check_capabilities()
            check(win.tuning_mode.current is own_mode and win.tuning_mode.identity == identity,
                  "mode available from this device only")

            replacement = (identity[0], identity[1], identity[2] + 1, identity[3])
            window_module.tuning_identity = lambda path: (
                replacement if path == win.device_path else real_identity(path))
            wb_report(advanced_mode="auto")
            win._check_tuning_mode()
            check(win.tuning_mode.path == str(mode_file) and win.tuning_mode.identity == replacement
                  and win.tuning_mode.current is None and win.tuning_mode.advanced is None
                  and win.mode_row.get_visible() and not win.mode_switch.get_visible()
                  and "Last known mode:" not in win.mode_row.get_subtitle(),
                  "a replacement at the same path has no inherited switch position")
            wb_report(advanced_mode=int(own_mode))
            win._check_tuning_mode()
            check(win.tuning_mode.current is own_mode and not since(mark),
                  "first observation for the replacement does not initiate a change")
        finally:
            capabilities.detect = detect
            window_module.tuning_identity = real_identity
            wb_report(advanced_mode=int(own_mode))
            win._check_capabilities()
    yield "mode freshness bound to the observed device", mode_context_binding

    def switch_action_preconditions():
        mode = win.tuning_mode.current
        slot = win.device_values["SLOT"]
        ff, sho = win.device_values["FF"], win.device_values["SHO"]
        target = next(n for n in win._slot_list if n != slot)
        active = (win.active_preset, dict(win.active_values), win.preset_state,
                  dict(win.preset_adjusted))
        unwritten, writable = win._preset_unwritten, win.writable
        settle_before = win.tuning_switch.settle
        permissions = stat.S_IMODE(mode_file.stat().st_mode)
        name = "Switch Preconditions Fixture"
        path = config.preset_path(name)
        if os.path.lexists(path):
            raise AssertionError(f"not a fresh preset fixture: {path}")
        config.write_preset(path, name, {"SHO": 80 if sho != 80 else 60})

        calls = []

        def watch(name, method):
            def watched(*args, **kwargs):
                calls.append(name)
                return method(*args, **kwargs)
            return watched

        def select_slot():
            with win.slot_dropdown.handler_block(win._slot_handler):
                win.slot_dropdown.set_selected(win._slot_list.index(target))
            win._on_slot_selected()

        try:
            win.writable = True
            win.tuning_switch.settle = 0
            win._apply_preset(path, bound=win._capture_values())
            complete_preset_readback()
            check(win._confirmed_here is not None, "a confirmed preset before the blocked actions")
            value = other_ff()
            win._set_setting("FF", value)
            pending, expected, timer = dict(win.pending), win._values_expected, win._live_timer
            confirmations = (win._confirmed_here, dict(win._slot_confirmed), win.preset_state)
            context = GLib.MainContext.default()
            check(pending == {"FF": value} and expected is not None and timer
                  and context.find_source_by_id(timer) is not None,
                  "a real pending batch and live source before direct handler calls")

            def blocked(case, both=True, stale_slot_model=False):
                old_slots = list(win._slot_list)
                labels, _ = menu()
                win._update_mode_switch()
                old_change = win.tuning_guard.change
                mark, opened = drv.mark(), len(drv.opened)
                permit = window_module.check_tuning
                methods = ("_expect_values", "_flush_before_switch", "_begin_switch")
                calls.clear()
                for method in methods:
                    setattr(win, method, watch(method, getattr(win, method)))
                window_module.check_tuning = watch("permit", permit)
                try:
                    check(not win.mode_switch.get_sensitive()
                          and win.slot_dropdown.get_sensitive() == (not both),
                          f"{case}: action-specific UI sensitivity")
                    win._on_mode_chosen(not mode)
                    if both:
                        if stale_slot_model:
                            model = win.slot_dropdown.get_model()
                            with win.slot_dropdown.handler_block(win._slot_handler):
                                model.splice(0, model.get_n_items(), labels)
                            win._slot_list = old_slots
                        select_slot()
                finally:
                    window_module.check_tuning = permit
                    for method in methods:
                        delattr(win, method)
                check(win.pending == pending and win._values_expected is expected
                      and win._live_timer == timer and context.find_source_by_id(timer) is not None
                      and (win._confirmed_here, win._slot_confirmed, win.preset_state) == confirmations
                      and win.tuning_guard.change is old_change and not calls
                      and not since(mark) and len(drv.opened) == opened,
                      f"{case}: batch, timer and confirmations kept; no expectation, permit or write")

            wb_report(SLOT=-1)
            check(win._read_slot() is None, "slot is temporarily unreadable in the UI")
            win._slot_unsure = True
            wb_report(SLOT=slot)
            check(win._read_slot() == slot, "the guard would now read the original valid slot")
            blocked("slot uncertainty")
            win._slot_unsure = False

            win._mode_needs_read = True
            blocked("fresh full read outstanding", stale_slot_model=True)
            win._mode_needs_read = False

            mode_file.chmod(0o444)
            win._check_capabilities()
            blocked("read-only mode", both=False)
            mark = drv.mark()
            select_slot()
            check(since(mark) == [(dev.name, "FF", str(value)), (dev.name, "SLOT", str(target))]
                  and held(), "read-only mode still allows a slot action and its pending flush")
            wb_report(SLOT=target)
            win._follow_switch()
            wb_report(SLOT=slot)
            win._check_device()
            mode_file.chmod(permissions)
            win._check_capabilities()

            win._apply_preset(path, bound=win._capture_values())
            complete_preset_readback()
            win._set_setting("FF", other_ff())
            pending, expected, timer = dict(win.pending), win._values_expected, win._live_timer
            confirmations = (win._confirmed_here, dict(win._slot_confirmed), win.preset_state)
            win.tuning_switch.settle = float("inf")
            blocked("mode settling time", both=False)
            mark = drv.mark()
            select_slot()
            check(since(mark) == [(dev.name, "FF", str(pending["FF"])), (dev.name, "SLOT", str(target))]
                  and held(), "mode settling time still allows a slot action and its pending flush")
            wb_report(SLOT=target)
            win._follow_switch()
            wb_report(SLOT=slot)
            win._check_device()

            win.tuning_switch.settle = 0
            win._apply_preset(path, bound=win._capture_values())
            complete_preset_readback()
            win._set_setting("FF", other_ff())
            pending, expected, timer = dict(win.pending), win._values_expected, win._live_timer
            confirmations = (win._confirmed_here, dict(win._slot_confirmed), win.preset_state)
            permit, why = device.check_tuning(win.tuning_guard, expected, device.OP_SLOT,
                                              {"SLOT"}, target=target)
            if why is not None:
                raise AssertionError(f"could not set up a held switch: {why}")
            change = device.SlotChange.start(permit)
            check(win.tuning_guard.change is change, "a genuine switch held with a local batch")
            blocked("held switch")
            check(win.tuning_status.get_visible(), "the held-switch reason stays visible")
            guard = win.tuning_guard
            saved_path = win.device_path
            mark, opened = drv.mark(), len(drv.opened)

            def held_reload_state():
                tuning = win.tuning_mode
                return (win.tuning_guard, guard.change, change.done,
                        win._slot_unsure, dict(win.device_values),
                        tuning.path, tuning.identity, tuning.current, tuning.advanced,
                        win._mode_needs_read, win._read_context,
                        tuple(row.baseline for row in win.rows.values()),
                        win.status_label.get_label())

            original = held_reload_state()
            methods = ("_observe_state", "_check_tuning_mode", "_read_slot",
                       "_read_state", "_load_from_device", "_follow_switch",
                       "_detect_device", "_cancel_pending")
            guard_methods = ("observe", "release")
            permit_check = window_module.check_tuning
            calls.clear()
            for method in methods:
                setattr(win, method, watch(method, getattr(win, method)))
            for method in guard_methods:
                setattr(guard, method, watch(method, getattr(guard, method)))
            window_module.check_tuning = watch("permit", permit_check)
            try:
                # The window has lost its path; the app's guard still owns
                # the same outstanding change.
                win.device_path = None
                win.lookup_action("reload").activate(None)
                check(held_reload_state() == original and held()
                      and not win.pending and not win._live_timer
                      and context.find_source_by_id(timer) is None
                      and win._values_expected is None and win._pending_preset is None
                      and calls == ["_cancel_pending"]
                      and not since(mark) and len(drv.opened) == opened,
                      "reload with no path discards once and leaves the held switch untouched")

                calls.clear()
                win.lookup_action("reload").activate(None)
                win.device_path = saved_path
                win.lookup_action("reload").activate(None)
                check(held_reload_state() == original and held()
                      and not win.pending and not win._live_timer
                      and win._values_expected is None and win._pending_preset is None
                      and not calls and not since(mark) and len(drv.opened) == opened,
                      "held reload with or without a path makes no probes or second discard")
            finally:
                win.device_path = saved_path
                window_module.check_tuning = permit_check
                for method in guard_methods:
                    delattr(guard, method)
                for method in methods:
                    delattr(win, method)
            wb_report(SLOT=target)
            win._follow_switch()

            wb_report(SLOT=slot)
            win._check_device()
            value = other_ff()
            win._set_setting("FF", value)
            timer = win._live_timer
            permit, why = device.check_tuning(guard, win._values_expected, device.OP_SLOT,
                                              {"SLOT"}, target=target)
            if why is not None or permit is None:
                raise AssertionError(f"could not set up a second held switch: {why}")
            change = device.SlotChange.start(permit, clock=lambda: 0.0)
            check(guard.change is change and win.pending == {"FF": value} and timer,
                  "a new held switch still has a batch to discard on identity loss")
            wb_report(SLOT=slot)
            real_identity = window_module.tuning_identity
            identity = win.tuning_mode.identity
            if identity is None or real_identity(saved_path) != identity:
                raise AssertionError("held switch is not bound to the fake tuning folder")
            replacement = (identity[0], identity[1], identity[2] + 1, identity[3])
            mark, opened = drv.mark(), len(drv.opened)
            calls.clear()
            window_module.tuning_identity = lambda folder: (
                replacement if folder == saved_path else real_identity(folder))
            win._notify = watch("notify", win._notify)
            guard.release = watch("release", guard.release)
            try:
                for _ in range(2):
                    check(win._follow_switch() and held() and guard.change is change
                          and not change.done and win.tuning_mode.identity == replacement
                          and not win.pending and not win._live_timer
                          and context.find_source_by_id(timer) is None
                          and win._values_expected is None and win._pending_preset is None
                          and not calls and not since(mark) and len(drv.opened) == opened,
                          "identity loss while following a held switch drops the batch silently")
            finally:
                del win._notify, guard.release
                window_module.tuning_identity = real_identity
            wb_report(SLOT=target)
            win._follow_switch()
        finally:
            win._slot_unsure = win._mode_needs_read = False
            win._cancel_pending()
            mode_file.chmod(permissions)
            wb_report(advanced_mode=int(mode), SLOT=slot, FF=ff, SHO=sho)
            win._check_device()
            win._check_capabilities()
            win._load_from_device()
            win.tuning_switch.settle, win.writable = settle_before, writable
            win._update_mode_switch()
            win._set_active_preset(*active)
            win._preset_unwritten = unwritten
            path.unlink()
            win._presets_changed()
    yield "direct mode and slot actions share the UI preconditions", switch_action_preconditions

    def device_without_mode():
        scope = scratch / "mode-replacement"
        scope.mkdir()
        legacy = scope / "0003:0EB7:0020.0071"
        replacement = scope / "replacement"
        original_dir = scope / "original"
        for folder, slot, ff in ((legacy, 2, 42), (replacement, 3, 46)):
            folder.mkdir()
            for attr, value in dict(VALUES, SLOT=slot, FF=ff).items():
                with (folder / attr).open("x") as stream:
                    stream.write(f"{value}\n")
        name = "Replacement Mode Fixture"
        path = config.preset_path(name)
        if os.path.lexists(path):
            raise AssertionError(f"not a fresh preset fixture: {path}")
        config.write_preset(path, name, {"FF": 65})
        original = path.read_bytes()
        active = (win.active_preset, dict(win.active_values), win.preset_state,
                  dict(win.preset_adjusted))
        unwritten, writable = win._preset_unwritten, win.writable
        glob = device.SYSFS_GLOB
        old_mode, slot = win.tuning_mode.current, win.device_values["SLOT"]
        ff, sho = win.device_values["FF"], win.device_values["SHO"]
        settle_before = win.tuning_switch.settle

        def read_only(window, folder, slot, ff):
            mode = window.tuning_mode
            return (window.device_path == str(folder) and mode.path is None
                    and mode.current is None and mode.advanced is None
                    and not window.capabilities.has(capabilities.ADVANCED_MODE)
                    and not window._mode_needs_read and not window.mode_row.get_visible()
                    and not window.slot_dropdown.get_sensitive() and not window._slot_list
                    and window._context_now() is None and window._still_bound()
                    and window.device_values["SLOT"] == slot
                    and window.device_values["FF"] == ff and window._collect_values().get("FF") == ff
                    and window.rows["FF"].baseline == ff)

        def seed_modern():
            win.writable = True
            win._apply_preset(path, bound=win._capture_values())
            complete_preset_readback()
            force = win.rows["FOR"].get()
            new_force = 70 if force != 70 else 60
            win._set_setting("FOR", new_force)
            check(win._confirmed_here is not None and win.preset_state == "applied"
                  and win.pending == {"FOR": new_force} and win._values_expected is not None
                  and win._live_timer, "old confirmation and pending values to invalidate")

        def dropped():
            return (not win.pending and not win._live_timer and win._values_expected is None
                    and win._pending_preset is None and win._confirmed_here is None
                    and not win._slot_presets and not win._slot_confirmed
                    and win.active_preset == path and win.preset_state == "unconfirmed"
                    and path.read_bytes() == original)

        try:
            device.SYSFS_GLOB = str(legacy)
            win.tuning_guard.observe(str(legacy))
            mark, opened = drv.mark(), len(drv.opened)
            cold = window_module.TunerWindow(application=win.get_application())
            try:
                check(read_only(cold, legacy, 2, 42), "fresh reads on a cold start without a mode")
                wb_report(legacy, FF="invalid")
                cold._check_device()
                check(cold.rows["FF"].state == "unobserved" and "FF" not in cold._collect_values(),
                      "an invalid tile value is no longer available for a local preset")
                wb_report(legacy, FF=43)
                cold._check_device()
                check(cold.rows["FF"].state == "observed" and cold._collect_values().get("FF") == 43
                      and cold.device_values["FF"] == 43 and cold.rows["FF"].baseline == 42
                      and cold._context_now() is None and not cold.slot_dropdown.get_sensitive(),
                      "a stable read binding restores a valid local value without a new baseline")
                check(not since(mark) and len(drv.opened) == opened and path.read_bytes() == original,
                      "cold start and re-observation are read-only")
                wb_report(legacy, FF=44)
                cold.lookup_action("reload").activate(None)
                check(read_only(cold, legacy, 2, 44) and cold._confirmed_here is None
                      and not since(mark) and len(drv.opened) == opened
                      and path.read_bytes() == original,
                      "legacy reload reads new values without enabling slot or mode actions")
            finally:
                cold.shut_down()
                cold.destroy()
                win._listen_for_refusals()

            device.SYSFS_GLOB = str(dev)
            win._observe_state()
            win._load_from_device()
            seed_modern()
            device.SYSFS_GLOB = str(legacy)
            mark, opened = drv.mark(), len(drv.opened)
            win._detect_device()
            check(read_only(win, legacy, 2, 44) and dropped()
                  and not since(mark) and len(drv.opened) == opened,
                  "another path reads the replacement without old state or writes")
            device.SYSFS_GLOB = str(dev)
            win._detect_device()
            check(win.tuning_mode.current is old_mode and win.slot_dropdown.get_sensitive()
                  and dropped() and not since(mark) and len(drv.opened) == opened,
                  "reconnecting a device with a mode does not restore old confirmations")

            seed_modern()
            cached = win.capabilities
            old_identity = win.tuning_mode.identity
            check(cached.has(capabilities.ADVANCED_MODE), "modern capability is cached")
            # A fresh full read is still owed in the old context only.
            win._mode_needs_read = True
            dev.rename(original_dir)
            replacement.rename(dev)
            mark, opened = drv.mark(), len(drv.opened)
            check(win.capabilities is cached, "old capability still cached at the same path")
            win._check_device()
            check(win.tuning_mode.identity != old_identity and win.tuning_mode.identity is not None
                  and win.capabilities is not cached and read_only(win, dev, 3, 46) and dropped()
                  and win.rows["SHO"].baseline == VALUES["SHO"]
                  and not since(mark) and len(drv.opened) == opened,
                  "same-path replacement drops the old capability, refresh debt, Undo and preset state")

            dev.rename(replacement)
            original_dir.rename(dev)
            win._check_device()
            check(win.tuning_mode.current is old_mode and win.tuning_mode.identity == old_identity
                  and not win._mode_needs_read and win.slot_dropdown.get_sensitive()
                  and win.rows["FF"].baseline == 65 and dropped()
                  and not since(mark) and len(drv.opened) == opened,
                  "a same-path return of the regular attribute is freshly read without writes")
        finally:
            if original_dir.exists():
                if dev.exists():
                    dev.rename(replacement)
                original_dir.rename(dev)
            device.SYSFS_GLOB = glob
            wb_report(advanced_mode=int(old_mode), SLOT=slot, FF=ff, SHO=sho)
            win._detect_device()
            win.tuning_switch.settle, win.writable = settle_before, writable
            win._update_mode_switch()
            win._set_active_preset(*active)
            win._preset_unwritten = unwritten
            path.unlink()
            win._presets_changed()
    yield "read binding without a mode capability and after device replacement", device_without_mode

    def slot_names():
        model = win.slot_dropdown.get_model()
        return [model.get_string(i) for i in range(model.get_n_items())]

    def auto_setup():
        """The Auto setup of the wheelbase, chosen there: the slot menu
        shows it, first, instead of the slot before. Auto of the Advanced
        menu is a valid state whose values are read only; the menu, not the
        wheelbase, is then used to leave it, by one regular slot switch."""
        check(win.slot_dropdown.get_selected() == 0 and "Auto" not in slot_names(),
              f"slot 1 shown, no Auto listed: {slot_names()}")
        wb_report(SLOT="auto")
        win._check_device()
        check(win.device_values["SLOT"] == 0 and slot_names()[0] == "Auto"
              and win.slot_dropdown.get_selected() == 0,
              f"Auto shown as the active slot, first: {slot_names()}")
        check(toast() == "Slot changed on the wheelbase: Auto",
              f"told: {toast()!r}")
        check(all(not r.row.get_sensitive() and r.has_value for r in win.rows.values())
              and win.tuning_status.get_visible()
              and "Auto is selected" in win.tuning_status.get_label(),
              "Auto shown with its values, read only, told")
        win.slot_name_rows[0].set_text("A")
        check(slot_names()[0] == "A", f"Auto named in Advanced: {slot_names()}")
        win.slot_name_rows[0].set_text("")
        mark = drv.mark()
        win._on_slot_selected()             # Auto is shown, not chosen
        check(since(mark) == [], "nothing written for Auto")
        win.slot_dropdown.set_selected(win._slot_list.index(2))   # as chosen in the menu
        check(since(mark) == [(dev.name, "SLOT", "2")] and held()
              and win.device_values["SLOT"] == 0,
              f"from Auto in Advanced one regular slot write: {since(mark)}")
        wb_report(SLOT=2)                      # the wheelbase reports it
        win._follow_switch()
        check(not held() and since(mark) == [(dev.name, "SLOT", "2")],
              "reported, read anew, let go: no second write")
    yield "Auto setup", auto_setup

    def back_on_a_slot():
        win._check_device()
        check(win.device_values["SLOT"] == 2 and "Auto" not in slot_names()
              and win.slot_dropdown.get_selected() == 1,
              f"slot 2 shown, Auto gone: {slot_names()}")
        wb_report(SLOT=1)
        win._load_from_device()
        check(win.slot_dropdown.get_selected() == 0, "slot 1 again")
    yield "back on a slot", back_on_a_slot

    def live_write():
        mark = drv.mark()
        win.rows["FF"].set(55, silent=False)
        win.flush_live()
        check((dev / "FF").read_text().strip() == "55"
              and since(mark) == [(dev.name, "FF", "55")],
              f"FF written live, once: {since(mark)}")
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
        def check_sen(mark, payload, readback, case):
            writes = since(mark)
            check(win.device_path == str(dev) and writes == [(dev.name, "SEN", str(payload))],
                  f"{case}: SEN payload {payload}: {win.device_path} {writes}")
            raw = (dev / "SEN").read_text().strip()
            observed = win.device_values.get("SEN")
            shown = win.rows["SEN"].get()
            check(raw == str(readback) and observed == shown == payload,
                  f"{case}: SEN readback {readback}: {raw!r}, observed {observed}, shown {shown}")

        # Simulate the CSL DD driver readback from the archived sources.
        previous = drv.otherwise.get("SEN")
        try:
            drv.otherwise["SEN"] = "2530"
            mark = drv.mark()
            win._set_setting("SEN", 0)         # the Auto button
            win.flush_live()
            check_sen(mark, 0, 2530, "Auto button")

            drv.otherwise.pop("SEN")
            mark = drv.mark()
            win._apply_values({"SEN": 1440})
            check_sen(mark, 1440, 1440, "1440°")

            drv.otherwise["SEN"] = "2530"
            mark = drv.mark()
            win._apply_values({"SEN": 0})      # a preset with Auto
            check_sen(mark, 0, 2530, "Preset Auto")
        finally:
            if previous is None:
                drv.otherwise.pop("SEN", None)
            else:
                drv.otherwise["SEN"] = previous
        (dev / "SEN").write_text("900\n")
        win._load_from_device()
    yield "Auto written", auto_written

    # -- RT.7a: the driver's interface, Undo, info and messages --------------
    rt7a = {}

    def undo_only_with_something_to_undo():
        """Undo All is usable only while it has something to do."""
        def usable():
            state = (win.undo_action.get_enabled(), win.undo_btn.get_sensitive())
            check(state[0] == state[1], f"button and action agree: {state}")
            return state[0]
        win._load_from_device()
        check(not usable(), "undo: nothing changed, nothing to undo")
        ff = win.rows["FF"].get()
        other = ff + 1 if ff < 100 else ff - 1
        mark = drv.mark()
        win.rows["FF"].set(other, silent=False)
        check(win.pending and usable(), "undo: a change waiting")
        win.flush_live()
        check(not win.pending and usable(), "undo: written, differs from before")
        win.activate_action("win.undo-all", None)
        check(since(mark) == [(dev.name, "FF", str(other)), (dev.name, "FF", str(ff))]
              and win.rows["FF"].get() == ff and not usable(),
              f"undo: back once, then nothing left: {since(mark)}")
        win.rows["FF"].set(other, silent=False)
        win.flush_live()
        check(usable(), "undo: changed again")
        for row in win.rows.values():
            row.set_baseline(None)
        check(not usable(), "undo: no baseline left")
        win.rows["FF"].set(ff, silent=False)
        win.flush_live()
        win._load_from_device()
        check(not usable(), "undo: read anew")
    yield "undo only with something to undo", undo_only_with_something_to_undo

    def info_of_a_locked_tile():
        """The information of a setting opens while its tile is locked,
        with the keyboard: nothing is written, no value changes."""
        tile = win.rows["FF"]
        rt7a["slot"] = (dev / "SLOT").read_text().strip()
        win._select_page("tuning")
        wb_report(SLOT="auto")
        win._check_device()
        rt7a.update(mark=drv.mark(), value=tile.get())
        check(not tile.row.get_sensitive() and tile.card.get_sensitive()
              and tile.info_btn.is_sensitive() and tile.card.has_css_class("unusable")
              and not win.undo_action.get_enabled(),
              "Auto: controls locked, the info button not")
        check(tile.info_btn.grab_focus(), "Auto: the info button takes the focus")
        tile.info_btn.activate()
    yield "info of a locked tile, keyboard", info_of_a_locked_tile

    def info_opened_by_keyboard():
        tile = win.rows["FF"]
        check(tile.info_btn.get_popover().get_visible(), "keyboard: info shown")
        tile.info_btn.popdown()
    yield "info shown", info_opened_by_keyboard

    def click_info_of_a_locked_tile():
        click_x11_widget(win.rows["FF"].info_btn, win)
    yield "info of a locked tile, mouse", click_info_of_a_locked_tile

    def info_opened_by_mouse():
        tile = win.rows["FF"]
        check(tile.info_btn.get_popover().get_visible(), "mouse: info shown")
        tile.info_btn.popdown()
        check(since(rt7a["mark"]) == [] and tile.get() == rt7a["value"]
              and not tile.row.get_sensitive(),
              f"info: nothing written or changed: {since(rt7a['mark'])}")
        wb_report(SLOT=rt7a["slot"])
        win._check_device()
        check(tile.row.get_sensitive() and not tile.card.has_css_class("unusable"),
              "back on a slot: usable")
    yield "info shown by mouse", info_opened_by_mouse

    def driver_interface_locks():
        """An older, contradictory or uncheckable tuning interface: told
        for good, every way to write a tuning value, slot or menu locked,
        late events too; reading and saving go on; lifted once it is there.
        Also seen when the wheelbase is looked for again."""
        center, away = dev / "CENTER", dev / "CENTER.away"
        wheel_id = dev / "device" / "wheel_id"
        preset = config.preset_path("Interface Smoke")
        for fixture in (preset, away, wheel_id):
            if os.path.lexists(fixture):
                raise AssertionError(f"not a fresh fixture: {fixture}")
        ff = int((dev / "FF").read_text())
        other = ff + 1 if ff < 100 else ff - 1
        config.write_preset(preset, "Interface Smoke", {"FF": other})
        win._presets_changed()
        application = win.get_application()
        normal = menu()
        check(win.interface == device.INTERFACE_OK and not win.banner.get_revealed(),
              f"supported interface, no notice: {win.interface}")
        real_interface = window_module.slot_interface
        older = ("Changing tuning settings needs a newer hid-fanatecff driver",
                 "See “Updating the driver” in the README on GitHub.")
        unreliable = ("Understeer can't reliably use the tuning interface",
                      "See “Updating the driver” in the README on GitHub for "
                      "what the driver needs.")
        try:
            for what, found, notice in (
                    ("outdated", device.INTERFACE_OUTDATED, older),
                    ("conflict", device.INTERFACE_CONFLICT, unreliable),
                    ("unknown", device.INTERFACE_UNKNOWN, unreliable)):
                if what == "outdated":
                    center.rename(away)
                elif what == "conflict":
                    wheel_id.write_text("4\n")
                else:
                    window_module.slot_interface = lambda path: device.INTERFACE_UNKNOWN
                mark = drv.mark()
                win._check_device()
                check(win.interface == found and win.banner.get_revealed()
                      and win.banner.get_title().startswith(notice[0])
                      and win.banner.get_title().endswith(notice[1])
                      and not win.banner.get_button_label(),
                      f"{what}: told for good: {win.interface} "
                      f"{win.banner.get_title()!r}")
                check(all(not r.row.get_sensitive() and r.info_btn.is_sensitive()
                          for r in win.rows.values()),
                      f"{what}: tiles locked, their info not")
                check(not win.slot_dropdown.get_sensitive()
                      and menu() == (["The tuning slot is unavailable."], 0)
                      and not win.mode_switch.get_sensitive(),
                      f"{what}: slot and menu switches locked: {menu()}")
                check(not win.apply_btn.get_sensitive()
                      and not win.undo_btn.get_sensitive()
                      and not win.undo_action.get_enabled()
                      and not win.apply_preset_action.get_enabled()
                      and not win.apply_defaults_action.get_enabled()
                      and application.tray._presets_enabled is False,
                      f"{what}: Apply, Undo, presets and defaults off")
                check(not win.tuning_status.get_visible()
                      and win.status_label.get_label() == "Tuning changes are locked",
                      f"{what}: one notice: {win.tuning_status.get_label()!r} "
                      f"{win.status_label.get_label()!r}")
                check(win.rumble_group.get_sensitive() == bool(win.rumble_path),
                      f"{what}: the pedal rumble keeps its own check")
                # late and other ways to write
                win._on_setting_changed(win.rows["FF"])
                win._set_setting("FF", other)
                check(win._apply_values({"FF": other})[0] == "refused",
                      f"{what}: values refused")
                win._apply_preset(preset, bound=win._capture_values())
                check(not_applied("Interface Smoke", device.REFUSED_INTERFACE),
                      f"{what}: preset refused, told why: {toast()!r}")
                win._apply_pending_from_ui()
                win._undo_all()
                win.activate_action("win.undo-all", None)
                win.activate_action("win.apply-defaults", None)
                win._on_slot_selected()
                win.mode_switch.set_active(not win.tuning_mode.current)
                win.flush_live()
                check(since(mark) == [] and not win.pending
                      and win.active_preset != preset,
                      f"{what}: nothing written: {since(mark)} {win.pending}")
                if what != "unknown":       # the device checks on its own
                    check(win._capture_values()[1] == device.REFUSED_INTERFACE,
                          f"{what}: refused by the device check too")
                # reading and saving go on
                wb_report(FF=other)
                win._check_device()
                check(win.rows["FF"].get() == other, f"{what}: still read")
                snapshot = win._save_snapshot()
                check(snapshot is not None and snapshot[0].get("FF") == other,
                      f"{what}: still saved from the values read: {snapshot}")
                wb_report(FF=ff)
                win._check_device()
                # looked for again: the same
                win._detect_device()
                check(win.interface == found and win.banner.get_revealed()
                      and not win.rows["FF"].row.get_sensitive(),
                      f"{what}: still locked when found again")
                if what == "outdated":
                    away.rename(center)
                elif what == "conflict":
                    wheel_id.unlink()
                else:
                    window_module.slot_interface = real_interface
                win._check_device()
                check(win.interface == device.INTERFACE_OK
                      and not win.banner.get_revealed()
                      and win.rows["FF"].row.get_sensitive()
                      and win.slot_dropdown.get_sensitive()
                      and win.apply_preset_action.get_enabled()
                      and menu() == normal and since(mark) == [],
                      f"{what}: lifted, nothing written: {win.interface} {menu()}")
        finally:
            window_module.slot_interface = real_interface
            if os.path.lexists(away):
                away.rename(center)
            if os.path.lexists(wheel_id):
                wheel_id.unlink()
            win._check_device()
            preset.unlink()
            win._presets_changed()
    yield "driver without the tuning interface", driver_interface_locks

    def checking_told_in_the_status():
        """While the writes of a preset are checked, the status says so and
        no message; the result then comes as one."""
        from understeer.ui import presets as presets_module
        preset = config.preset_path("Checking Smoke")
        if os.path.lexists(preset):
            raise AssertionError(f"not a fresh preset fixture: {preset}")
        ff = int((dev / "FF").read_text())
        other = ff + 1 if ff < 100 else ff - 1
        config.write_preset(preset, "Checking Smoke", {"FF": other})
        win._presets_changed()
        told, real_notify = [], win._notify
        win._notify = lambda text, *a, **k: (told.append(text), real_notify(text, *a, **k))
        try:
            win._apply_preset(preset, bound=win._capture_values())
            check(win.preset_state == "checking"
                  and win.status_label.get_label() == presets_module.checking_status()
                  and win.status_label.get_tooltip_text() == presets_module.checking_status()
                  and told == [], f"checking: in the status only: {told}")
            complete_preset_readback()
            check(told == ["Preset “Checking Smoke” matches the values read "
                           "from the driver."], f"checked: told once: {told}")
        finally:
            win._notify = real_notify
            win._apply_values({"FF": ff})
            preset.unlink()
            win._presets_changed()
    yield "checking told in the status", checking_told_in_the_status

    def long_message():
        """A long reason is shown whole and long enough."""
        longest = max((window_module.refusal_text(getattr(device, name))
                       for name in dir(device) if name.startswith("REFUSED_")), key=len)
        check(window_module.toast_ms("Saved") == 4000
              and window_module.toast_ms("x" * 100) == 6000
              and window_module.toast_ms(longest) == 10000,
              "messages stay by their length, 4 to 10 s")
        rt7a["longest"] = longest
        win._notify(longest)
    yield "a long message", long_message

    def long_message_read_whole():
        label = win._toast_text
        check(toast() == rt7a["longest"] and label.get_mapped()
              and not label.get_layout().is_ellipsized()
              and label.get_layout().get_line_count() > 2,
              f"whole: {label.get_layout().get_line_count()} lines")
    yield "a long message read whole", long_message_read_whole

    def save_preset():
        path = config.preset_path("Test GT3")
        check(save_into(win, path, "Test GT3"), "preset saved")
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
        save_into(win, win.active_preset, "Test GT3")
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
        save_into(win, gt3, "Test GT3")
    yield "switch without saving", switch_discarded

    def apply_preset():
        win.activate_action("win.apply-preset", GLib.Variant.new_string(str(rally)))
        check(win.get_visible_dialog() is None, "no question without changes")
        check((dev / "SHO").read_text().strip() == "90", "preset applied to device")
        win.activate_action("win.apply-preset", GLib.Variant.new_string(str(gt3)))
        complete_preset_readback()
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
            win._apply_preset(race, bound=win._capture_values())
            complete_preset_readback()
            check((dev / "SHO").read_text().strip() == "30"
                  and display_text() == before, "off: preset applied, display left alone: "
                  f"{(dev / 'SHO').read_text()!r} {display_text()!r} {before!r}")

            win.preset_display_row.set_active(True)
            check(config.get_setting("preset_on_display") is True, "switched on")
            win._apply_preset(gt3, bound=win._capture_values())
            complete_preset_readback()
            check(display_text() == "Tes", f"name shown: {display_text()!r}")
            win._apply_preset(race, bound=win._capture_values())
            complete_preset_readback()
            check(display_text() == "GT3", f"next name shown: {display_text()!r}")
            check(win._toast_text.get_label()
                  == "Preset “GT3 Race” matches the values read from the driver.",
                  f"the usual message: {win._toast_text.get_label()!r}")

            display_file.chmod(0o640)
            display_file.write_text("same")     # to see whether it is written
            display_file.chmod(0o220)
            win._apply_preset(race, bound=win._capture_values())
            complete_preset_readback()
            check(display_text() == "same", "the same name isn't written again")

            win.writable = False                # the preset waits for Apply
            try:
                win._apply_preset(gt3, bound=win._capture_values())
                complete_preset_readback()
                check(win.pending and display_text() == "same",
                      "not written: no name either")
            finally:
                win.writable = True
                win._cancel_pending()

            win._desktop_notify = lambda *a: None
            try:
                win._apply_preset(gt3, game="Some Game", bound=win._capture_values())
                complete_preset_readback()
                check((dev / "SHO").read_text().strip() == "40"
                      and display_text() == "same",
                      f"applied for a game, display left alone: {display_text()!r}")
            finally:
                del win._desktop_notify

            display_file.unlink()               # a wheel without display file
            win._check_capabilities()
            win._apply_preset(race, bound=win._capture_values())
            complete_preset_readback()
            check((dev / "SHO").read_text().strip() == "30"
                  and not display_file.exists()
                  and win._toast_text.get_label()
                  == "Preset “GT3 Race” matches the values read from the driver.",
                  "without a display the preset applies as usual: "
                  f"{(dev / 'SHO').read_text()!r} {win._toast_text.get_label()!r}")
        finally:
            if not display_file.exists():
                display_file.write_text("")
                display_file.chmod(0o220)
            win._check_capabilities()
            win.preset_display_row.set_active(False)
            race.unlink(missing_ok=True)
            win._apply_preset(gt3, bound=win._capture_values())  # as the next steps expect
            complete_preset_readback()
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
            here = win._confirmed_here
            check(win.preset_state == "applied" and here is not None and here.path == gt3,
                  f"GT3 applied as confirmed in its slot: {win.preset_state} {here}")
            on_slot(second, 70)
            check(active() == (None, "Presets") and not win._unsaved_preset_changes(),
                  f"no preset active in another slot: {active()}")
            win._apply_preset(two, bound=win._capture_values())
            complete_preset_readback()
            check(win.active_preset == two, "a preset applied in that slot")
            on_slot(first, 40)
            # Its preset again, read there as confirmed when it was applied
            # (E9-b): applied, checked in the tray
            check(active() == (gt3, "Test GT3") and not win._unsaved_preset_changes()
                  and win.preset_state == "applied" and win._confirmed_here is here
                  and dict((n, on) for n, _k, on in application._tray_presets()
                           if n.startswith("Test GT3")).get(
                               "Test GT3 (driver values match)") is True,
                  f"back in the first slot: its preset again: {active()}")
            on_slot(second, 60)                 # changed meanwhile on the wheelbase
            check(active() == (two, "Slot Two ? •"),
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
        # Returning to a slot can restore verified preset status. The
        # display must be left alone until another user application.
        real_display, written = window_module.display.write, []
        fake_display = os.path.join(os.path.realpath(scratch), "sysfs",
                                    "hid-device", "display")
        display_path = win._display_path()

        def fake_display_file(path):
            try:
                links = os.lstat(path).st_nlink
            except OSError:
                return False
            return (path == display_path and not os.path.islink(path)
                    and os.path.isfile(path) and links == 1
                    and os.path.realpath(path) == fake_display
                    and not os.path.islink(hid)
                    and os.path.realpath(hid) == os.path.dirname(fake_display))

        def display_write(path, text):
            if not fake_display_file(path):     # never written then
                raise AssertionError(f"display write elsewhere: {path}")
            written.append(text)
            return real_display(path, text)
        try:
            check(display_path is not None and fake_display_file(display_path),
                  f"the fake display: {display_path}")
            window_module.display.write = display_write
            win.preset_display_row.set_active(True)
            win._apply_preset(gt3, bound=win._capture_values())
            complete_preset_readback()
            check(display_text() == "Tes", f"GT3 shown: {display_text()!r}")
            written.clear()     # whether that was written depends on before
            on_slot(second, 70)
            check(display_text() == "Tes",
                  f"a slot without preset: left as it was: {display_text()!r}")
            win._apply_preset(two, bound=win._capture_values())
            complete_preset_readback()
            check(display_text() == "Slo" and win._confirmed_here is not None
                  and win._confirmed_here.path == two,
                  f"its preset shown, confirmed there: {display_text()!r}")
            on_slot(first, 40)
            check(display_text() == "Slo" and win.active_preset == gt3
                  and win.preset_state == "applied" and win._confirmed_here is not None
                  and win._confirmed_here.path == gt3,
                  f"back: its preset read as confirmed, display stays: {display_text()!r} "
                  f"{win.preset_state}")
            on_slot(second, 30)
            check(display_text() == "Slo" and win.active_preset == two
                  and win.preset_state == "applied" and win._confirmed_here is not None
                  and win._confirmed_here.path == two,
                  f"and the other one: {display_text()!r} {win.preset_state}")
            win._apply_preset(odd, bound=win._capture_values())
            complete_preset_readback()
            check(display_text() == "   ",
                  f"a name it can't show clears it: {display_text()!r}")
            on_slot(third, 30)
            check(display_text() == "   ", "still clear in a slot without preset")
            win.preset_display_row.set_active(False)
            on_slot(first, 40)
            check(display_text() == "   ", "option off: nothing written on switching")
            check(written == ["Slo", "   "],
                  f"written for the presets applied and confirmed back: {written}")
        finally:
            window_module.display.write = real_display
            win.preset_display_row.set_active(False)
            two.unlink(missing_ok=True)
            odd.unlink(missing_ok=True)
            on_slot(first, 40)
            win._presets_changed()
        check(win.active_preset == gt3, "GT3 active again, as the next steps expect")
    yield "preset name per slot", preset_name_per_slot

    # -- JSON-3: presets nested too deeply (65 levels, small) -------------------
    def j3_deep_65(name):
        """Bytes of a preset 65 levels deep in all (64 lists in its note),
        with another name and the folder WRC stored in it."""
        return ('{"name": "Stored ' + name + '", "folder": "WRC", '
                '"values": {"SHO": 10}, "note": ' + "[" * 64 + "]" * 64
                + "}").encode()

    def j3_watch_writes():
        """Every write to the wheelbase (write_tuning(), as {path: value})
        and the display (display.write()) noted, and handed on only to the
        fake wheelbase and the fake display; (wheelbase writes, display
        writes, a call putting the real ones back)."""
        real_write, real_display = window_module.write_tuning, window_module.display.write
        display_path = win._display_path()
        hw, shown = [], []

        def j3_write(permit, values):
            folder = getattr(getattr(permit, "expectation", None), "folder", None)
            hw.append({os.path.join(str(dev), a): v for a, v in values.items()})
            if folder != os.path.realpath(dev):     # never handed on
                raise AssertionError(f"write outside the fake wheelbase: {folder}")
            return real_write(permit, values)

        def j3_display_write(path, text):
            if display_path is None or path != display_path:
                raise AssertionError(f"display write elsewhere: {path}")
            shown.append(text)
            return real_display(path, text)

        def j3_restore():
            window_module.write_tuning = real_write
            window_module.display.write = real_display
        window_module.write_tuning = j3_write
        window_module.display.write = j3_display_write
        return hw, shown, j3_restore

    def j3_close_error():
        """The error dialog shown, as (heading, body), closed; None if none."""
        d = win.get_visible_dialog()
        if not isinstance(d, Adw.AlertDialog):
            return None
        told = (d.get_heading(), d.get_body())
        d.force_close()
        return told

    def j3_state():
        """What applying a preset that fails must leave as it was."""
        return dict(
            active=win.active_preset, values=dict(win.active_values),
            state=win.preset_state, adjusted=dict(win.preset_adjusted),
            waiting=win._pending_preset, pending=dict(win.pending),
            here=win._confirmed_here, slots=dict(win._slot_presets),
            confirmed=dict(win._slot_confirmed), unwritten=win._preset_unwritten,
            mark=win.tray_preset_mark(), toast=win._toast_text.get_label(),
            device=dict(win.device_values))

    def j3_deep_not_applied():
        """S1: applying a preset nested too deeply fails before anything is
        written: its error; nothing written to the wheelbase or the
        display; no message, notification, Undo or pending; the preset
        applied as confirmed before stays as it was. Listed by its file
        name, without a folder."""
        deep = config.preset_path("Deep Smoke")
        notes, desktop, restore = [], [], None
        try:
            win.preset_display_row.set_active(True)
            win._apply_preset(gt3, bound=win._capture_values())  # confirmed, the usual way
            complete_preset_readback()
            here = win._confirmed_here
            check(win.active_preset == gt3 and win.preset_state == "applied"
                  and here is not None and here.path == gt3,
                  f"S1: GT3 applied as confirmed first: {win.preset_state} {here}")
            deep.write_bytes(j3_deep_65("Deep Smoke"))
            win._presets_changed()
            before, values_before = j3_state(), win.active_values
            hw, shown, restore = j3_watch_writes()
            win._notify = lambda *a, **k: notes.append(a)
            win._desktop_notify = lambda *a, **k: desktop.append(a)
            win._apply_preset(deep, bound=win._capture_values())
            told = j3_close_error()
            check(told == ("Could not load preset",
                           "Deep Smoke.json is nested too deeply to be a preset"),
                  f"S1: its error shown: {told}")
            check(hw == [] and shown == [],
                  f"S1: nothing written to the wheelbase or display: {hw} {shown}")
            check(notes == [] and desktop == [],
                  f"S1: no message, Undo or notification: {notes} {desktop}")
            check(j3_state() == before and win.active_values is values_before
                  and win._confirmed_here is here,
                  f"S1: all as it was: {j3_state()} / {before}")
            entries = application._tray_presets()
            check(("Deep Smoke", str(deep), False) in entries
                  and not any(isinstance(e[1], list)
                              and any(k == str(deep) for _n, k, _c in e[1])
                              for e in entries),
                  f"S1: in the tray by its file name, in no folder: {entries}")
            check(dict((n, on) for n, _k, on in (e for e in entries if len(e) == 3)
                       if n.startswith("Test GT3")).get("Test GT3 (driver values match)") is True,
                  f"S1: GT3 still checked in the tray: {entries}")
        finally:
            if restore is not None:
                restore()
            win.__dict__.pop("_notify", None)
            win.__dict__.pop("_desktop_notify", None)
            j3_close_error()                    # left only if a check failed
            win.preset_display_row.set_active(False)
            deep.unlink(missing_ok=True)
            win._presets_changed()
        check(win.active_preset == gt3 and config.get_setting("preset_on_display") is None,
              "S1: GT3 active again, the display option off, as the next steps expect")
    yield "preset nested too deeply not applied", j3_deep_not_applied

    def j3_game_with_deep_preset():
        """S2: two games start, the first with a preset nested too deeply:
        its error, the watch goes on and applies the second one's preset,
        exactly its writes; nothing again while they run; both stopped."""
        deep, good = config.preset_path("Deep Game"), config.preset_path("Rally Good")
        real_running, real_watch = games.running_games, win._game_watch
        games_before, running = win.games_page.games, set()
        notes, desktop, restore = [], [], None
        try:
            deep.write_bytes(j3_deep_65("Deep Game"))
            config.write_preset(good, "Rally Good", {"SHO": 50})
            win._presets_changed()
            win.preset_display_row.set_active(True)
            win._apply_preset(gt3, bound=win._capture_values())  # GT3 (SHO 40) on the wheelbase
            complete_preset_readback()
            check((dev / "SHO").read_text().strip() == "40" and win.active_preset == gt3,
                  "S2: GT3 on the wheelbase first")
            win._game_watch = games.StartWatch(gone_seconds=0)
            games.running_games = lambda: set(running)
            win.games_page.games = [
                dict(game="process:j3deep", name="Deep Racer", preset="Deep Game.json",
                     auto=True),
                dict(game="process:j3good", name="Good Racer", preset="Rally Good.json",
                     auto=True)]
            hw, shown, restore = j3_watch_writes()
            win._notify = lambda *a, **k: notes.append(a)
            win._desktop_notify = lambda *a, **k: desktop.append(a)
            running.update({"process:j3deep", "process:j3good"})
            result = win._check_games()
            complete_preset_readback()
            told = j3_close_error()
            check(result == GLib.SOURCE_CONTINUE, f"S2: the watch goes on: {result!r}")
            check(told == ("Could not load preset",
                           "Deep Game.json is nested too deeply to be a preset"),
                  f"S2: the error of the first game's preset: {told}")
            check(hw == [{str(dev / "SHO"): 50}] and shown == [],
                  f"S2: only the second game's preset written: {hw} {shown}")
            check(win.active_preset == good and win.preset_state == "applied"
                  and (dev / "SHO").read_text().strip() == "50",
                  f"S2: the second game's preset applied: {win.active_preset} "
                  f"{win.preset_state}")
            check(notes and not any("Deep" in str(n) for n in notes + desktop),
                  f"S2: no message for the preset nested too deeply: {notes} {desktop}")
            check(win._game_watch.running == {"process:j3deep", "process:j3good"},
                  f"S2: both games seen running: {win._game_watch.running}")
            hw.clear()
            shown.clear()
            again = win._check_games()          # still running: nothing again
            check(again == GLib.SOURCE_CONTINUE and hw == [] and shown == []
                  and j3_close_error() is None,
                  f"S2: nothing applied again while they run: {hw} {shown}")
            running.clear()
            win._check_games()
            check(win._game_watch.running == set() and hw == [] and shown == [],
                  f"S2: both stopped: {win._game_watch.running}")
        finally:
            if restore is not None:
                restore()
            games.running_games = real_running
            win._game_watch = real_watch
            win.games_page.games = games_before
            win.__dict__.pop("_notify", None)
            win.__dict__.pop("_desktop_notify", None)
            j3_close_error()                    # left only if a check failed
            win.preset_display_row.set_active(False)
            deep.unlink(missing_ok=True)
            good.unlink(missing_ok=True)
            win._apply_preset(gt3, bound=win._capture_values())  # as the next steps expect
            complete_preset_readback()
            win._presets_changed()
        check(win.active_preset == gt3 and (dev / "SHO").read_text().strip() == "40"
              and config.get_setting("preset_on_display") is None,
              "S2: GT3 active again, the display option off, as the next steps expect")
    yield "game preset nested too deeply", j3_game_with_deep_preset

    def j3_deep_in_a_slot():
        """S3: a preset applied as confirmed in a slot is replaced outside
        Understeer by one nested too deeply; back in that slot: no preset
        active, its confirmation dropped, not applied again, nothing
        written to the wheelbase or the display."""
        two = config.preset_path("Slot Deep")
        config.write_preset(two, "Slot Deep", {"SHO": 30})
        win._presets_changed()
        first = int((dev / "SLOT").read_text())
        second = 2 if first != 2 else 3
        restore = None

        def j3_on_slot(slot, sho):
            """The wheelbase switched slots: they hold their own values."""
            (dev / "SLOT").write_text(f"{slot}\n")
            (dev / "SHO").write_text(f"{sho}\n")
            win._load_from_device()
        try:
            # Prepared the usual way: applied as confirmed in the second slot
            win.preset_display_row.set_active(True)
            check(win.active_preset == gt3 and win.preset_state == "applied",
                  f"S3: GT3 applied first: {win.preset_state}")
            j3_on_slot(second, 70)
            win._apply_preset(two, bound=win._capture_values())
            complete_preset_readback()
            info = win._confirmed_here
            check(win.active_preset == two and win.preset_state == "applied"
                  and info is not None and info.path == two,
                  f"S3: Slot Deep applied as confirmed: {win.preset_state} {info}")
            key = info.slot_key if info is not None else None
            j3_on_slot(first, 40)
            check(win.active_preset == gt3 and win._slot_presets.get(key) == two
                  and win._slot_confirmed.get(key) is info,
                  f"S3: Slot Deep kept as confirmed for its slot: {win._slot_presets}")
            two.write_bytes(j3_deep_65("Slot Deep"))    # replaced outside Understeer
            # What is checked: switching back to that slot
            hw, shown, restore = j3_watch_writes()
            j3_on_slot(second, 30)
            check(win.active_preset is None and win.preset_state is None
                  and win._confirmed_here is None and key not in win._slot_presets
                  and key not in win._slot_confirmed,
                  f"S3: no preset active, its confirmation dropped: {win.active_preset} "
                  f"{win.preset_state} {win._slot_presets} {win._slot_confirmed}")
            check(win.tray_preset_mark() == (False, "")
                  and not any(e[2] for e in application._tray_presets() if len(e) == 3),
                  f"S3: nothing checked in the tray: {win.tray_preset_mark()}")
            check(hw == [] and shown == [] and win.get_visible_dialog() is None,
                  f"S3: nothing written, not applied again, no dialog: {hw} {shown}")
            restore()
            restore = None
        finally:
            if restore is not None:
                restore()
            win.preset_display_row.set_active(False)
            two.unlink(missing_ok=True)
            j3_on_slot(first, 40)
            win._presets_changed()
        check(win.active_preset == gt3 and config.get_setting("preset_on_display") is None,
              "S3: GT3 active again, the display option off, as the next steps expect")
    yield "slot preset nested too deeply", j3_deep_in_a_slot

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
            win._apply_preset(gt3, bound=win._capture_values())
            complete_preset_readback()
            check("Remove “Test GT3” from Slot" in menu_entries(),
                  f"offered in the Presets menu: {menu_entries()}")
            win.rows["SHO"].set(60, silent=False)   # an unsaved change
            win.flush_live()
            values = tuning_state()
            win.activate_action("win.remove-preset-from-slot", None)
            check(win.active_preset is None
                  and win.preset_label.get_label() == "Presets",
                  f"no preset active: {win.preset_label.get_label()!r}")
            check(tuning_state() == values and win.rows["SHO"].get() == 60,
                  "the values stay, nothing written")
            check(gt3.read_text() == stored, "the preset itself stays as it is")
            check(display_text() == "Tes", f"removing a preset leaves the display alone: {display_text()!r}")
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
            win._apply_preset(gt3, bound=win._capture_values())  # as the next steps expect
            complete_preset_readback()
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
        device_files = tuning_state()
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
        check(tuning_state() == device_files, "the wheelbase was not written")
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
        save_into(win, gt3, "Test GT3")      # as the next steps expect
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

    # The Presets page with more presets than fit: its head stays, the
    # search, and scrolling while a preset is dragged near an edge
    many = {f"Find {letter}": config.preset_path(f"Find {letter}")
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWX"}
    many_view = []

    def preset_names(widget):
        return [w.get_label() for w in walk(widget) if isinstance(w, Gtk.Label)
                and "preset-name" in w.get_css_classes()]

    def many_presets():
        many_view.append(win.views.get_visible_child_name())
        for i, (name, path) in enumerate(many.items()):
            config.write_preset(path, name, {"FF": 50},
                                "Finders" if i < 12 else "Others")
        win._select_page("presets")
        win._presets_changed()
    yield "many presets", many_presets

    def head_stays():
        page, entry = win.preset_scroll.page, win.preset_search_entry
        place = page.get_vadjustment()
        fixed = (entry, win.preset_selection.button)
        check(entry.get_mapped() and not any(w.is_ancestor(page) for w in fixed),
              "search and buttons outside of what scrolls")
        check(win.presets_box.is_ancestor(page), "the presets scroll")
        check(place.get_upper() > place.get_page_size() + 200,
              f"longer than the page: {place.get_upper()} {place.get_page_size()}")
        before = [w.compute_bounds(win)[1].get_y() for w in fixed]
        place.set_value(150)
        check(settle(lambda: win.presets_box.compute_point(
            page, Graphene.Point())[1].y < 0), "scrolled")
        check([w.compute_bounds(win)[1].get_y() for w in fixed] == before,
              "the head stays in place")
        entry.set_text("finders b")
    yield "head of the presets stays", head_stays

    def searched():
        entry, sel = win.preset_search_entry, win.preset_selection
        check(settle(lambda: preset_names(win.presets_box) == ["Find B"]),
              f"found by name and folder: {preset_names(win.presets_box)}")
        check(list(win.folder_flows) == ["Finders"] and win.presets_flow is None,
              f"only folders with a match: {list(win.folder_flows)}")
        check(win.preset_scroll.page.get_vadjustment().get_value() == 0,
              "matches shown from the top")
        labels = [w.get_label() for w in walk(win.presets_box)
                  if isinstance(w, Gtk.Label)]
        check("Presets: 1/12" in labels, f"shown and all counted: {labels}")
        # Only what is shown can be chosen and deleted
        sel.start()
        sel.all_button.emit("clicked")
        check(sel.keys == {str(many["Find B"])}, f"chosen: {sel.keys}")
        entry.set_text("find c")
        check(settle(lambda: preset_names(win.presets_box) == ["Find C"])
              and not sel.keys and not sel.delete_button.get_sensitive(),
              f"no longer shown, no longer chosen: {sel.keys}")
        sel.stop()
        # The folder is deleted with all it holds, so that is asked about
        delete = next(w for w in walk(win.presets_box) if isinstance(w, Gtk.Button)
                      and w.get_tooltip_text() == "Delete Folder")
        delete.emit("clicked")
        d = win.get_visible_dialog()
        check(isinstance(d, Adw.AlertDialog) and "Presets in it: 12." in d.get_body(),
              f"all presets of the folder: {d and d.get_body()}")
        answer("cancel")
        check(all(p.exists() for p in many.values()), "nothing deleted")
        entry.set_text("no such preset")
        check(settle(lambda: not preset_names(win.presets_box))
              and any(isinstance(w, Gtk.Label) and w.get_label() == "No presets found"
                      for w in walk(win.presets_box)), "nothing found is told")
        check(entry.get_visible(), "the search stays")
        # Esc empties the search, once more ends choosing
        sel.start()
        entry.emit("stop-search")
        check(entry.get_text() == "" and sel.active, "Esc empties the search first")
        check(settle(lambda: len(preset_names(win.presets_box)) > len(many)),
              "all presets again")
        entry.emit("stop-search")
        check(not sel.active, "Esc in the empty search ends choosing")
    yield "presets searched", searched

    def edge_scrolled():
        scroll = win.preset_scroll
        page, place = scroll.page, scroll.page.get_vadjustment()
        height = page.get_height()
        x = page.get_width() / 2

        def marked():
            return [w for w in win._drop_targets
                    if w.get_state_flags() & Gtk.StateFlags.DROP_ACTIVE]

        def under(y):
            widget = page.pick(x, y, Gtk.PickFlags.DEFAULT)
            while widget is not None and widget not in win._drop_targets:
                widget = widget.get_parent()
            return [widget] if widget is not None else []
        try:
            check(speed(height / 2, height) == 0 and speed(59, height) < 0
                  and speed(0, height) < speed(30, height)
                  and speed(height, height) == -speed(0, height)
                  and speed(20, 40) == 0 and speed(0, 0) == 0,
                  "faster nearer the edge, still in the middle")
            place.set_value(0)
            scroll.pointer(x, height - 1)
            check(not scroll._tick and not marked(), "no preset dragged, no scrolling")
            scroll.start()
            scroll.pointer(x, height - 1)
            # The pointer rests, the page goes on to its end
            end = place.get_upper() - place.get_page_size()
            check(settle(lambda: place.get_value() >= end - 1),
                  f"scrolled down: {place.get_value()} of {end}")
            check(settle(lambda: marked() == under(height - 1) == []),
                  f"nothing to drop on in the margin at the end: {len(marked())}")
            # In the last folder, above its padding and the margin
            last = win._drop_targets[-1:]
            place.set_value(0)          # placed anew with the next frame
            check(settle(lambda: under(height - 30) != last), "at the top again")
            scroll.pointer(x, height - 30)
            check(marked() == under(height - 30) and marked() != last,
                  "highlighted at the start")
            check(settle(lambda: place.get_value() >= end - 1),
                  f"scrolled down again: {place.get_value()} of {end}")
            check(settle(lambda: under(height - 30) == last),
                  "the last folder is below the resting pointer")
            check(settle(lambda: marked() == last),
                  "and highlighted, no other: "
                  f"{[win._drop_targets.index(w) for w in marked()]}")
            scroll.pointer(x, height / 2)
            check(settle(lambda: not scroll._tick), "stops in the middle")
            check(place.get_value() >= end - 1, "and stays there")
            scroll.pointer(x, 1)
            check(settle(lambda: place.get_value() < end - 100), "scrolls up")
            scroll.leave()
            stopped = place.get_value()
            check(not scroll._tick and not marked(), "stops off the page")
            scroll.pointer(x, 1)
            check(scroll._tick and scroll.active, "back on the page, on again")
            scroll.stop()
            check(not scroll._tick and not scroll.active and not marked()
                  and abs(place.get_value() - stopped) < 1, "stops when dropped")
            # The page built again during a drag: nothing scrolls on
            scroll.start()
            scroll.pointer(x, height - 1)
            win._rebuild_presets_list()
            check(not scroll._tick and not scroll.active, "stops when built again")
        finally:
            scroll.stop()
            win.preset_search_entry.set_text("")
            for path in many.values():
                path.unlink(missing_ok=True)
            config.set_setting("preset_folders", None)
            win._presets_changed()
            win._select_page(many_view[0])
    yield "presets scroll while dragged", edge_scrolled

    noted = {n: config.preset_path(n) for n in ("Note A", "Note B", "Note C")}

    long_b = "Note B, named longer than its column"

    def preset_note():
        a = noted["Note A"]
        config.write_preset(a, "Note A", {"FF": 40, "SHO": 30, "SEN": 900}, "Notes")
        config.write_preset(noted["Note B"], long_b, {"FF": 60, "SEN": 900, "DPR": 20},
                            "Notes")
        config.write_preset(noted["Note C"], "Note C", {"FF": 40, "SHO": 30, "SEN": 900})
        active, device_files = win.active_preset, tuning_state()
        win._presets_changed()

        def edit(text):
            win.activate_action("win.edit-preset-note",
                                GLib.Variant.new_string(str(a)))
            d = win.get_visible_dialog()
            held = d.note_buffer.get_text(*d.note_buffer.get_bounds(), False)
            d.note_buffer.set_text(text)
            return d, held

        def shown():
            return [(w.get_label(), w.get_tooltip_text())
                    for w in walk(win.presets_box) if isinstance(w, Gtk.Label)
                    and "preset-note" in w.get_css_classes()]
        text = "Porsche <b>&\nwet track"
        d, held = edit("x" * (config.MAX_NOTE + 1))
        check(held == "" and not d.save_button.get_sensitive(),
              "too long a note can't be saved")
        d.note_buffer.set_text(text)
        check(d.save_button.get_sensitive(), "short enough again")
        d.save_button.emit("clicked")
        d.force_close()
        check(config.preset_note(a) == text, f"kept: {config.preset_note(a)!r}")
        check(shown() == [("Porsche <b>& wet track", text)], f"on its tile: {shown()}")
        check(win._toast_text.get_label() == "Note on “Note A” saved",
              f"told: {win._toast_text.get_label()!r}")
        win._show_preset(a)
        d = win.get_visible_dialog()
        check(any(isinstance(w, Gtk.Label) and w.get_label() == text for w in walk(d)),
              "with the values too")
        d.force_close()
        shared = win._shared(a)
        check("Porsche" not in sharing.preset_json(*shared)
              and "Porsche" not in sharing.preset_text(*shared), "never shared")
        d, held = edit("not saved")
        check(held == text, f"edited again: {held!r}")
        d.force_close()
        check(config.preset_note(a) == text, "closed: as it was")
        check(win.active_preset == active and tuning_state() == device_files,
              "nothing applied, nothing written to the wheelbase")
    yield "preset note", preset_note

    def presets_compared():
        a, device_files = noted["Note A"], tuning_state()

        def table(d):
            rows = {}
            for r in walk(d):
                if isinstance(r, Adw.ActionRow) and not isinstance(r, Adw.ComboRow):
                    texts = [w.get_label() for w in walk(r) if isinstance(w, Gtk.Label)
                             and {"numeric", "accent"} & set(w.get_css_classes())]
                    rows[r.get_title()] = texts
            return rows

        def columns(d):
            """Where the names and values start, from the left."""
            return {round(w.compute_bounds(d)[1].get_x()) for w in walk(d)
                    if isinstance(w, Gtk.Label) and w.get_mapped()
                    and w.get_width_chars() > 0
                    and {"numeric", "accent"} & set(w.get_css_classes())}

        def told(d):
            return next(g.get_description() for g in walk(d)
                        if isinstance(g, Adw.PreferencesGroup) and g.get_description())
        try:
            win.activate_action("win.compare-preset", GLib.Variant.new_string(str(a)))
            d = win.get_visible_dialog()
            names = [d.compare_row.get_model().get_string(i)
                     for i in range(d.compare_row.get_model().get_n_items())]
            check("Note C" in names and f"Notes – {long_b}" in names
                  and "Notes – Note A" not in names, f"the other presets: {names}")
            d.compare_row.set_selected(names.index(f"Notes – {long_b}"))
            check(table(d) == {"Setting": ["Note A", short(long_b, 34)],
                               "Force Feedback Strength": ["40 %", "60 %"],
                               "Wheel Vibration": ["30 %", "not set"],
                               SETTINGS_BY_ID["DPR"]["label"]: [
                                   "not set", format_value(SETTINGS_BY_ID["DPR"], 20)]},
                  f"only what differs: {table(d)}")
            check(settle(lambda: long_b in [
                w.get_label() for w in walk(d.compare_row)
                if isinstance(w, Gtk.Label) and w.get_mapped()]),
                  "the chosen one is shown")
            check(settle(lambda: len(columns(d)) == 2 and 0 not in columns(d)),
                  f"the names stand above their values: {columns(d)}")
            check(told(d) == "Settings that differ: 3. The same in both: 1.",
                  f"counted: {told(d)!r}")
            d.compare_row.set_selected(names.index("Note C"))
            check(table(d) == {} and told(d) == "Both presets have the same settings.",
                  f"the same: {told(d)!r} {table(d)}")
            d.force_close()
            check(tuning_state() == device_files, "nothing written to the wheelbase")
        finally:
            close_dialogs(win)
            for path in noted.values():
                path.unlink(missing_ok=True)
            config.set_setting("preset_folders", None)
            win._presets_changed()
    yield "presets compared", presets_compared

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

    def trash_skips_unusable_entries():
        folder = scratch / "trash-unusable"
        folder.mkdir()
        good = folder / "good.json"
        bad = folder / "broken.json"
        bad_date = folder / "invalid-date.json"
        restored = config.preset_path("Trash Smoke Restore")
        content = '{"name":"Trash Smoke Restore","values":{"FF":40}}\n'
        good.write_text(json.dumps({"kind": "preset", "name": "Trash Smoke Restore",
                                    "deleted": 100, "content": content}), encoding="utf-8")
        bad.write_bytes(b"{broken")
        bad_date.write_text(json.dumps({"kind": "preset", "deleted": float("inf"),
                                        "content": "{}"}), encoding="utf-8")
        before = {p: (p.read_bytes(), config.file_seen(p)) for p in (bad, bad_date)}
        real_folder = trash._folder
        try:
            trash._folder = lambda: folder
            shown = win._show_trash("preset")
            rows = [r for r in walk(shown.rows) if isinstance(r, Adw.ActionRow)]
            check([r.get_title() for r in rows] == ["Trash Smoke Restore"],
                  "only the usable trash entry has a row")
            win._restore_from_trash(shown.items[0])
            check(restored.is_file() and restored.read_bytes() == content.encode()
                  and not good.exists(), "valid neighbour was restored intact")
            check(not shown.items and not shown.empty_button.get_sensitive(),
                  "the refreshed dialog has no remaining usable entries")
            check(set(folder.iterdir()) == set(before)
                  and {p: (p.read_bytes(), config.file_seen(p)) for p in before} == before,
                  "the damaged entries remain untouched")
        finally:
            close_dialogs(win)
            trash._folder = real_folder
            restored.unlink(missing_ok=True)
            win._presets_changed()
    yield "trash skips unusable entries", trash_skips_unusable_entries

    def trash_reports_incomplete_empty():
        folder = scratch / "trash-refused"
        folder.mkdir()
        good, kept = folder / "removed.json", folder / "kept.json"
        for path in (good, kept):
            path.write_text(json.dumps({"kind": "preset", "deleted": 100,
                                        "content": "{}"}), encoding="utf-8")
        unrelated = folder / "kept.cover.png"
        unrelated.write_bytes(b"unrelated to the selected preset")
        before = {p: (p.read_bytes(), config.file_seen(p)) for p in (kept, unrelated)}
        real_folder, real_unlink = trash._folder, os.unlink
        records = []

        class Capture(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        def refuse_one(name, *, dir_fd=None):
            if (name == kept.name and dir_fd is not None
                    and os.path.samestat(os.fstat(dir_fd), folder.stat())):
                raise PermissionError(errno.EACCES, "synthetic trash cleanup failure", kept)
            return real_unlink(name, dir_fd=dir_fd)

        logger = logging.getLogger("understeer.window")
        handler = Capture()
        logger.addHandler(handler)
        try:
            trash._folder = lambda: folder
            shown = win._show_trash("preset")
            confirm = win._ask_empty_trash("preset")
            heading = "Trash Removal Incomplete"
            body = "Removed: 1. Left unchanged: 1. Partly removed: 0."
            expect_error(f"{heading}: {body}")
            try:
                os.unlink = refuse_one
                confirm.emit("response", "empty")
            finally:
                os.unlink = real_unlink
            dialog = win.get_visible_dialog()
            check(isinstance(dialog, Adw.AlertDialog) and dialog.get_heading() == heading
                  and dialog.get_body() == body, "trash removal reports the actual outcome")
            check(not good.exists() and set(folder.iterdir()) == set(before)
                  and {p: (p.read_bytes(), config.file_seen(p)) for p in before} == before,
                  "only the removable entry is gone")
            check([i["id"] for i in shown.items] == ["kept"] and shown.empty_button.get_sensitive(),
                  "the remaining entry is still shown")
            check([msg for msg in records if "emptied" in msg or "deleted for good" in msg]
                  == ["Trash entries deleted for good (preset): 1"],
                  "the cleanup did not log a false success")
        finally:
            close_dialogs(win)
            trash._folder = real_folder
            logger.removeHandler(handler)
    yield "trash reports incomplete empty", trash_reports_incomplete_empty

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
            win._apply_preset(bad, bound=win._capture_values())
            check(win.rows["SHO"].get() == 30, "the valid values of a damaged preset applied")
            win._apply_preset(broken, bound=win._capture_values())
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
        """No write access (writable False): changes wait for Apply."""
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
            check(outcome == "unchanged" and not win.pending,
                  f"nothing waits for what the wheelbase has: {outcome} {win.pending}")
            # The preset of a game that starts while the window is closed
            config.write_preset(waiting, "Waiting", {"FF": ff - 10})
            win._presets_changed()
            win._desktop_notify = lambda *a: None
            win.go_to_background(announce=False)
            win._apply_preset(waiting, game="Some Game", bound=win._capture_values())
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

    def write_core():
        """_apply_values() and _flush_pending() go through _place_values()
        and _write_pending(). The writes, reads, status lines and messages
        expected here: one write_tuning() of pending as it was, under a
        permit of the app's guard, then _read_state() of every id handed
        on, in that order; the helpers' facts are checked too. Failures
        come from the fake driver (drv.fail), so the guard's own handling
        of them is what is checked: the first ends the batch, and value
        writes are held back after it (REFUSED_LOCKED).

        Nothing is read again from the wheelbase (_load_from_device() would
        set new undo baselines and could follow a slot): what the step
        changes is kept before and put back afterwards, and checked."""
        TunerWindow = window_module.TunerWindow
        names = ("_read_state", "_notify", "_set_status", "_place_values",
                 "_write_pending")
        touched = ("FF", "SHO", "FOR", "SEN")
        # Where the fake wheelbase was made at the top of this file: below
        # the scratch folder test_ui.py set up and check_environment() checked
        fake = os.path.join(os.path.realpath(scratch), "sysfs", "ftec_tuning",
                            dev.name)
        allowed = {os.path.join(str(dev), a) for a in VALUES}

        def fake_dir():
            """dev is that folder itself: no link, none on the way to it."""
            return (not os.path.islink(dev) and os.path.isdir(dev)
                    and os.path.realpath(dev) == fake)

        def fake_file(p):
            """p is a setting file of the fake wheelbase: one of its paths,
            a plain file in that folder, no link, no second name."""
            if p not in allowed or not fake_dir() or os.path.islink(p):
                return False
            try:
                links = os.lstat(p).st_nlink
            except OSError:
                return False            # not there: no fake file either
            return (os.path.isfile(p) and links == 1 and os.path.realpath(p)
                    == os.path.join(fake, os.path.basename(p)))

        def not_fake(attr_ids):
            return [a for a in attr_ids
                    if not fake_file(os.path.join(str(dev), a))]

        # The state the step starts from, as "no write access" leaves it:
        # first where it reads and writes, before anything is read there
        if not (win.device_path == str(dev) and fake_dir()):
            check(False, "write core: not run, not the fake wheelbase: "
                         f"{win.device_path!r}")
            return
        odd = not_fake(touched)
        if odd:
            check(False, f"write core: not run, no fake files: {odd}")
            return
        problems = [what for what, ok in (
            ("nothing pending", not win.pending),
            ("no live write waiting", not win._live_timer),
            ("its tiles supported", all(win.rows[a].row.get_sensitive()
                                        for a in touched)),
            ("no stand-ins in place", window_module.write_tuning
             is device.write_tuning and not drv.fail and all(
                 getattr(getattr(win, n), "__func__", None) is getattr(TunerWindow, n)
                 for n in names)),
        ) if not ok]
        # Only then read them, through the window's own _read_value()
        if not problems and not all(win.device_values.get(a) == win._read_value(a)
                                    for a in touched):
            problems.append("device_values as on the fake wheelbase")
        check(not problems, f"write core: not run, not as expected: {problems}")
        if problems:
            return
        odd = not_fake(touched)         # again, just before they are kept
        if odd:
            check(False, f"write core: not run, no fake files: {odd}")
            return
        kept = dict(
            writable=win.writable, device_values=dict(win.device_values),
            files={a: (dev / a).read_bytes() for a in touched},
            shown={a: r.get() for a, r in win.rows.items()},
            baselines={a: r.baseline for a, r in win.rows.items()},
            supported={a: r.row.get_sensitive() for a, r in win.rows.items()},
            states=tile_states(win),
            active=(win.active_preset, dict(win.active_values)),
            slot=(win._preset_slot, dict(win._slot_presets)))
        real_write, real_read = window_module.write_tuning, win._read_state
        real_notify, real_status = win._notify, win._set_status
        device_path = win.device_path
        events, facts = [], []
        # What the next write and reads give: {id: errno} whose write() the
        # driver fails (drv.fail), ids not read back, a slot reported
        # between the app's check and the write (the guard refuses then)
        failing, unread, moved = {}, set(), []

        def write(permit, values):
            events.append(("write", [(path(a), v) for a, v in values.items()]))
            folder = getattr(getattr(permit, "expectation", None), "folder", None)
            outside = [a for a in values
                       if not fake_file(os.path.join(str(dev), a))]
            if outside or folder != fake:   # never handed on
                raise AssertionError(f"write outside the fake wheelbase: "
                                     f"{folder} {outside}")
            if not (isinstance(permit, device.TuningPermit)
                    and permit.guard is win.tuning_guard
                    and permit.op == device.OP_VALUES):
                raise AssertionError(f"not a value permit of the app's guard: "
                                     f"{permit!r}")
            if moved:
                wb_report(SLOT=moved[0])
            drv.fail.update(failing)
            try:
                return real_write(permit, values)
            finally:
                drv.fail.clear()

        def lift_lock():
            """After a value write failed, the guard holds value writes back
            until the wheelbase reports another slot or menu: played here as
            such a report and back, read by the guard itself (check_tuning());
            nothing of the window is told or changed, nothing written."""
            slot = (dev / "SLOT").read_text()
            wb_report(SLOT=2 if slot.strip() != "2" else 3)
            try:
                expected, why = device.expect_tuning(win.tuning_guard, str(dev),
                                                     win.slot_count)
                if why is None:
                    _permit, why = device.check_tuning(
                        win.tuning_guard, expected, device.OP_VALUES, {"FF"})
            finally:
                (dev / "SLOT").write_text(slot)
            win._load_from_device()
            return why

        def read(attr_id):
            got = UNREAD_EIO if attr_id in unread else real_read(attr_id)
            events.append(("read", attr_id, got[1]))
            return got

        def notify(text, button=None, action=None):
            phase = ("checking notice" if text.startswith(
                "The driver accepted the preset writes. Checking the values.") else "notify")
            events.append((phase, text, button))
            real_notify(text, button, action)

        def status(text):
            events.append(("status", text))
            real_status(text)

        def place(v):
            facts.append(TunerWindow._place_values(win, v))
            return facts[-1]

        def write_pending():
            facts.append(TunerWindow._write_pending(win))
            return facts[-1]

        def run(call, *args):
            events.clear()
            facts.clear()
            return call(*args)

        def path(attr_id):              # as _attr_file() makes it
            return os.path.join(win.device_path, attr_id)

        def other(attr_id, *choices):
            return next(v for v in choices if v != win.device_values[attr_id])

        def is_file(attr_id, value):
            return (dev / attr_id).read_text().strip() == str(value)

        synced = ("status", i18n._("In sync with the driver"))
        incomplete = ("status", i18n._(
            "Some tuning values or the slot could not be read reliably"))
        waiting = ("status", i18n._("Changes not applied yet"))
        put = []                            # the stand-ins in place
        try:
            window_module.write_tuning = write
            for name, stand_in in zip(names, (read, notify, status, place,
                                              write_pending)):
                setattr(win, name, stand_in)
                put.append(name)
            ff1, ff2, ff3 = other("FF", 41, 42), 43, 44
            sho1, sho2 = other("SHO", 40, 50), 60
            fo1 = other("FOR", 70, 80)

            # 1. Every value supported, written directly
            win.writable = True
            result = run(win._apply_values, {"FF": ff1, "SHO": sho1}, "one")
            check(result == ("written", []), f"1: {result}")
            check(events == [("write", [(path("FF"), ff1), (path("SHO"), sho1)]),
                             ("read", "FF", ff1), ("read", "SHO", sho1),
                             synced, ("notify", "one — The driver accepted the "
                                      "changes and readback matched.", None)],
                  f"1: written in one go, then read back: {events}")
            placed, written = facts
            check(dict(placed.queued) == {"FF": ff1, "SHO": sho1}
                  and placed.left_out == () and not placed.skipped
                  and dict(placed.shown) == {"FF": ff1, "SHO": sho1}
                  and not placed.adjusted and placed.change("FF") == "added",
                  f"1: placed {placed}")
            check(dict(written.paths) == {"FF": path("FF"), "SHO": path("SHO")}
                  and dict(written.writes) == {path("FF"): ff1, path("SHO"): sho1}
                  and written.failed == () and written.failed_ids == ()
                  and written.unmatched == () and written.ok == ("FF", "SHO")
                  and dict(written.readback) == {"FF": ff1, "SHO": sho1}
                  and written.errors == written.refused == written.not_tried == (),
                  f"1: written {written}")
            check(drv.values()[-2:] == [("FF", str(ff1)), ("SHO", str(sho1))],
                  f"1: the driver got each once: {drv.values()[-2:]}")
            check(not win.pending and is_file("FF", ff1) and is_file("SHO", sho1),
                  f"1: on the wheelbase, nothing pending: {win.pending}")
            try:
                placed.queued["FF"] = 0
                check(False, "1: facts can be changed")
            except TypeError:
                pass

            # 2. The same value again, written directly: written all the same
            result = run(win._apply_values, {"FF": ff1})
            check(result == ("written", []) and events == [
                ("write", [(path("FF"), ff1)]), ("read", "FF", ff1),
                synced], f"2: written again: {result} {events}")
            check(dict(facts[0].queued) == {"FF": ff1}, f"2: {facts[0]}")

            # 3. The value the wheelbase has, no write access
            win.writable = False
            result = run(win._apply_values, {"FF": ff1}, "three")
            check(result == ("unchanged", []) and events == [
                synced, ("notify", "three — Values match the last readings "
                         "from the driver.", None)],
                f"3: nothing to write, nothing asked: {result} {events}")
            placed, = facts
            check(placed.left_out == ("FF",) and not placed.queued
                  and placed.change("FF") == "left out" and not win.pending,
                  f"3: left out: {placed}")

            # 4. Another value, no write access: waits for Apply
            result = run(win._apply_values, {"FF": ff2}, "four")
            check(result == ("pending", []) and events == [
                waiting, ("notify", "four — Changes not applied yet", None)]
                and win.pending == {"FF": ff2}
                and is_file("FF", ff1), f"4: waits: {result} {events}")
            check(facts[0].change("FF") == "added"
                  and dict(facts[0].pending_after) == {"FF": ff2}, f"4: {facts[0]}")

            # 9. A new value for a pending one
            result = run(win._apply_values, {"FF": ff3})
            placed, = facts
            check(result == ("pending", []) and events == [waiting]
                  and win.pending == {"FF": ff3} and placed.change("FF") == "replaced"
                  and dict(placed.pending_before) == {"FF": ff2},
                  f"9: replaced: {result} {events} {placed}")

            # 10. The pending value asked for again, then the wheelbase's one
            result = run(win._apply_values, {"FF": ff3})
            check(result == ("pending", []) and win.pending == {"FF": ff3}
                  and facts[0].change("FF") == "again"
                  and dict(facts[0].pending_before) == dict(facts[0].pending_after),
                  f"10: again: {result} {facts[0]}")
            result = run(win._apply_values, {"FF": ff1})
            check(result == ("unchanged", []) and events == [synced]
                  and not win.pending and facts[0].change("FF") == "removed",
                  f"10: taken out of pending: {result} {events} {facts[0]}")

            # 8. A change pending before: not one of the values applied
            win.rows["FOR"].set(fo1, silent=False)      # by hand
            check(win.pending == {"FOR": fo1} and not win._live_timer,
                  f"8: pending by hand, no live write: {win.pending}")
            result = run(win._apply_values, {"FF": ff2})
            placed, = facts
            check(result == ("pending", []) and placed.earlier == ("FOR",)
                  and placed.change("FOR") is None and dict(placed.queued) == {"FF": ff2}
                  and win.pending == {"FOR": fo1, "FF": ff2},
                  f"8: kept apart: {result} {placed}")
            # 15./16. Apply: both in one go, in the order pending has them
            result = run(win._flush_pending)
            check(result == [] and events == [
                ("write", [(path("FOR"), fo1), (path("FF"), ff2)]),
                ("read", "FOR", fo1), ("read", "FF", ff2), synced],
                f"15: Apply: {result} {events}")
            check(dict(facts[0].readback) == {"FOR": fo1, "FF": ff2}
                  and facts[0].ok == ("FOR", "FF") and not win.pending,
                  f"15: read back, also what was pending before: {facts[0]}")

            # 7. Nothing pending
            result = run(win._flush_pending)
            check(result == [] and events == [] and facts == [None],
                  f"7: nothing written, nothing told: {result} {events} {facts}")

            # 5. Partly not provided by the driver, and an id without a tile
            win.writable = True
            win.rows["SHO"].set_supported(False)
            result = run(win._apply_values, {"FF": ff1, "SHO": sho2, "XYZ": 5}, "five")
            placed = facts[0]
            check(result == ("written", []) and events == [
                ("write", [(path("FF"), ff1)]), ("read", "FF", ff1), synced,
                ("notify", "five — The driver accepted the changes and readback "
                 "matched. Skipped settings: SHO, XYZ.", None)]
                and win.rows["SHO"].get() == sho1,
                f"5: only FF written: {result} {events}")
            check(dict(placed.skipped) == {"SHO": "not provided", "XYZ": "no control"}
                  and dict(placed.queued) == {"FF": ff1}, f"5: skipped: {placed}")

            # 6. No applicable values: no batch and no success message
            result = run(win._apply_values, {"SHO": sho2, "XYZ": 5}, "six")
            check(result == ("skipped", []) and events == [
                ("notify", "six — No applicable settings. Skipped settings: SHO, XYZ.", None)]
                  and facts[1] is None and not facts[0].shown,
                  f"6: nothing written: {result} {events} {facts}")
            win.rows["SHO"].set_supported(True)

            # 11. The steering angle as its tile shows it: in steps of ten,
            # and kept within the wheelbase's range by GTK
            upper = int(win.rows["SEN"].adj.get_upper())
            check(upper == win.angle_max == 2520, f"11: up to {upper}")
            for asked, shown in ((1085, 1080), (upper + 80, upper)):
                result = run(win._apply_values, {"SEN": asked})
                placed = facts[0]
                check(result == ("written", []) and events[:2] == [
                    ("write", [(path("SEN"), shown)]), ("read", "SEN", shown)]
                    and win.rows["SEN"].get() == shown
                    and placed.adjusted == {"SEN": shown}
                    and dict(placed.queued) == {"SEN": shown},
                    f"11: {asked} shown and written as {shown}: {events} {placed}")

            # 12. No wheelbase: shown, nothing queued or written
            win.device_path = None
            try:
                result = run(win._apply_values, {"FF": ff3}, "twelve")
            finally:
                win.device_path = device_path
            placed, = facts
            check(result == ("no device", []) and events == [
                ("notify", "twelve — Changes shown locally. No device is connected.", None)]
                and win.rows["FF"].get() == ff3
                and dict(placed.shown) == {"FF": ff3} and not placed.queued
                and placed.left_out == () and is_file("FF", ff1),
                f"12: without a wheelbase: {result} {events} {placed}")

            # 13. The second write fails (the driver rejects the value): the
            # first stays written, the one that failed isn't
            failing.update(SHO=errno.EINVAL)
            result = run(win._apply_values, {"FF": ff3, "SHO": sho2}, "thirteen")
            failing.clear()
            check(result == ("failed", ["SHO"]) and events == [
                ("write", [(path("FF"), ff3), (path("SHO"), sho2)]),
                ("read", "FF", ff3), ("read", "SHO", sho1), synced,
                ("status", i18n._("Write failed: {names}").format(names="SHO")),
                ("notify", with_hold(
                    i18n._("Written: {names}.").format(names="FF") + " "
                    + i18n._("Could not write: {names}.").format(names="SHO")),
                 i18n._("Report…"))], f"13: told: {result} {events}")
            written = facts[1]
            check(written.failed == (path("SHO"),) and written.failed_ids == ("SHO",)
                  and written.ok == ("FF",) and written.unmatched == ()
                  and written.errors == (("SHO", os.strerror(errno.EINVAL)),)
                  and written.refused == () and written.not_tried == ()
                  and dict(written.readback) == {"FF": ff3, "SHO": sho1}
                  and is_file("SHO", sho1) and win.rows["SHO"].get() == sho1,
                  f"13: by the exact id: {written}")
            # 13a. Held back after it: nothing placed, queued or written
            mark = drv.mark()
            result = run(win._apply_values, {"FF": ff1}, "locked")
            check(result == ("refused", ["FF"]) and facts == [] and events == [
                ("status", i18n._("Not written")),
                ("notify", window_module.refusal_text(device.REFUSED_LOCKED), None)]
                and drv.writes[mark:] == [] and not win.pending
                and win.rows["FF"].get() == ff3 and is_file("FF", ff3),
                f"13a: held back, told why, no success told: {result} {events}")
            win.rows["FF"].set(ff1, silent=False)       # by hand, live
            win.flush_live()
            check(drv.writes[mark:] == [] and not win.pending
                  and win.rows["FF"].get() == ff3,
                  f"13a: a live change neither: {win.pending}")
            check(lift_lock() is None, "13a: lifted by another slot read")
            # 13b. The first write fails (sending it, after the driver
            # changed its copy): the batch ends there, the rest is never
            # tried; the value read back doesn't make it a written one
            failing.update(FF=errno.EIO)
            mark = drv.mark()
            result = run(win._apply_values, {"FF": ff2, "SHO": sho2})
            failing.clear()
            written = facts[1]
            check(result == ("failed", ["FF", "SHO"])
                  and drv.writes[mark:] == [(dev.name, "FF", str(ff2))]
                  and written.ok == () and written.failed_ids == ("FF", "SHO")
                  and written.errors == (("FF", os.strerror(errno.EIO)),)
                  and written.not_tried == ("SHO",) and written.refused == ()
                  and dict(written.readback) == {"FF": ff2, "SHO": sho1}
                  and is_file("SHO", sho1) and events[-1] == (
                      "notify", with_hold(
                          i18n._("Could not write: {names}.").format(names="FF")
                          + " " + i18n._("Not tried after that: {names}.").format(
                              names="SHO")), i18n._("Report…")),
                  f"13b: SHO never tried: {result} {written} {events}")
            check(lift_lock() is None, "13b: lifted again")
            # 13c. Another slot reported between the window's check and the
            # write: the guard refuses it, nothing is tried, no lock
            moved[:] = [2 if (dev / "SLOT").read_text().strip() != "2" else 3]
            slot = (dev / "SLOT").read_text()
            mark = drv.mark()
            try:
                result = run(win._apply_values, {"FF": ff3})
            finally:
                moved.clear()
                (dev / "SLOT").write_text(slot)
            written = facts[1]
            check(result == ("failed", ["FF"]) and drv.writes[mark:] == []
                  and written.refused == (("FF", device.REFUSED_SLOT),)
                  and written.ok == () and written.errors == ()
                  and events[-2:] == [
                      ("status", i18n._("Not written: {names}").format(names="FF")),
                      ("notify", window_module.refusal_text(device.REFUSED_SLOT),
                       i18n._("Report…"))],
                  f"13c: refused, told why, nothing written: {result} {events}")
            result = run(win._apply_values, {"FF": ff1})
            check(result == ("written", []) and is_file("FF", ff1),
                  f"13c: no lock after a refusal: {result}")

            # 14. A value that can't be read back
            unread.add("SHO")
            result = run(win._apply_values, {"FF": ff2, "SHO": sho2}, "fourteen")
            unread.clear()
            check(result == ("unconfirmed", []) and events == [
                ("write", [(path("FF"), ff2), (path("SHO"), sho2)]),
                ("read", "FF", ff2), ("read", "SHO", None), incomplete,
                ("status", i18n._("Written, not read back: {names}").format(
                    names="SHO")),
                ("notify", "fourteen — Written, not read back: SHO", None)]
                and dict(facts[1].readback) == {"FF": ff2, "SHO": None}
                and facts[1].ok == ("FF", "SHO")
                and win.device_values["SHO"] is None,
                f"14: written, not read back: {result} {events} {facts}")

            # 17/18. The live path shows an exact reading and leaves a raw
            # value off the steps visible in the warning. The next poll
            # must neither undo the display decision nor write anything.
            for back, shown in ((70, 70), (35, sho1)):
                mark = drv.mark()
                drv.otherwise["SHO"] = str(back)
                try:
                    win.rows["SHO"].set(sho1, silent=False)
                    win.flush_live()
                finally:
                    drv.otherwise.pop("SHO")
                line = "Written, read back otherwise: SHO"
                if back != shown:
                    line += f"; Readback values cannot be shown: SHO={back}"
                check(win.status_label.get_label() == line
                      and win.device_values["SHO"] == back
                      and win.rows["SHO"].get() == shown,
                      f"17/18: live readback {back}: {win.status_label.get_label()}")
                win._check_device()
                check(since(mark) == [(dev.name, "SHO", str(sho1))]
                      and not win.pending and not win._live_timer
                      and win.device_values["SHO"] == back
                      and win.rows["SHO"].get() == shown
                      and win.status_label.get_label() == line,
                      f"17/18: next poll after {back}: {since(mark)}")

            # 19. A later write rejects the value. The report still names
            # the earlier accepted write with its missing or changed reading.
            for missing in (False, True):
                mark = drv.mark()
                if missing:
                    unread.add("FF")
                else:
                    drv.otherwise["FF"] = str(ff1)
                failing["SHO"] = errno.EINVAL
                try:
                    result = run(win._apply_values, {"FF": ff3, "SHO": sho2}, "mixed")
                finally:
                    failing.clear()
                    unread.clear()
                    drv.otherwise.pop("FF", None)
                detail = ("Written, not read back: FF" if missing
                          else "Written, read back otherwise: FF")
                check(result == ("failed", ["SHO"])
                      and since(mark) == [(dev.name, "FF", str(ff3)),
                                         (dev.name, "SHO", str(sho2))]
                      and facts[1].ok == ("FF",) and facts[1].failed_ids == ("SHO",)
                      and win.device_values["FF"] == (None if missing else ff1)
                      and win.rows["FF"].get() == (ff3 if missing else ff1)
                      and win.status_label.get_label() == "Write failed: SHO"
                      and events[-1] == ("notify", with_hold(
                          f"Written: FF. Could not write: SHO. Details: {detail}; "
                          "Readback values cannot be shown: SHO=35."),
                          "Report…")
                      and not win.pending and not win._live_timer,
                      f"19: mixed batch, unread={missing}: {result} {events}")
                check(lift_lock() is None, "19: lock released by another observed slot")

            # 20. Use the actual Undo All entry point and retain its original
            # target value. A different reading cannot produce a success toast.
            for row in win.rows.values():
                row.set_baseline(row.get())
            win.rows["FF"].set_baseline(ff1)
            win.rows["FF"].set(ff3)
            mark = drv.mark()
            drv.otherwise["FF"] = str(ff2)
            try:
                run(win._undo_all)
            finally:
                drv.otherwise.pop("FF")
            check(since(mark) == [(dev.name, "FF", str(ff1))]
                  and win.rows["FF"].baseline == ff1
                  and win.device_values["FF"] == win.rows["FF"].get() == ff2
                  and events[-1] == ("notify",
                                     "Undo All — Written, read back otherwise: FF", None)
                  and not win.pending and not win._live_timer,
                  f"20: Undo All: {since(mark)} {events}")
        finally:
            # The stand-ins first, each one that was put in place, so that
            # what follows runs on the window's own code again
            failing.clear()
            unread.clear()
            moved.clear()
            drv.fail.clear()
            for name in reversed(put):
                delattr(win, name)
            window_module.write_tuning = real_write
            win.device_path = device_path
            win._cancel_pending()       # nothing was pending before
            win.writable = kept["writable"]
            odd = not_fake(kept["files"])   # every one before the first write
            check(not odd, f"write core: not put back, no fake files: {odd}")
            if not odd:
                for a, data in kept["files"].items():
                    (dev / a).write_bytes(data)     # the fake wheelbase as it was
            win.device_values = dict(kept["device_values"])
            put_tile_states(win, kept["states"])
            for a, row in win.rows.items():
                if row.get() != kept["shown"][a]:
                    row.set(kept["shown"][a])           # silent: not queued
                row.set_baseline(kept["baselines"][a])
            win._update_preset_indicator()
        check(window_module.write_tuning is real_write
              and win._read_state == real_read and win._notify == real_notify
              and win._set_status == real_status
              and win._place_values.__func__ is TunerWindow._place_values
              and win._write_pending.__func__ is TunerWindow._write_pending,
              "write core: every stand-in taken away again")
        after = dict(
            writable=win.writable, device_values=dict(win.device_values),
            files=None if not_fake(touched) else  # not read: differs below
            {a: (dev / a).read_bytes() for a in touched},
            shown={a: r.get() for a, r in win.rows.items()},
            baselines={a: r.baseline for a, r in win.rows.items()},
            supported={a: r.row.get_sensitive() for a, r in win.rows.items()},
            states=tile_states(win),
            active=(win.active_preset, dict(win.active_values)),
            slot=(win._preset_slot, dict(win._slot_presets)))
        check(after == kept and not win.pending and not win._live_timer,
              "write core: left as found: " + ", ".join(
                  k for k in kept if after[k] != kept[k]))
    yield "write core", write_core

    def preset_results():
        """_apply_preset() tells what classify() makes of its values: the
        active preset and its mark, the tray, Undo, the display and the
        messages. Its writes and reads are those of _apply_values() (see
        "write core"): one write_tuning() of what is pending, then a read
        of every id handed on, in that order; nothing else is written.
        A write that fails is one the driver rejects (EINVAL: the value it
        had stays); the batch ends there, what comes after it isn't tried.
        The guard holds value writes back after it: let go before the next
        case (faults()) as a report of another slot would, see "write
        core" for that hold itself."""
        from understeer.ui import presets as presets_module
        TunerWindow = window_module.TunerWindow
        names = ("_read_state", "_notify", "_set_status", "_desktop_notify",
                 "_show_preset_name", "_finish_preset")
        # Every setting file: presets holding them all are applied below
        touched = tuple(win.rows)
        fake = os.path.join(os.path.realpath(scratch), "sysfs", "ftec_tuning",
                            dev.name)
        allowed = {os.path.join(str(dev), a) for a in VALUES}

        def fake_dir():
            return (not os.path.islink(dev) and os.path.isdir(dev)
                    and os.path.realpath(dev) == fake)

        def fake_file(p):
            if p not in allowed or not fake_dir() or os.path.islink(p):
                return False
            try:
                links = os.lstat(p).st_nlink
            except OSError:
                return False
            return (os.path.isfile(p) and links == 1 and os.path.realpath(p)
                    == os.path.join(fake, os.path.basename(p)))

        def not_fake(attr_ids):
            return [a for a in attr_ids
                    if not fake_file(os.path.join(str(dev), a))]

        # As "write core" leaves it; checked before anything is read there
        if not (win.device_path == str(dev) and fake_dir()):
            check(False, f"preset results: not run, not the fake wheelbase: "
                         f"{win.device_path!r}")
            return
        odd = not_fake(touched)
        if odd:
            check(False, f"preset results: not run, no fake files: {odd}")
            return
        problems = [what for what, ok in (
            ("nothing pending", not win.pending),
            ("no live write waiting", not win._live_timer),
            ("its tiles supported", all(win.rows[a].row.get_sensitive()
                                        for a in touched)),
            ("display option off", not config.get_setting("preset_on_display")),
            ("the fake display", win._display_path() is not None
             and os.path.realpath(win._display_path())
             == os.path.realpath(hid / "display")),
            ("window shown", not win._in_background),
            ("no stand-ins in place", window_module.write_tuning
             is device.write_tuning and not drv.fail and all(
                 getattr(getattr(win, n), "__func__", None) is getattr(TunerWindow, n)
                 for n in names)),
        ) if not ok]
        if not problems and not all(win.device_values.get(a) == win._read_value(a)
                                    for a in touched):
            problems.append("device_values as on the fake wheelbase")
        check(not problems, f"preset results: not run, not as expected: {problems}")
        if problems:
            return
        if not_fake(touched):
            check(False, "preset results: not run, fake files changed")
            return
        sen = win.rows["SEN"]

        def state():
            return dict(
                writable=win.writable, device_values=dict(win.device_values),
                files=None if not_fake(touched) else
                {a: (dev / a).read_bytes() for a in touched},
                shown={a: r.get() for a, r in win.rows.items()},
                baselines={a: r.baseline for a, r in win.rows.items()},
                supported={a: r.row.get_sensitive() for a, r in win.rows.items()},
                states=tile_states(win),
                active=(win.active_preset, dict(win.active_values),
                        win.preset_state, dict(win.preset_adjusted)),
                unwritten=win._preset_unwritten,      # c5b
                confirmed=(win._confirmed_here, dict(win._slot_confirmed)),   # E9-b
                unsure=win._slot_unsure,
                waiting=win._pending_preset,          # c5c
                slot=(win._preset_slot, dict(win._slot_presets)),
                upper=(int(win.rows["SEN"].adj.get_upper()),
                       win.rows["SEN"].has_auto),
                background=win._in_background,
                display=(config.get_setting("preset_on_display"),
                         win._display_shown),
                model=presets_module.PresetApply,
                # tiles whose set() is a stand-in of this step (c4)
                tile_stand_ins=sorted(a for a, r in win.rows.items()
                                      if "set" in vars(r)))
        kept = state()
        display_path = win._display_path()
        presets_dir = os.path.realpath(config.CONFIG_DIR)
        untold_message = "What became of the values of a preset can't be told"
        untold_logged = []
        # A tile that took another value than the one read back (c4)
        tile_messages = ("Tile %s took %s for %s read back; shows %s again",
                         "Tile %s shows %s: neither %s read back nor %s shown "
                         "before")
        tile_logged = []

        class Untold(logging.Handler):
            """The log entry of a PresetApply that can't be made, and those
            of a tile that took another value than the one read back."""
            def emit(self, record):
                if record.getMessage() == untold_message:
                    untold_logged.append(record.exc_info is not None)
                elif record.msg in tile_messages:
                    tile_logged.append((record.msg, record.args))
        untold_handler = Untold()
        real_write, real_read = window_module.write_tuning, win._read_state
        real_notify, real_status = win._notify, win._set_status
        real_show, real_display = win._show_preset_name, window_module.display.write
        real_finish = win._finish_preset
        device_path, violations = win.device_path, len(guard.violations)
        events = []
        # The test presets: "reserved" (checked not there, nothing written
        # yet), "made" (written by this step, a plain file there after
        # each write: saving may replace the file, so no inode is kept),
        # "gone" (renamed or deleted on purpose, checked not there).
        owned = {}
        failing, unread, otherwise = [], set(), {}
        held_back = []          # a write failed: the guard holds values back
        # c4: tiles greyed out once their setting is read back (a stand-in
        # of a tile that can't show it any more, not of the wheelbase)
        grey = set()
        display_results = []    # what the next display writes return

        def write(permit, values):
            events.append(("write", [(path(a), v) for a, v in values.items()]))
            folder = getattr(getattr(permit, "expectation", None), "folder", None)
            outside = [a for a in values if not fake_file(path(a))]
            if outside or folder != fake:   # never handed on
                raise AssertionError(f"write outside the fake wheelbase: "
                                     f"{folder} {outside}")
            if not (isinstance(permit, device.TuningPermit)
                    and permit.guard is win.tuning_guard
                    and permit.op == device.OP_VALUES):
                raise AssertionError(f"not a value permit of the app's guard: "
                                     f"{permit!r}")
            drv.fail.update(dict.fromkeys(failing, errno.EINVAL))
            try:
                result = real_write(permit, values)
            finally:
                drv.fail.clear()
            if result.failed:
                held_back[:] = [True]
            return result

        def let_go():
            """The guard's hold after a failed write let go, as a report of
            another slot and back does it (read by check_tuning()); nothing
            of the window is told or changed, nothing written."""
            if not held_back:
                return
            held_back.clear()
            slot = (dev / "SLOT").read_text()
            wb_report(SLOT=2 if slot.strip() != "2" else 3)
            try:
                expected, why = device.expect_tuning(win.tuning_guard, str(dev),
                                                     win.slot_count)
                if why is None:
                    _permit, why = device.check_tuning(
                        win.tuning_guard, expected, device.OP_VALUES, {"FF"})
            finally:
                (dev / "SLOT").write_text(slot)
            win._load_from_device()
            if why is not None:
                raise AssertionError(f"value writes still held back: {why}")

        def read(attr_id):
            if read_stage == "later read" and win.rows[attr_id].state == "not provided":
                got = (device.VALUE_MISSING, None, None)
            elif attr_id in unread:
                got = UNREAD_EIO
            elif attr_id in otherwise:
                # Read back as another value, taken as valid as it is (a
                # stand-in of the driver: not looked at by plausible())
                got = (device.VALUE_READY, otherwise[attr_id], None)
            elif not fake_file(os.path.join(win.device_path, attr_id)):
                raise AssertionError(f"read outside the fake wheelbase: {attr_id}")
            else:
                got = real_read(attr_id)
            events.append((read_stage, attr_id))
            if attr_id in grey:
                grey_after(win.rows[attr_id])
            return got

        def grey_after(row):
            """The tile greyed out once the window has set what is known of
            its value (set_state(), after this read): a stand-in of a tile
            that can't show it any more, gone with that one call."""
            def set_state(state, cause=None):
                del row.set_state
                SettingTile.set_state(row, state, cause)
                row.row.set_sensitive(False)
            row.set_state = set_state

        def notify(text, button=None, action=None):
            phase = ("checking notice" if text.startswith(
                "The driver accepted the preset writes. Checking the values.") else "notify")
            events.append((phase, text, button))
            real_notify(text, button, action)

        def status(text):
            events.append(("status", text))
            real_status(text)

        def desktop(key, title, body):
            phase = ("checking desktop" if body.startswith(
                "The driver accepted the preset writes. Checking the values.") else "desktop")
            events.append((phase, key, title, body))   # not sent

        def show_name(name, confirmed=True):
            events.append(("display", name, confirmed))
            real_show(name, confirmed)

        def finish(*args, **kwargs):
            """_finish_preset() as it is, recorded with the result it was
            given (PresetApply or None) and the Classification it told."""
            cls = real_finish(*args, **kwargs)
            events.append(("finish", args[3], cls))
            return cls

        def display_write(path, text):
            """Seen, and never written: the display file is the fake one, the
            result the one asked for (OK unless display_results says else)."""
            events.append(("display write", text))
            if path != display_path or os.path.islink(path) or (
                    os.path.realpath(path) != os.path.realpath(hid / "display")):
                raise AssertionError(f"display write elsewhere: {path}")
            return display_results.pop(0) if display_results else \
                window_module.display.OK

        def path(attr_id):
            return os.path.join(win.device_path, attr_id)

        def other(attr_id, *choices):
            return next(v for v in choices if v != win.device_values[attr_id])

        def plain_there(preset):
            """preset is a plain file in the folder of the test's presets."""
            return (os.path.isfile(preset) and not os.path.islink(preset)
                    and not os.path.islink(preset.parent)
                    and os.path.realpath(preset.parent) == presets_dir)

        def reserve(name):
            """The file for a new test preset: not there before, not taken."""
            preset = config.preset_path(name)
            if (preset in owned or os.path.lexists(preset)
                    or os.path.islink(preset.parent)
                    or os.path.realpath(preset.parent) != presets_dir
                    or not presets_dir.startswith(os.path.realpath(scratch) + os.sep)):
                raise AssertionError(f"no new test preset there: {preset}")
            owned[preset] = "reserved"
            return preset

        def may_write(preset):
            """Before a write: reserved and still not there, or made here and
            still a plain file; nothing else is written."""
            state = owned.get(preset)
            if not (state == "reserved" and not os.path.lexists(preset)
                    or state == "made" and plain_there(preset)):
                raise AssertionError(f"test preset not its own: {preset} {state}")

        def made(preset):
            """After a write: the file is there, as a plain one."""
            if not plain_there(preset):
                raise AssertionError(f"test preset not written as expected: {preset}")
            owned[preset] = "made"

        def gone(preset):
            """After a rename or delete: the file isn't there any more."""
            if os.path.lexists(preset):
                raise AssertionError(f"test preset still there: {preset}")
            owned[preset] = "gone"

        def write_own(preset, call):
            """call(), which writes preset (through the window's own code),
            checked before and after."""
            may_write(preset)
            result = call()
            made(preset)
            return result

        def new_preset(name):
            """A test preset made here before, or a reserved new one."""
            preset = config.preset_path(name)
            if owned.get(preset) == "made":
                may_write(preset)
                return preset
            return reserve(name)

        def apply(stored, name="C3 Result", **how):
            preset = new_preset(name)
            write_own(preset, lambda: config.write_preset(preset, name, stored))
            events.clear()
            win._apply_preset(preset, **how, bound=win._capture_values())
            result = complete_preset_readback()
            if result is not None:
                events.append(("verification", result))
            return preset

        def of(kind):
            return [e for e in events if e[0] == kind]

        def toast():
            told = of("notify")
            return told[-1][1:] if told else None

        def io_as_before():
            """At most one write of what is pending, then a read of each id
            written, in its order; no other read, no display written."""
            writes = of("write")
            ids = [os.path.basename(p) for p, _v in writes[0][1]] if writes else []
            return (len(writes) <= 1 and [e[1] for e in of("read")] == ids
                    and not of("display write"))

        def tray():
            return {e[0]: e[2] for e in application._tray_presets() if len(e) == 3}

        def label():
            return win.preset_label.get_label()

        def shown_text(name):
            """What the display shows for a name, as display.py tells it."""
            return window_module.display.name_text(name) \
                or window_module.display.CLEAR_TEXT

        def by_hand(attr_id, value):
            """A change by hand that waits (no live write): pending."""
            win.writable = False
            try:
                win.rows[attr_id].set(value, silent=False)
            finally:
                win.writable = True

        def unlike(attr_id, *choices):
            """A value neither shown nor known for the wheelbase: queued even
            without write access."""
            return next(v for v in choices if v != win.rows[attr_id].get()
                        and v != win.device_values.get(attr_id))

        def other_for():
            return unlike("FOR", 70, 80, 90, 110)

        def faults(f=(), u=(), o=None, g=()):
            """What the next write and reads give; f: the ids (or their
            paths) whose write the driver rejects."""
            let_go()
            failing[:] = [os.path.basename(x) for x in f]
            unread.clear()
            unread.update(u)
            otherwise.clear()
            otherwise.update(o or {})
            grey.clear()
            grey.update(g)

        report = i18n._("Report…")
        not_confirmed = ("status", "Not confirmed by the driver's readback")
        put = []
        logging.getLogger("understeer.window").addHandler(untold_handler)
        try:
            window_module.write_tuning = write
            window_module.display.write = display_write
            for name, stand_in in zip(names, (read, notify, status, desktop,
                                              show_name, finish)):
                setattr(win, name, stand_in)
                put.append(name)
            win.writable = True
            ff1, ff2, ff3 = other("FF", 41, 42), 43, 44
            sho1, sho2 = other("SHO", 40, 50), 60
            fo1, fo2 = other("FOR", 70, 80), 90

            def fresh():
                """The preset applied as asked for, as the state before."""
                faults()
                result = apply({"FF": ff1})
                check(win.preset_state == "applied", f"applied before: {win.preset_state}")
                return result

            # 1. Every setting supported and confirmed
            p = apply({"FF": ff1, "SHO": sho1})
            check(of("write") == [("write", [(path("FF"), ff1), (path("SHO"), sho1)])]
                  and io_as_before(), f"1: written once, read back: {events}")
            check(win.active_preset == p and win.preset_state == "applied"
                  and win.preset_label.get_label() == "C3 Result"
                  and tray().get("C3 Result (driver values match)") is True
                  and toast() == ("Preset “C3 Result” matches the values read from the driver.", None)
                  and not of("display"),
                  f"1: applied: {win.preset_state} {toast()} {tray()}")
            check(win.rows["FF"].baseline == ff1 and win.rows["SHO"].baseline == sho1,
                  "1: Undo goes back to the preset")

            # 2. Partly supported: applied with limits
            win.rows["SHO"].set_supported(False)
            apply({"FF": ff2, "SHO": sho2})
            check(of("write") == [("write", [(path("FF"), ff2)])] and io_as_before()
                  and win.preset_state == "limited"
                  and win.preset_label.get_label() == "C3 Result ≈"
                  and tray().get("C3 Result (driver values match with limits)") is True
                  and toast() == ("Preset “C3 Result” matches the values read from the driver, with limits. Details: "
                                  "not provided by the driver: SHO.", None)
                  and not of("display"),
                  f"2: with limits: {win.preset_state} {toast()} {tray()}")

            # 3. None supported: not applied, the preset before stays as it was.
            apply({"SHO": sho2}, name="C3 None")
            check(not of("write") and io_as_before() and win.active_preset == p
                  and win.preset_state == "limited" and not of("display")
                  and toast() == ("Preset “C3 None” not applied: the driver "
                                  "provides none of its settings here. Details: "
                                  "not provided by the driver: SHO.", None),
                  f"3: none applicable: {win.active_preset} {toast()}")
            win.rows["SHO"].set_supported(True)

            # 4. Nothing in it, 5. only entries this version can't use
            apply({}, name="C3 Empty")
            check(not of("write") and win.active_preset == p and not of("display")
                  and toast() == ("Preset “C3 Empty” not applied: it holds no "
                                  "settings.", None), f"4: empty: {toast()}")
            apply({"XYZ": 1, "FF": "x"}, name="C3 Unknown")
            check(not of("write") and win.active_preset == p
                  and toast() == ("Preset “C3 Unknown” not applied: this version "
                                  "can use none of its settings. Details: entries "
                                  "this version can't use: 2.", None),
                  f"5: not known: {toast()}")

            # 6. Valid ones and an unknown one
            apply({"FF": ff1, "XYZ": 1})
            check(of("write") == [("write", [(path("FF"), ff1)])]
                  and win.active_preset == p and win.preset_state == "limited"
                  and toast() == ("Preset “C3 Result” matches the values read from the driver, with limits. Details: "
                                  "entries this version can't use: 1.", None),
                  f"6: valid and unknown: {toast()}")

            # 7. No wheelbase: loaded, nothing written, not checked
            win.device_path = None
            try:
                apply({"FF": ff2})
            finally:
                win.device_path = device_path
            check(not of("write") and not of("read") and not of("display")
                  and win.preset_state == "offline"
                  and win.preset_label.get_label() == "C3 Result ○"
                  and tray().get("C3 Result (not written)") is False
                  and toast() == ("No wheelbase is connected, so preset “C3 Result” "
                                  "was not written.", None),
                  f"7: no wheelbase: {win.preset_state} {toast()} {tray()}")

            # 8. No write access, the values known for the
            # wheelbase match: left out, but not confirmed
            win.writable = False
            baselines = {a: win.rows[a].baseline for a in ("FF", "SHO")}
            apply({"FF": ff1, "SHO": sho1})
            check(not of("write") and not of("read") and not win.pending
                  and win.preset_state == "unconfirmed"
                  and win.preset_label.get_label() == "C3 Result ?"
                  and tray().get("C3 Result (not confirmed)") is False
                  and not_confirmed in events and not of("display")
                  and toast() == ("Preset “C3 Result” is not confirmed by the "
                                  "driver's readback. Details: taken as already "
                                  "set, not checked: FF, SHO.", None)
                  and {a: win.rows[a].baseline for a in ("FF", "SHO")} == baselines,
                  f"8: unverified: {win.preset_state} {toast()}")

            # 22. Another value: waits for Apply
            apply({"FF": ff3})
            check(not of("write") and win.pending == {"FF": ff3}
                  and win.preset_state == "pending"
                  and win.preset_label.get_label() == "C3 Result …"
                  and tray().get("C3 Result (waiting for Apply)") is False
                  and not of("display")
                  and toast() == ("Preset “C3 Result” loaded — click Apply to write "
                                  "it", None), f"22: pending: {toast()}")
            # 23. Apply writes it, as before, but confirms nothing of the preset
            events.clear()
            check(win._flush_pending() == [] and of("write") == [
                ("write", [(path("FF"), ff3)])] and io_as_before()
                and win.preset_state == "unconfirmed"
                and win.preset_label.get_label() == "C3 Result ?"
                and not of("display"), f"23: after Apply: {win.preset_state}")
            win.writable = True

            # 10. A steering angle beyond the wheelbase: shown and written cut,
            # applied with limits, not marked as changed (25.)
            sen.set_upper(900, True)
            apply({"SEN": 1080, "FF": ff1})
            check(of("write") == [("write", [(path("SEN"), 900), (path("FF"), ff1)])]
                  and io_as_before() and win.preset_state == "limited"
                  and win.active_values["SEN"] == 1080
                  and win.preset_adjusted == {"SEN": (1080, 900)}
                  and not win._unsaved_preset_changes()
                  and win.preset_label.get_label() == "C3 Result ≈"
                  and toast() == ("Preset “C3 Result” matches the values read from the driver, with limits. Details: "
                                  "adjusted to the wheelbase: SEN.", None),
                  f"10: adjusted: {win.preset_label.get_label()} {toast()}")
            win.rows["FF"].set(ff2)                     # by hand, not written
            win._update_preset_indicator()
            check(win.preset_label.get_label() == "C3 Result ≈ •",
                  f"25: a change by hand is marked: {win.preset_label.get_label()}")
            win.rows["FF"].set(ff1)
            # 27. The rebuild restores the real steering range, so the
            # old confirmation under the artificial slider limit expires.
            win.relocalize()
            sen = win.rows["SEN"]
            check(win.active_preset == p and win.preset_state == "unconfirmed"
                  and win._confirmed_here is None
                  and win.preset_label.get_label() == "C3 Result ?",
                  f"27: changed limits: {win.preset_state} {win.preset_label.get_label()}")

            # 11. One write fails: another is accepted without verification; FF
            # read back as written before (10.), shown so (c4). The one that
            # fails comes last: the batch ends there
            faults(f=[path("FF")])
            apply({"SHO": sho2, "FF": ff2})
            text = (f"Preset “C3 Result” could not be written completely. Failed: "
                    f"FF ({ff2} → {ff1})")
            check(io_as_before() and win.preset_state == "unconfirmed"
                  and win.rows["FF"].get() == ff1
                  and ("status", i18n._("Write failed: {names}").format(names="FF"))
                  in events and toast() == (with_hold(text), report)
                  and win.rows["SHO"].baseline == sho1 and not of("display"),
                  f"11: one failed: {win.preset_state} {toast()}")

            # 12. Every write fails (the first one, the rest isn't tried):
            # the preset before stays, not confirmed now
            fresh()
            faults(f=[path("FF"), path("SHO")])
            apply({"FF": ff2, "SHO": sho1}, name="C3 Fail")
            # c4: as read back, FF as fresh() wrote it, SHO as 11. did
            check(win.active_preset == p and win.preset_state == "unconfirmed"
                  and toast() == (with_hold(
                      f"Preset “C3 Fail” could not be written. Details: "
                      f"could not write: FF ({ff2} → {ff1}), SHO "
                      f"({sho1} → {sho2})."), report)
                  and win.rows["FF"].get() == ff1 and win.rows["SHO"].get() == sho2
                  and drv.values()[-1] == ("FF", str(ff2))
                  and not of("display"), f"12: failed: {toast()}")
            # 14b. Failed although read back as asked for
            fresh()
            faults(f=[path("FF")])
            apply({"FF": ff1}, name="C3 Fail")
            check(win.active_preset == p and win.preset_state == "unconfirmed"
                  and toast() == (with_hold("Preset “C3 Fail” could not be "
                                            "written. Details: could not "
                                            "write: FF."), report),
                  f"14b: failed, read back as asked for: {toast()}")

            # 13. Not read back: told, not only in a tooltip
            fresh()
            faults(u=["SHO"])
            apply({"FF": ff2, "SHO": sho2})
            check(win.preset_state == "unconfirmed" and not_confirmed in events
                  and toast() == ("Preset “C3 Result” is not confirmed by the "
                                  "driver's readback. Details: not read back: "
                                  "SHO.", None)
                  and win.rows["FF"].baseline != ff2 and not of("display"),
                  f"13: unread: {toast()}")
            # 14. Read back as another value: shown so, compared to that (c4)
            faults(o={"SHO": 70})
            apply({"FF": ff1, "SHO": sho1})
            check(win.preset_state == "unconfirmed" and not_confirmed in events
                  and toast() == (f"Preset “C3 Result” was not applied completely. "
                                  f"Details: read back otherwise: SHO ({sho1} → 70).",
                                  None)
                  and win.rows["SHO"].get() == 70
                  and win.preset_adjusted == {"SHO": (sho1, 70)},
                  f"14: mismatch: {toast()}")

            # 16. An accepted write plus a failure leaves this application
            # unconfirmed, even though its cache values can be displayed.
            fresh()
            faults(f=[path("FF")], o={"SHO": 70})
            partial = apply({"SHO": sho2, "FF": ff2}, name="C3 Partly")
            check(win.active_preset == partial and win.preset_state == "unconfirmed"
                  and toast() == (with_hold(
                      f"Preset “C3 Partly” could not be written completely. "
                      f"Failed: FF ({ff2} → {ff1}). Details: read back "
                      f"otherwise: SHO ({sho2} → 70)."), report),
                  f"16: partly, nothing confirmed: {toast()}")

            # (17./18., a failed path that is none written: gone with
            # write_tuning(), whose results name each id; Written.unmatched
            # is always empty)

            # 19. A change pending before is written with it, as before; it
            # is no setting of the preset
            fresh()
            win.writable = False
            win.rows["FOR"].set(fo1, silent=False)      # by hand: pending
            win.writable = True
            apply({"FF": ff2})
            check(of("write") == [("write", [(path("FOR"), fo1), (path("FF"), ff2)])]
                  and io_as_before() and win.preset_state == "applied"
                  and toast() == ("Preset “C3 Result” matches the values read from the driver.", None),
                  f"19: with a change pending before: {events}")
            # 20. ... whose write fails: written first, it ends the batch;
            # the preset's FF isn't tried: not confirmed, told with both
            win.writable = False
            win.rows["FOR"].set(fo2, silent=False)
            win.writable = True
            ff_there = win.device_values["FF"]
            faults(f=[path("FOR")])
            apply({"FF": ff1})
            told = toast()
            check(of("write") == [("write", [(path("FOR"), fo2), (path("FF"), ff1)])]
                  and io_as_before() and drv.values()[-1] == ("FOR", str(fo2))
                  and (dev / "FF").read_text().strip() == str(ff_there)
                  and win.preset_state == "unconfirmed"
                  and ("status", i18n._("Write failed: {names}").format(
                      names="FOR, FF")) in events
                  and told is not None and told[1] == report
                  and "FOR" in told[0] and "FF" in told[0]
                  and "applied" not in told[0]
                  and win.rows["FOR"].get() == fo1,
                  f"20: other change failed first: {win.preset_state} {told}")
            # (21., an empty preset with a batch that can't be told apart:
            # gone with write_tuning(), see 17.)

            # 32. The same words from the tray and for a game
            fresh()
            faults(u=["FF"])
            win._in_background = True
            try:
                text = ("Preset “C3 Result” is not confirmed by the driver's "
                        "readback. Details: not read back: FF.")
                apply({"FF": ff2})
                check(of("desktop") == [("desktop", "tray-preset", "Understeer", text)]
                      and toast() == (text, None), f"32: tray: {events}")
                apply({"FF": ff1}, game="C3 Game")
                check(of("desktop") == [("desktop", "game-preset", "C3 Game started",
                                         text)]
                      and toast() == ("C3 Game started: " + text, None),
                      f"32: game: {events}")
                # 32b. A value write that failed from write() on: the desktop
                # tells it with what became of the preset, and that value
                # writes are blocked (V-2), last; the window as before (V-1)
                base = ("Preset “C3 Fail” could not be written. Details: "
                        "could not write: FF.")
                ways = (({}, "tray-preset", "Understeer", ""),
                        (dict(game="C3 Game"), "game-preset",
                         "C3 Game started", "C3 Game started: "))
                for how, kind, title, lead in ways:
                    fresh()
                    faults(f=[path("FF")])
                    mark = drv.mark()
                    apply({"FF": ff1}, name="C3 Fail", **how)
                    check(drv.writes[mark:] == [(dev.name, "FF", str(ff1))]
                          and of("desktop") == [("desktop", kind, title,
                                                 base + " " + V2_DESKTOP_NOTE)]
                          and toast() == (with_hold(lead + base), report),
                          f"32b: failed from write() on, {kind}: {events}")
                # 32c. ... one that failed before write() (the open fails):
                # no V-2 and no V-1, nothing written for it, and no lock: the
                # next write goes (nothing lifted a lock before it)
                for how, kind, title, lead in ways:
                    fresh()
                    faults()
                    mark = drv.mark()
                    opened = len(drv.open_failed)
                    drv.fail_open["FF"] = errno.EACCES
                    try:
                        apply({"FF": ff1}, name="C3 Fail", **how)
                    finally:
                        drv.fail_open.clear()
                    check(drv.writes[mark:] == [] and drv.open_failed[opened:] == ["FF"]
                          and of("desktop") == [("desktop", kind, title, base)]
                          and toast() == (lead + base, report),
                          f"32c: failed before write(), {kind}: {events}")
                    apply({"FF": ff2}, name="C3 Fail", **how)
                    check(drv.writes[mark:] == [(dev.name, "FF", str(ff2))]
                          and len(of("desktop")) == 1
                          and V2_DESKTOP_NOTE not in of("desktop")[0][3]
                          and V1_HOLD_NOTE not in toast()[0],
                          f"32c: the next write goes, {kind}: {events}")
                # 32d. A batch of two: SHO written (write() called), FF fails
                # before write(): the one attempted doesn't make a hold of it
                fresh()
                faults()
                mark = drv.mark()
                opened = len(drv.open_failed)
                drv.fail_open["FF"] = errno.EACCES
                try:
                    apply({"SHO": sho2, "FF": ff2}, name="C3 Fail")
                finally:
                    drv.fail_open.clear()
                check(drv.writes[mark:] == [(dev.name, "SHO", str(sho2))]
                      and drv.open_failed[opened:] == ["FF"]
                      and len(of("desktop")) == 1
                      and V2_DESKTOP_NOTE not in of("desktop")[0][3]
                      and toast() is not None and V1_HOLD_NOTE not in toast()[0],
                      f"32d: SHO attempted, FF before write(): no hold told: {events}")
            finally:
                win._in_background = kept["background"]
            faults()
            # --- R4: an empty preset brings changes by hand to be written
            # (as before); what that does to the preset active before, A
            empty = "Preset “C3 Empty” not applied: it holds no settings."
            # R4-1. A setting not of A, written and read back
            fresh()
            by_hand("FOR", other_for())
            apply({}, name="C3 Empty")
            check(len(of("write")) == 1 and io_as_before() and win.active_preset == p
                  and win.preset_state == "applied" and label() == "C3 Result"
                  and tray().get("C3 Result (driver values match)") is True and toast() == (empty, None)
                  and win.rows["FF"].baseline == ff1,
                  f"R4-1: other setting written: {win.preset_state} {toast()}")
            # R4-2. ... whose write fails: told, A stays applied (c4: with
            # the value read back, the one there before, shown so)
            fresh()
            fo_hand, fo_there = other_for(), win.device_values["FOR"]
            by_hand("FOR", fo_hand)
            faults(f=[path("FOR")])
            apply({}, name="C3 Empty")
            check(win.preset_state == "applied" and tray().get("C3 Result (driver values match)") is True
                  and ("status", i18n._("Write failed: {names}").format(names="FOR"))
                  in events and toast() == (with_hold(
                      empty + f" Details: other changes could not be written: "
                      f"FOR ({fo_hand} → {fo_there})."), report)
                  and win.rows["FOR"].get() == fo_there,
                  f"R4-2: other setting failed: {win.preset_state} {toast()}")
            # R4-3. A setting of A changed by hand invalidates the slot proof.
            fresh()
            by_hand("FF", ff2)
            apply({}, name="C3 Empty")
            check(win.preset_state == "unconfirmed" and label() == "C3 Result ? •"
                  and tray().get("C3 Result (not confirmed)") is False and toast() == (empty, None),
                  f"R4-3: change of A by hand: {label()} {toast()}")
            # R4-4. ... and back to the value of A
            by_hand("FF", ff1)
            apply({}, name="C3 Empty")
            check(win.preset_state == "unconfirmed" and label() == "C3 Result ?",
                  f"R4-4: back to the value of A: {label()}")
            # R4-5. A setting of A whose write fails: A not confirmed now; FF
            # read back as A has it, shown so (c4): no "•" any more
            fresh()
            by_hand("FF", ff2)
            faults(f=[path("FF")])
            apply({}, name="C3 Empty")
            check(win.active_preset == p and win.preset_state == "unconfirmed"
                  and label() == "C3 Result ?" and win.rows["FF"].get() == ff1
                  and tray().get("C3 Result (not confirmed)") is False
                  and toast() == (with_hold(
                      empty + f" Details: other changes could not be "
                      f"written: FF ({ff2} → {ff1})."), report),
                  f"R4-5: write of A failed: {label()} {toast()}")
            # R4-6./7. A setting of A not read back (shown as written), or
            # read back otherwise (shown so, c4): unlike A either way, "•"
            for fault, case, named, now in (
                    (dict(u=["FF"]), "R4-6", "FF", ff2),
                    (dict(o={"FF": 70}), "R4-7", f"FF ({ff2} → 70)", 70)):
                fresh()
                by_hand("FF", ff2)
                faults(**fault)
                apply({}, name="C3 Empty")
                check(win.preset_state == "unconfirmed" and not_confirmed in events
                      and toast() == (empty + f" Details: other changes not "
                                      f"confirmed: {named}.", None)
                      and win.rows["FF"].get() == now and label() == "C3 Result ? •"
                      and win.status_label.get_label() == not_confirmed[1],
                      f"{case}: written, not as written: {toast()} {label()}")
            # (R4-8, a batch that can't be told apart: gone, see 17.)
            # (R4-9, the preset with another change failing: 20. above)

            # --- R7: a preset waiting for Apply, discarded, doesn't wait
            # again for changes made later by hand
            fresh()
            win.writable = False
            apply({"FF": ff2})
            check(win.preset_state == "pending" and label() == "C3 Result …",
                  f"R7: waits: {label()}")
            win._undo_all()         # Discard (Undo puts the tiles back, as before)
            check(win.preset_state == "unconfirmed",
                  f"R7: discarded: {win.preset_state} {win.pending}")
            win.rows["SHO"].set(unlike("SHO", 70, 80, 90), silent=False)   # by hand
            check(win.pending and win.preset_state == "unconfirmed"
                  and label().startswith("C3 Result ?")
                  and tray().get("C3 Result (not confirmed)") is False,
                  f"R7: not waiting again: {label()} {win.pending}")
            win._cancel_pending()
            win.writable = True

            # --- R7a: the last pending value taken back by hand (through the
            # tile and _queue(), as the user does): nothing waits any more,
            # and a later change by hand doesn't make the preset wait again
            fresh()                     # FF as the preset has it, known so
            win.writable = False
            try:
                apply({"FF": ff2})
                check(win.pending == {"FF": ff2} and win.preset_state == "pending"
                      and not of("write") and not of("read"),
                      f"R7a: one value waits: {win.pending} {win.preset_state}")
                events.clear()
                win.rows["FF"].set(win.device_values["FF"], silent=False)
                check(not win.pending and win.preset_state == "unconfirmed"
                      and not of("write") and not of("read"),
                      f"R7a: taken back: {win.pending} {win.preset_state} {events}")
                win.rows["SHO"].set(unlike("SHO", 70, 80, 90), silent=False)
                check(win.pending and win.preset_state == "unconfirmed"
                      and label().startswith("C3 Result ?")
                      and tray().get("C3 Result (not confirmed)") is False
                      and not of("write") and not of("read"),
                      f"R7a: not waiting again: {label()} {win.pending} {events}")
            finally:
                win._cancel_pending()
                win.writable = True

            # --- c4: the tiles of what was written show what was read back,
            # silently, where they can show it as it is; that confirms
            # nothing: classify(), the state, Undo and the messages tell
            # what they told, the messages with the values
            from understeer.apply_result import (APPLIED, CONFIRMED, EMPTY,
                                                 MISMATCH, NOT_KNOWN, PARTLY,
                                                 UNCONFIRMED, UNREAD,
                                                 WRITE_FAILED)
            tile_set = type(win.rows["SHO"]).set
            partly = "Preset “C3 Result” was not applied completely. Details: "
            unsure = ("Preset “C3 Result” is not confirmed by the driver's "
                      "readback. Details: ")
            cut = "Preset “C3 Result” could not be written completely. Failed: "
            not_shown = "read back as a value that can't be shown here: "

            def last():
                """(PresetApply, Classification) of the one preset applied
                since events were cleared, (None, None) unless just one."""
                found = of("finish")
                verified = of("verification")
                if len(found) == len(verified) == 1:
                    result = verified[0][1]
                    return result, presets_module.classify(result)
                return found[0][1:] if len(found) == 1 else (None, None)

            def quiet():
                """io_as_before(), the preset applied once, nothing pending
                and no live write waiting after it."""
                return (io_as_before() and len(of("finish")) == 1
                        and not win.pending and not win._live_timer)

            def written_ids():
                writes = of("write")
                return sorted(os.path.basename(p) for p, _v in writes[0][1]) \
                    if writes else []

            def undo_to():
                return {a: r.baseline for a, r in win.rows.items()}

            def tiles(*attr_ids):
                return [win.rows[a].get() for a in attr_ids]

            def known(*attr_ids):
                return [win.device_values.get(a) for a in attr_ids]

            # C4-0. What the messages say about a preset not confirmed: the
            # driver's readback is the source, not the wheelbase. A text of
            # every outcome, made from facts alone: nothing is written or
            # read; the expected words are written out here, not taken from
            # the code under test
            from understeer.apply_result import PresetApply
            fact = {"FF": 40}
            both = {"FF": 40, "SHO": 50}
            cname = "C3 Result"
            unread_ff = PresetApply(requested=fact, queued=fact,
                                    written=("FF",))
            sure = PresetApply(requested=fact, queued=fact, written=("FF",),
                               readback={"FF": 40})
            # (case, facts, exact text in a window, exact text for the
            # desktop, or a start of it where the rest is of no concern)
            matrix = [
                ("empty", PresetApply(),
                 "Preset “C3 Result” not applied: it holds no settings.",
                 "Preset “C3 Result” not applied: it holds no settings."),
                ("not known", PresetApply(ignored=("XYZ",)),
                 "Preset “C3 Result” not applied: this version can use none "
                 "of its settings. Details: entries this version can't use: "
                 "1.",
                 "Preset “C3 Result” not applied: this version can use none "
                 "of its settings. Details: entries this version can't use: "
                 "1."),
                ("no wheelbase", PresetApply(requested=fact, device=False),
                 "No wheelbase is connected, so preset “C3 Result” was not "
                 "written.",
                 "No wheelbase is connected, so preset “C3 Result” was not "
                 "written."),
                ("none applicable",
                 PresetApply(requested=fact, skipped=("FF",)),
                 "Preset “C3 Result” not applied: the driver provides none "
                 "of its settings here. Details: not provided by the driver: "
                 "FF.",
                 "Preset “C3 Result” not applied: the driver provides none "
                 "of its settings here. Details: not provided by the driver: "
                 "FF."),
                ("none read (E1)",
                 PresetApply(requested=fact, skipped=("FF",), unobserved=("FF",)),
                 "Preset “C3 Result” not applied: some of its settings could "
                 "not be read from the driver. Details: not read from the "
                 "driver, not written: FF.",
                 "Preset “C3 Result” not applied: some of its settings could "
                 "not be read from the driver. Details: not read from the "
                 "driver, not written: FF."),
                ("some not provided, some not read (E1)",
                 PresetApply(requested=both, skipped=("FF", "SHO"),
                             unobserved=("SHO",)),
                 "Preset “C3 Result” not applied: some of its settings could "
                 "not be read from the driver. Details: not provided by the "
                 "driver: FF; not read from the driver, not written: SHO.",
                 "Preset “C3 Result” not applied: some of its settings could "
                 "not be read from the driver. Details: not provided by the "
                 "driver: FF; not read from the driver, not written: SHO."),
                ("not confirmed: not read, the rest confirmed (E1)",
                 PresetApply(requested=both, skipped=("SHO",), unobserved=("SHO",),
                             queued=fact, written=("FF",), readback={"FF": 40}),
                 "Preset “C3 Result” is not confirmed by the driver's "
                 "readback. Details: not read from the driver, not written: "
                 "SHO.",
                 "Preset “C3 Result” is not confirmed by the driver's "
                 "readback. Details: not read from the driver, not written: "
                 "SHO."),
                ("pending",
                 PresetApply(requested=fact, queued=fact, deferred=True),
                 "Preset “C3 Result” loaded — click Apply to write it",
                 "Preset “C3 Result” loaded, but not written: open "
                 "Understeer and click Apply."),
                ("failed",
                 PresetApply(requested=fact, queued=fact, failed=("FF",)),
                 "Preset “C3 Result” could not be written.",
                 "Preset “C3 Result” could not be written."),
                ("partly",
                 PresetApply(requested=both, queued=both, written=("SHO",),
                             failed=("FF",), readback={"SHO": 50}),
                 "Preset “C3 Result” could not be written completely.",
                 "Preset “C3 Result” could not be written completely."),
                ("not confirmed: not read back", unread_ff,
                 "Preset “C3 Result” is not confirmed by the driver's "
                 "readback. Details: not read back: FF.",
                 "Preset “C3 Result” is not confirmed by the driver's "
                 "readback. Details: not read back: FF."),
                ("not confirmed: taken as set",
                 PresetApply(requested=fact, assumed=("FF",)),
                 "Preset “C3 Result” is not confirmed by the driver's "
                 "readback. Details: taken as already set, not checked: FF.",
                 "Preset “C3 Result” is not confirmed by the driver's "
                 "readback. Details: taken as already set, not checked: FF."),
                ("not confirmed: batch not matched",
                 PresetApply(requested=fact, queued=fact, written=("FF",),
                             readback={"FF": 40}, batch_reliable=False),
                 "Preset “C3 Result” is not confirmed by the driver's "
                 "readback.",
                 "Preset “C3 Result” is not confirmed by the driver's "
                 "readback."),
                ("applied", sure,
                 "Preset “C3 Result” matches the values read from the driver.",
                 "Preset “C3 Result” matches the values read from the driver."),
                ("applied with limits",
                 PresetApply(requested=both, skipped=("SHO",), queued=fact,
                             written=("FF",), readback={"FF": 40}),
                 "Preset “C3 Result” matches the values read from the driver, with limits. Details: not "
                 "provided by the driver: SHO.",
                 "Preset “C3 Result” matches the values read from the driver, with limits. Details: not "
                 "provided by the driver: SHO."),
            ]
            said = []
            for case, facts, _w, _d in matrix:
                said.append((case, presets_module._preset_text(cname, facts),
                             presets_module._preset_text(cname, facts,
                                                         desktop=True)))
            check(all(w.startswith(ew) and d.startswith(ed)
                      for (_c, w, d), (_k, _f, ew, ed) in zip(said, matrix)),
                  f"C4-0a: the words of every outcome: {said}")
            check(all(w == ew and d == ed
                      for (c, w, d), (_k, _f, ew, ed) in zip(said, matrix)
                      if c not in ("failed", "partly")),
                  f"C4-0b: exact words: {said}")
            check(not [t for _c, w, d in said for t in (w, d)
                       if "by the wheelbase" in t.lower()],
                  f"C4-0c: nothing is told to be confirmed by the "
                  f"wheelbase: {said}")
            game_said = [
                presets_module._preset_text(cname, unread_ff, game="BeamNG"),
                presets_module._preset_text(cname, unread_ff, game="BeamNG",
                                            desktop=True)]
            check(game_said == [
                "BeamNG started: Preset “C3 Result” is not confirmed by the "
                "driver's readback. Details: not read back: FF.",
                "Preset “C3 Result” is not confirmed by the driver's "
                "readback. Details: not read back: FF."],
                f"C4-0d: not confirmed, for a game: {game_said}")

            class _Marked(presets_module.PresetsMixin):
                active_preset = "p"
                preset_state = "unconfirmed"
                pending = {}

            check(_Marked()._preset_mark() == (
                "?", "Preset “{name}” is not confirmed by the driver's "
                "readback."), f"C4-0e: tooltip: {_Marked()._preset_mark()}")

            # C4-1. Read back as written: as before, shown as it was
            fresh()
            base = undo_to()
            apply({"FF": ff2, "SHO": sho1})
            result, cls = last()
            check(quiet() and written_ids() == ["FF", "SHO"] and cls == (APPLIED, False)
                  and [result.status(a) for a in ("FF", "SHO")] == [CONFIRMED] * 2
                  and tiles("FF", "SHO") == known("FF", "SHO") == [ff2, sho1]
                  and win.preset_state == "applied" and label() == "C3 Result"
                  and win.preset_adjusted == {} and tray().get("C3 Result (driver values match)") is True
                  and undo_to() == dict(base, FF=ff2, SHO=sho1)
                  and toast() == ("Preset “C3 Result” matches the values read from the driver.", None),
                  f"C4-1: confirmed: {cls} {toast()} {tiles('FF', 'SHO')}")

            # C4-2., 11., 13. and choices: read back as another value the tile
            # shows as it is: shown so, compared to that (no "•"), not
            # confirmed, no Undo to it; C4-30. a change by hand is marked
            for case, attr, asked, back, upper in (
                    ("C4-2", "SHO", 40, 30, None),
                    ("C4-11 Auto", "SEN", 720, 0, (900, True)),
                    ("C4-13 negative", "DRI", -1, -3, None),
                    ("C4-2 toggle", "FFS", 0, 1, None),
                    ("C4-2 list", "ACP", 2, 3, None)):
                fresh()
                if upper:
                    win.rows["SEN"].set_upper(*upper)
                base = undo_to()
                faults(o={attr: back})
                apply({"FF": ff2, attr: asked})
                faults()
                result, cls = last()
                check(quiet() and written_ids() == sorted(["FF", attr])
                      and cls == (PARTLY, False) and result.status(attr) == MISMATCH
                      and result.confirmed == ("FF",)
                      and tiles(attr) == known(attr) == [back]
                      and win.active_values == {"FF": ff2, attr: asked}
                      and win.preset_adjusted == {attr: (asked, back)}
                      and win.preset_state == "unconfirmed" and label() == "C3 Result ?"
                      and tray().get("C3 Result (not confirmed)") is False
                      and undo_to() == base and not_confirmed in events
                      and toast() == (partly + f"read back otherwise: {attr} "
                                      f"({asked} → {back}).", None),
                      f"{case}: shown as read back: {cls} {toast()} {tiles(attr)} "
                      f"{win.preset_adjusted}")
                if attr == "SHO":
                    win.rows["SHO"].set(asked)          # by hand, not written
                    win._update_preset_indicator()
                    check(label() == "C3 Result ? •" and not win.pending,
                          f"C4-30: a change by hand is marked: {label()}")
                    win.rows["SHO"].set(back)
                    win._update_preset_indicator()
                if upper:
                    win.rows["SEN"].set_upper(*kept["upper"])

            # C4-7.-10., 12., 14. read back as a value the tile can't show as
            # it is: it keeps what was written, and the message tells so
            for case, attr, asked, back, upper in (
                    ("C4-7 toggle", "FFS", 0, 7, None),
                    ("C4-7 list", "ACP", 2, 9, None),
                    ("C4-8 between steps", "SHO", 40, 35, None),
                    ("C4-9 beyond the range", "SHO", 40, 110, None),
                    ("C4-10 beyond the angle", "SEN", 720, 1080, (900, True)),
                    ("C4-12 no Auto", "SEN", 720, 0, (900, False)),
                    ("C4-14 negative", "DRI", -1, -7, None)):
                fresh()
                if upper:
                    win.rows["SEN"].set_upper(*upper)
                base = undo_to()
                faults(o={attr: back})
                apply({"FF": ff2, attr: asked})
                faults()
                result, cls = last()
                check(quiet() and written_ids() == sorted(["FF", attr])
                      and cls == (PARTLY, False) and result.status(attr) == MISMATCH
                      and tiles(attr) == [asked] and known(attr) == [back]
                      and win.active_values == {"FF": ff2, attr: asked}
                      and win.preset_adjusted == {}
                      and win.preset_state == "unconfirmed" and label() == "C3 Result ?"
                      and undo_to() == base
                      and toast() == (partly + not_shown + f"{attr} ({asked} → "
                                      f"{back}).", None),
                      f"{case}: not shown: {cls} {toast()} {tiles(attr)}")
                if upper:
                    win.rows["SEN"].set_upper(*kept["upper"])

            # C4-3. A write that failed, read back as asked for: still failed,
            # no Undo to it (the tile showed that value already)
            fresh()
            base = undo_to()
            faults(f=[path("FF")], o={"FF": ff2})
            apply({"SHO": sho1, "FF": ff2})     # the failing one last
            result, cls = last()
            check(quiet() and of("write") == [("write", [(path("SHO"), sho1), (path("FF"), ff2)])]
                  and result.status("FF") == WRITE_FAILED
                  and cls == (PARTLY, False) and result.written == ("SHO",) and not result.confirmed
                  and tiles("FF") == known("FF") == [ff2]
                  and undo_to() == base and base["FF"] == ff1
                  and win.preset_state == "unconfirmed" and win.preset_adjusted == {}
                  and toast() == (with_hold(cut + "FF"), report),
                  f"C4-3: failed, read back as asked for: {cls} {toast()}")
            # C4-4. ... read back as it was before: shown so, compared to that
            fresh()
            base = undo_to()
            faults(f=[path("FF")])
            apply({"SHO": sho1, "FF": ff2})
            result, cls = last()
            check(quiet() and of("write") == [("write", [(path("SHO"), sho1), (path("FF"), ff2)])]
                  and result.status("FF") == WRITE_FAILED
                  and tiles("FF") == known("FF") == [ff1]
                  and win.preset_adjusted == {"FF": (ff2, ff1)}
                  and label() == "C3 Result ?" and undo_to() == base
                  and ("status", i18n._("Write failed: {names}").format(names="FF"))
                  in events and toast() == (with_hold(cut + f"FF ({ff2} → {ff1})"),
                                            report),
                  f"C4-4: failed, as before: {toast()} {tiles('FF')}")
            # C4-5. ... read back as yet another value: shown so, still failed
            fresh()
            base = undo_to()
            faults(f=[path("FF")], o={"FF": 60})
            apply({"SHO": sho1, "FF": ff2})
            result, cls = last()
            check(quiet() and of("write") == [("write", [(path("SHO"), sho1), (path("FF"), ff2)])]
                  and result.status("FF") == WRITE_FAILED
                  and cls == (PARTLY, False)
                  and tiles("FF") == known("FF") == [60]
                  and win.preset_adjusted == {"FF": (ff2, 60)}
                  and undo_to() == base
                  and toast() == (with_hold(cut + f"FF ({ff2} → 60)"), report),
                  f"C4-5: failed, read back otherwise: {toast()} {tiles('FF')}")
            # C4-6. Not read back: no value made up, the tile as written
            fresh()
            base = undo_to()
            faults(u=["SHO"])
            apply({"FF": ff2, "SHO": sho1})
            faults()
            result, cls = last()
            check(quiet() and of("write") == [("write", [(path("FF"), ff2), (path("SHO"), sho1)])]
                  and result.status("SHO") == UNREAD
                  and cls == (UNCONFIRMED, False)
                  and tiles("SHO") == [sho1] and known("SHO") == [None]
                  and win.preset_adjusted == {} and undo_to() == base
                  and toast() == (unsure + "not read back: SHO.", None),
                  f"C4-6: not read back: {toast()} {tiles('SHO')}")

            # C4-15.-17. An angle cut to the wheelbase (and a change by hand)
            win.rows["SEN"].set_upper(900, True)
            fresh()
            base = undo_to()
            apply({"SEN": 1080, "FF": ff2})
            result, cls = last()
            check(quiet() and of("write") == [("write", [(path("SEN"), 900), (path("FF"), ff2)])]
                  and cls == (APPLIED, True) and result.status("SEN") == CONFIRMED
                  and tiles("SEN") == known("SEN") == [900]
                  and win.active_values == {"SEN": 1080, "FF": ff2}
                  and win.preset_adjusted == {"SEN": (1080, 900)}
                  and undo_to() == dict(base, SEN=900, FF=ff2)
                  and label() == "C3 Result ≈"
                  and toast() == ("Preset “C3 Result” matches the values read from the driver, with limits. Details: "
                                  "adjusted to the wheelbase: SEN.", None),
                  f"C4-15: cut, confirmed: {cls} {toast()}")
            base = undo_to()
            faults(o={"SEN": 540})
            apply({"SEN": 1080, "FF": ff2})
            faults()
            result, cls = last()
            check(quiet() and of("write") == [("write", [(path("SEN"), 900), (path("FF"), ff2)])]
                  and cls == (PARTLY, True) and result.status("SEN") == MISMATCH
                  and dict(result.adjusted) == {"SEN": 900}
                  and tiles("SEN") == known("SEN") == [540]
                  and win.active_values == {"SEN": 1080, "FF": ff2}
                  and win.preset_adjusted == {"SEN": (1080, 540)}
                  and not win._unsaved_preset_changes() and label() == "C3 Result ?"
                  and undo_to() == base
                  and toast() == (partly + "adjusted to the wheelbase: SEN; read back "
                                  "otherwise: SEN (900 → 540).", None),
                  f"C4-16: cut, read back otherwise: {cls} {toast()} "
                  f"{win.preset_adjusted}")
            win.rows["SEN"].set(720)                    # by hand, not written
            win._update_preset_indicator()
            check(label() == "C3 Result ? •" and not win.pending,
                  f"C4-30: a change by hand is marked: {label()}")
            win.rows["SEN"].set(540)
            win._update_preset_indicator()
            # C4-17. Read back as stored in the preset, more than the tile
            # shows: it keeps the angle cut, as written, and so does the
            # reference; nothing of it counts as adjusted back
            faults(o={"SEN": 1080})
            apply({"SEN": 1080, "FF": ff2})
            faults()
            result, cls = last()
            check(quiet() and of("write") == [("write", [(path("SEN"), 900), (path("FF"), ff2)])]
                  and cls == (PARTLY, True) and result.status("SEN") == MISMATCH
                  and tiles("SEN") == [900] and known("SEN") == [1080]
                  and win.preset_adjusted == {"SEN": (1080, 900)}
                  and label() == "C3 Result ?" and undo_to() == base
                  and toast() == (partly + "adjusted to the wheelbase: SEN; "
                                  + not_shown + "SEN (900 → 1080).", None),
                  f"C4-17: read back as stored: {toast()} {win.preset_adjusted}")
            win.rows["SEN"].set_upper(*kept["upper"])

            # (C4-18./19., a batch that can't be told apart: gone with
            # write_tuning(), see 17.)

            # C4-21./22. Another change written with it, not of A, read back
            # otherwise: shown so where the tile can, told apart from the
            # preset; A stays applied, its Undo as it was
            for case, back, named in (
                    ("C4-21", 60, "other changes read back otherwise: "),
                    ("C4-22", 65, "other changes " + not_shown)):
                fresh()
                fo_hand = other_for()
                by_hand("FOR", fo_hand)
                base = undo_to()
                faults(o={"FOR": back})
                apply({}, name="C3 Empty")
                faults()
                result, cls = last()
                check(quiet() and written_ids() == ["FOR"] and not result.queued
                      and tiles("FOR") == [back if back == 60 else fo_hand]
                      and known("FOR") == [back]
                      and win.active_preset == p and win.preset_state == "applied"
                      and label() == "C3 Result" and tray().get("C3 Result (driver values match)") is True
                      and undo_to() == base and not of("display")
                      and win.status_label.get_label() == not_confirmed[1]
                      and toast() == (empty + f" Details: {named}FOR ({fo_hand} → "
                                      f"{back}).", None),
                      f"{case}: other change: {toast()} {tiles('FOR')}")
            # C4-21b. ... with a preset applied as confirmed: still applied
            fresh()
            fo_hand = other_for()
            by_hand("FOR", fo_hand)
            base = undo_to()
            faults(o={"FOR": 60})
            apply({"FF": ff2})
            faults()
            result, cls = last()
            check(quiet() and cls == (APPLIED, False) and result.confirmed == ("FF",)
                  and tiles("FOR") == known("FOR") == [60]
                  and win.preset_state == "applied" and win.preset_adjusted == {}
                  and tray().get("C3 Result (driver values match)") is True
                  and undo_to() == dict(base, FF=ff2)
                  and not of("display")
                  and win.status_label.get_label() == not_confirmed[1]
                  and toast() == (f"Preset “C3 Result” matches the values read from the driver. Details: other changes "
                                  f"read back otherwise: FOR ({fo_hand} → 60).", None),
                  f"C4-21b: other change, preset confirmed: {toast()}")

            # C4-24. One batch of everything: failed, confirmed, read back
            # otherwise (shown, not shown), not read back
            fresh()
            base = undo_to()
            fo_set, ffs = other_for(), other("FFS", 0, 1)
            faults(f=[path("FF")], u=["DRI"], o={"SHO": 30, "FFS": 7})
            apply({"FOR": fo_set, "FFS": ffs, "SHO": sho1, "DRI": -2, "FF": ff2})
            result, cls = last()
            check(quiet() and written_ids() == ["DRI", "FF", "FFS", "FOR", "SHO"]
                  and cls == (PARTLY, False) and not result.confirmed
                  and result.failed == ("FF",) and result.written == ("FOR", "FFS", "SHO", "DRI")
                  and dict(result.cache_readback) == {
                      "FF": ff1, "FOR": fo_set, "FFS": 7, "SHO": 30, "DRI": None}
                  and tiles("FF", "FOR", "FFS", "SHO", "DRI")
                  == [ff1, fo_set, ffs, 30, -2]
                  and known("FF", "FOR", "FFS", "SHO", "DRI")
                  == [ff1, fo_set, 7, 30, None]
                  and win.preset_adjusted == {"FF": (ff2, ff1), "SHO": (sho1, 30)}
                  and win.preset_state == "unconfirmed" and label() == "C3 Result ?"
                  and undo_to() == base
                  and win.status_label.get_label()
                  == i18n._("Write failed: {names}").format(names="FF")
                  and toast() == (with_hold(
                      cut + f"FF ({ff2} → {ff1}). Details: read back "
                      f"otherwise: SHO ({sho1} → 30); not read back: DRI; "
                      + not_shown + f"FFS ({ffs} → 7)."), report),
                  f"C4-24: everything at once: {toast()} {win.preset_adjusted}")

            # C4-25. No tile, or a greyed out one: not shown, none set, also
            # where it shows that value (R1b: looked at before the value);
            # a tile shown that shows it already: shown
            events.clear()
            sho_before, for_before = win.rows["SHO"].get(), win.rows["FOR"].get()
            win.rows["SHO"].set_supported(False)
            try:
                parts = win._show_read_back(
                    {"XYZ": 5, "SHO": sho_before, "FF": None, "FOR": for_before},
                    ("XYZ", "SHO", "FF", "FOR"))
            finally:
                win.rows["SHO"].set_supported(True)
            check(parts == ({"FOR": for_before}, {"XYZ": 5, "SHO": sho_before})
                  and win.rows["SHO"].get() == sho_before and not events
                  and not win.pending and not win._live_timer,
                  f"C4-25: no tile, greyed out: {parts}")

            # C4-27. A tile that takes another value than looked up (a stand-in
            # of the tile, not GTK): put back to what it showed, not shown
            # as read back, logged; nothing written by that
            sho_row = win.rows["SHO"]
            for case, put_back in (("C4-27", True), ("C4-27b", False)):
                fresh()
                base = undo_to()
                calls = []

                def odd_set(value, silent=True):
                    """Shows 20 for 30 (and, unless put_back, for everything
                    after the preset's own value)."""
                    calls.append(value)
                    tile_set(sho_row, 20 if value == 30 or (
                        not put_back and len(calls) > 1) else value, silent)
                sho_row.set = odd_set
                logged = len(tile_logged)
                try:
                    faults(o={"SHO": 30})
                    apply({"FF": ff2, "SHO": sho1})
                    faults()
                finally:
                    del sho_row.set
                result, cls = last()
                check(quiet() and calls == [sho1, 30, sho1]
                      and cls == (PARTLY, False) and result.status("SHO") == MISMATCH
                      and tiles("SHO") == [sho1 if put_back else 20]
                      and known("SHO") == [30] and win.preset_adjusted == {}
                      and undo_to() == base
                      and label() == ("C3 Result ?" if put_back else "C3 Result ? •")
                      and tile_logged[logged:] == [
                          (tile_messages[0], ("SHO", 20, 30, sho1)) if put_back
                          else (tile_messages[1], ("SHO", 20, 30, sho1))]
                      and toast() == (partly + not_shown + f"SHO ({sho1} → 30).", None),
                      f"{case}: another value taken: {calls} {tiles('SHO')} "
                      f"{tile_logged[logged:]} {toast()}")
                if not put_back:
                    sho_row.set(sho1)               # the tile only, nothing written
                    win._update_preset_indicator()
            check("set" not in vars(sho_row) and not win.pending,
                  "C4-27: the tile's stand-in taken away")

            # --- c4b-R2: the last status line, values not shown (R1a), tiles
            # that show the value read back already (R1b)
            in_sync = i18n._("In sync with the driver")
            # Release the previous failure's lock and obtain a fresh D1 case
            # with no intervening slot change to invalidate its context.
            faults()
            win._load_from_device()
            faults(u=["DRI"])
            win._apply_values({"DRI": -2})
            faults()
            check(win.value_states["DRI"] == ("unobserved", "not read back")
                  and win.rows["DRI"].row.get_sensitive(), "D1 is still usable")
            # The global status keeps showing the missing reading until a
            # regular observation of DRI succeeds.
            unreliable = i18n._("Some tuning values or the slot could not be "
                                "read reliably")
            unshowable = i18n._("Some values of the wheelbase can't be shown here")

            def status_line():
                return win.status_label.get_label()

            # R1b-1. A tile that shows the value read back already: shown,
            # not set again (only the preset's own value is set, once)
            fresh()
            ff_row, calls = win.rows["FF"], []

            def counted(value, silent=True):
                calls.append(value)
                tile_set(ff_row, value, silent)
            ff_row.set = counted
            try:
                apply({"FF": ff2, "SHO": sho1})
            finally:
                del ff_row.set
            result, cls = last()
            check(quiet() and of("write") == [
                ("write", [(path("FF"), ff2), (path("SHO"), sho1)])]
                  and calls == [ff2] and cls == (APPLIED, False)
                  and tiles("FF") == [ff2] and win.rows["FF"].baseline == ff2
                  and known("DRI") == [None]
                  and status_line() == unreliable and "set" not in vars(ff_row),
                  f"R1b-1: shown already, not set: {calls} {status_line()!r}")
            # R1b-2. An angle at a largest value off the steps (1075): shown
            # as read back, though not in the steps the look-up wants
            win.rows["SEN"].set_upper(1075, True)
            try:
                fresh()
                base = undo_to()
                apply({"SEN": 1080, "FF": ff2})
                result, cls = last()
                check(quiet() and of("write") == [
                    ("write", [(path("SEN"), 1075), (path("FF"), ff2)])]
                      and not presets_module._shows_exactly(win.rows["SEN"], 1075)
                      and cls == (APPLIED, True) and result.status("SEN") == CONFIRMED
                      and tiles("SEN") == known("SEN") == [1075]
                      and win.preset_adjusted == {"SEN": (1080, 1075)}
                      and undo_to() == dict(base, SEN=1075, FF=ff2)
                      and label() == "C3 Result ≈" and status_line() == unreliable
                      and toast() == ("Preset “C3 Result” matches the values read from the driver, with limits. "
                                      "Details: adjusted to the wheelbase: SEN.", None),
                      f"R1b-2: off the steps: {cls} {toast()} {status_line()!r}")
            finally:
                win.rows["SEN"].set_upper(*kept["upper"])

            # R2-A. Applied, another change written with it as it was asked
            fresh()
            fo_hand = other_for()
            by_hand("FOR", fo_hand)
            base = undo_to()
            apply({"FF": ff2})
            result, cls = last()
            check(quiet() and written_ids() == ["FF", "FOR"] and cls == (APPLIED, False)
                  and win.preset_state == "applied" and tray().get("C3 Result (driver values match)") is True
                  and not of("display")
                  and undo_to() == dict(base, FF=ff2) and win.preset_adjusted == {}
                  and status_line() == unreliable
                  and toast() == ("Preset “C3 Result” matches the values read from the driver.", None),
                  f"R2-A: other change confirmed: {toast()} {status_line()!r}")
            # D1: DRI observed again by a regular write read back (the fake
            # wheelbase gives it now): the global status is lifted, the
            # preset's own result is told as before, exactly one write
            check(known("DRI") == [None] and status_line() == unreliable,
                  f"D1: DRI still unknown before: {known('DRI')} {status_line()!r}")
            faults()
            apply({"DRI": -1})
            result, cls = last()
            check(quiet() and of("write") == [("write", [(path("DRI"), -1)])]
                  and cls == (APPLIED, False) and result.confirmed == ("DRI",)
                  and tiles("DRI") == known("DRI") == [-1]
                  and win.preset_state == "applied" and status_line() == in_sync
                  and toast() == ("Preset “C3 Result” matches the values read from the driver.", None),
                  f"D1: DRI observed again lifts the warning: {toast()} "
                  f"{status_line()!r} {of('write')}")
            # The additional value was accepted, but only the preset's
            # own value was read back. Tell both results in both channels.
            fresh()
            fo_hand = other_for()
            by_hand("FOR", fo_hand)
            base = undo_to()
            mark = drv.mark()
            faults(u=["FOR"])
            win._in_background = True
            try:
                apply({"FF": ff2})
            finally:
                faults()
                win._in_background = kept["background"]
            result, cls = last()
            text = "Preset “C3 Result” matches the values read from the driver. Details: other changes not read back: FOR."
            check(quiet() and of("write") == [
                ("write", [(path("FOR"), fo_hand), (path("FF"), ff2)])]
                  and since(mark) == [(dev.name, "FOR", str(fo_hand)),
                                      (dev.name, "FF", str(ff2))]
                  and cls == (APPLIED, False) and result.confirmed == ("FF",)
                  and win.preset_state == "applied" and tray().get("C3 Result (driver values match)") is True
                  and undo_to() == dict(base, FF=ff2) and known("FOR") == [None]
                  and not of("display")
                  and status_line() == "Written, not read back: FOR"
                  and toast() == (text, None)
                  and of("desktop") == [("desktop", "tray-preset", "Understeer", text)],
                  f"R2-A: other change unread: {toast()} {status_line()!r} {events}")
            # R2-C. ... read back as a value its tile can't show, and not as
            # written: not confirmed, but the preset stays applied
            fresh()
            fo_hand = other_for()
            by_hand("FOR", fo_hand)
            base = undo_to()
            faults(o={"FOR": 65})
            apply({"FF": ff2})
            faults()
            result, cls = last()
            check(quiet() and cls == (APPLIED, False) and result.confirmed == ("FF",)
                  and win.preset_state == "applied" and tray().get("C3 Result (driver values match)") is True
                  and not of("display")
                  and tiles("FOR") == [fo_hand] and known("FOR") == [65]
                  and undo_to() == dict(base, FF=ff2)
                  and status_line() == not_confirmed[1]
                  and toast() == (f"Preset “C3 Result” matches the values read from the driver. Details: other changes "
                                  f"read back as a value that can't be shown here: "
                                  f"FOR ({fo_hand} → 65).", None),
                  f"R2-C: other change not shown: {toast()} {status_line()!r}")
            # R2-F. A preset this version can use none of, with another change
            # read back as a value its tile can't show: A stays applied
            fresh()
            fo_hand = other_for()
            by_hand("FOR", fo_hand)
            base = undo_to()
            faults(o={"FOR": 65})
            apply({"XYZ": 1}, name="C3 Unknown")
            faults()
            result, cls = last()
            check(quiet() and written_ids() == ["FOR"] and cls == (NOT_KNOWN, True)
                  and win.active_preset == p and win.preset_state == "applied"
                  and tray().get("C3 Result (driver values match)") is True and not of("display")
                  and undo_to() == base and status_line() == not_confirmed[1]
                  and toast() == (f"Preset “C3 Unknown” not applied: this version can "
                                  f"use none of its settings. Details: entries this "
                                  f"version can't use: 1; other changes read back as a "
                                  f"value that can't be shown here: FOR ({fo_hand} → "
                                  f"65).", None),
                  f"R2-F: not known, other change not shown: {toast()}")
            # R2-G. Not confirmed itself, another change read back otherwise
            fresh()
            fo_hand = other_for()
            by_hand("FOR", fo_hand)
            base = undo_to()
            faults(u=["SHO"], o={"FOR": 60})
            apply({"FF": ff2, "SHO": sho1})
            faults()
            result, cls = last()
            check(quiet() and cls == (UNCONFIRMED, False)
                  and win.preset_state == "unconfirmed"
                  and tray().get("C3 Result (not confirmed)") is False
                  and not of("display") and tiles("FOR") == [60]
                  and undo_to() == base
                  and status_line() == not_confirmed[1]
                  and toast() == (unsure + f"not read back: SHO; other changes read "
                                  f"back otherwise: FOR ({fo_hand} → 60).", None),
                  f"R2-G: unconfirmed and other change: {toast()}")
            # R2-P. Confirmed, but the tile can't show it any more (R1a: with
            # both values, the same): the display problem alone is told; no
            # Undo to it; from the tray, the same words
            fresh()
            base = undo_to()
            faults(g=["SHO"])
            win._in_background = True
            try:
                apply({"FF": ff2, "SHO": sho1})
            finally:
                faults()
                win._in_background = kept["background"]
                win.rows["SHO"].set_supported(True)
            result, cls = last()
            text = "Preset “C3 Result” is not confirmed by the driver's readback."
            check(quiet() and of("write") == [
                ("write", [(path("FF"), ff2), (path("SHO"), sho1)])]
                  and cls == (APPLIED, False) and result.confirmed == ("FF", "SHO")
                  and win.preset_state == "unconfirmed" and tray().get("C3 Result (not confirmed)") is False
                  and not of("display")
                  and tiles("SHO") == known("SHO") == [sho1]
                  and undo_to() == base and win.preset_adjusted == {}
                  and status_line() == not_confirmed[1] and toast() == (text, None)
                  and of("desktop") == [("desktop", "tray-preset", "Understeer", text)],
                  f"R2-P: only not shown: {toast()} {status_line()!r} {events}")
            # R2-P2. ... another change the same way (R1a), the preset A stays
            fresh()
            fo_hand = other_for()
            by_hand("FOR", fo_hand)
            base = undo_to()
            faults(g=["FOR"])
            try:
                apply({}, name="C3 Empty")
            finally:
                faults()
                win.rows["FOR"].set_supported(True)
            result, cls = last()
            check(quiet() and written_ids() == ["FOR"] and cls == (EMPTY, False)
                  and win.active_preset == p and win.preset_state == "applied"
                  and tray().get("C3 Result (driver values match)") is True and undo_to() == base
                  and tiles("FOR") == known("FOR") == [fo_hand]
                  and status_line() == unshowable
                  and toast() == (empty + f" Details: other changes read back as a "
                                  f"value that can't be shown here: FOR ({fo_hand} → "
                                  f"{fo_hand}).", None),
                  f"R2-P2: other change only not shown: {toast()} {status_line()!r}")
            check(all(r.row.get_sensitive() for r in win.rows.values())
                  and not grey and "set" not in vars(win.rows["FF"]),
                  "c4b-R2: tiles supported again, stand-ins taken away")

            # --- R5: saving and the other ways a preset changes
            fresh()
            saved = reserve("C3 Saved")
            check(write_own(saved, lambda: save_into(win, saved, "C3 Saved"))
                  and win.active_preset == saved and win.preset_state == "saved"
                  and win.preset_adjusted == {} and label() == "C3 Saved"
                  and tray().get("C3 Saved") is False,
                  f"R5-1: saved new: {win.preset_state} {tray()}")
            by_hand("FOR", other_for())             # pending, of no preset
            two = reserve("C3 Saved Two")
            check(write_own(two, lambda: save_into(win, two, "C3 Saved Two"))
                  and win.preset_state == "saved",
                  f"R5-2: saved new, something pending: {win.preset_state}")
            win._cancel_pending()
            everything = win._collect_values()
            apply(everything, name="C3 Saved")
            check(win.preset_state == "applied", f"R5-3: applied: {win.preset_state}")
            check(write_own(saved, lambda: save_into(win, saved, "C3 Saved"))
                  and win.preset_state == "applied"
                  and tray().get("C3 Saved (driver values match)") is True,
                  f"R5-3: saved again as it was: {win.preset_state}")
            win.rows["FF"].set(other("FF", 41, 42))     # changed, not written
            check(write_own(saved, lambda: save_into(win, saved, "C3 Saved"))
                  and win.preset_state == "saved" and win.preset_adjusted == {},
                  f"R5-4: saved with other values: {win.preset_state}")
            everything = win._collect_values()
            apply(dict(everything, XYZ=1), name="C3 Saved")
            check(win.preset_state == "limited"
                  and write_own(saved, lambda: save_into(win, saved, "C3 Saved"))
                  and win.preset_state == "limited",
                  f"R5-5: with limits, saved as it was: {win.preset_state}")
            stored = json.loads(saved.read_text(encoding="utf-8"))["values"]
            check(stored.get("XYZ") == 1 and "XYZ" not in win.active_values
                  and win.active_values == win._applicable(stored),
                  f"R5-5: unknown setting kept in the file, no value: {stored}")
            # R5-5b: a setting not provided here (SHO) stays in the file and
            # among the values of the preset (E1, E6-B). Saved as applied, the
            # preset stays what it is known to be (E6-B1): nothing confirmed,
            # read, written or shown for it. Saved with a change: not. That
            # confirmations of it for its slot stay, or don't, is checked
            # where they are made for certain (E9b-9b); here only that
            # saving changes none of them.
            win.rows["SHO"].set_supported(False)
            try:
                apply(everything, name="C3 Saved")
                limited = (win.preset_state, dict(win.preset_adjusted),
                           win._confirmed_here, dict(win._slot_confirmed))
                events.clear()
                ok = write_own(saved, lambda: save_into(win, saved, "C3 Saved"))
                stored = json.loads(saved.read_text(encoding="utf-8"))["values"]
                check(ok and limited[0] == "limited"
                      and (win.preset_state, win.preset_adjusted,
                           win._confirmed_here, win._slot_confirmed) == limited
                      and tray().get("C3 Saved (driver values match with limits)") is True
                      and stored.get("SHO") == everything["SHO"]
                      and win.active_values.get("SHO") == everything["SHO"]
                      and win.active_values == win._applicable(stored)
                      and not of("write") and not of("read")
                      and not of("display") and not of("display write"),
                      f"R5-5b: not supported, saved as applied: {win.preset_state} "
                      f"{stored} {events}")
                win.rows["FF"].set(other("FF", 41, 42))     # changed, not written
                events.clear()
                ok = write_own(saved, lambda: save_into(win, saved, "C3 Saved"))
                stored = json.loads(saved.read_text(encoding="utf-8"))["values"]
                check(ok and win.preset_state == "saved" and win.preset_adjusted == {}
                      and win._confirmed_here is None
                      and tray().get("C3 Saved") is False
                      and stored.get("SHO") == everything["SHO"]
                      and win.active_values == win._applicable(stored)
                      and not of("write") and not of("read")
                      and not of("display") and not of("display write"),
                      f"R5-5b: not supported, saved changed: {win.preset_state} {stored}")
            finally:
                win.rows["SHO"].set_supported(True)
            win.rows["SEN"].set_upper(900, True)
            apply(dict(everything, SEN=1080), name="C3 Saved")
            check(win.preset_state == "limited"
                  and win.preset_adjusted == {"SEN": (1080, 900)},
                  f"R5-6: adjusted: {win.preset_adjusted}")
            check(write_own(saved, lambda: win._write_imported(
                saved, "C3 Saved", dict(win.active_values)))
                  and win.preset_state == "limited"
                  and win.preset_adjusted == {"SEN": (1080, 900)},
                  f"R5-6: imported the same: {win.preset_state} {win.preset_adjusted}")
            check(write_own(saved, lambda: win._write_imported(
                saved, "C3 Saved", dict(win.active_values, FF=other("FF", 41, 42))))
                  and win.preset_state == "saved" and win.preset_adjusted == {},
                  f"R5-7: imported other values: {win.preset_state}")
            apply(dict(everything, SEN=1080), name="C3 Saved")
            check(write_own(saved, lambda: save_into(win, saved, "C3 Saved"))
                  and win.preset_state == "saved" and win.preset_adjusted == {}
                  and win.active_values["SEN"] == 900,
                  f"R5-7: saved as cut: not what was applied: {win.preset_state}")
            win.rows["SEN"].set_upper(*kept["upper"])
            everything = win._collect_values()
            faults(u=["FF"])
            apply(everything, name="C3 Saved")
            faults()
            check(win.preset_state == "unconfirmed"
                  and write_own(saved, lambda: save_into(win, saved, "C3 Saved"))
                  and win.preset_state == "unconfirmed",
                  f"R5-8: not confirmed, saved: {win.preset_state}")
            win.device_path = None
            try:
                apply(everything, name="C3 Saved")
                check(win.preset_state == "offline"
                      and write_own(saved, lambda: save_into(win, saved, "C3 Saved"))
                      and win.preset_state == "offline"
                      and write_own(three := reserve("C3 Saved Three"),
                                    lambda: save_into(win, three, "C3 Saved Three"))
                      and win.preset_state == "offline",
                      f"R5-9: offline, saved: {win.preset_state}")
            finally:
                win.device_path = device_path
            win.writable = False
            try:
                apply(dict(everything, FF=other("FF", 41, 42)), name="C3 Saved")
                check(win.preset_state == "pending"
                      and write_own(saved, lambda: save_into(win, saved, "C3 Saved"))
                      and win.preset_state == "pending",
                      f"R5-10: waiting, saved: {win.preset_state}")
            finally:
                win._cancel_pending()
                win.writable = True
            # R5-10b: waiting for Apply, a setting of it not provided here
            # (SHO). Saved as placed: SHO stays in the file and among its
            # values (E6-B); it still waits, as placed then (E6-B1), with
            # the same pending values; nothing confirmed, read, written,
            # applied or shown for it.
            win.writable = False
            win.rows["SHO"].set_supported(False)
            try:
                waits = dict(everything, FF=other("FF", 41, 42))
                apply(waits, name="C3 Saved")
                ctx, queued = win._pending_preset, dict(win.pending)
                ok = (win.preset_state == "pending" and ctx is not None
                      and win._pending_preset_valid(ctx) and ctx.path == saved
                      and "SHO" in ctx.values and "SHO" not in ctx.placed.queued
                      and win.active_values == waits and queued)
                events.clear()
                saved_ok = write_own(saved, lambda: save_into(win, saved, "C3 Saved"))
                stored = json.loads(saved.read_text(encoding="utf-8"))["values"]
                check(ok and saved_ok and win.preset_state == "pending"
                      and win._pending_preset is ctx and win._pending_preset_valid(ctx)
                      and win.pending == queued and win._confirmed_here is None
                      and stored.get("SHO") == waits["SHO"]
                      and win.active_values == win._applicable(stored) == waits
                      and tray().get("C3 Saved (waiting for Apply)") is False
                      and not of("write") and not of("read") and not of("finish")
                      and not of("display") and not of("display write"),
                      f"R5-10b: waiting, not supported, saved as placed: {ok} "
                      f"{win.preset_state} {stored} {events}")
            finally:
                win.rows["SHO"].set_supported(True)
                win._cancel_pending()
                win.writable = True
            state_before = (win.preset_state, dict(win.preset_adjusted))
            renamed = reserve("C3 Renamed")
            may_write(saved)
            write_own(renamed, lambda: win._rename_preset(saved, "C3 Saved",
                                                          "C3 Renamed"))
            gone(saved)
            check(win.active_preset == renamed and not os.path.lexists(saved)
                  and (win.preset_state, win.preset_adjusted) == state_before,
                  f"R5-11: renamed: {win.active_preset} {win.preset_state}")
            apply(everything, name="C3 Renamed")
            win.rows["FF"].set(other("FF", 41, 42))
            before = renamed.read_bytes()       # as the question showed it
            snapshot = win._save_snapshot()     # as the question took it
            write_own(renamed, lambda: win._overwrite_preset(
                renamed, "C3 Renamed", snapshot[0], before, token=snapshot[1]))
            check(win.preset_state == "saved" and callable(win._toast_action),
                  f"R5-12: overwritten: {win.preset_state}")
            write_own(renamed, win._toast_action)       # Undo: the file back
            check(win.preset_state == "saved"
                  and win.active_values == config.read_preset(renamed)[1]
                  and renamed.read_bytes() == before,
                  f"R5-12: undone, not applied by that: {win.preset_state}")

            # R5-12b: saving stops with nothing written, nothing of the
            # preset changed and no toast when what was asked for isn't so
            # any more: the settings or the file changed while asking, or
            # the file can't be read; asked before something else, that
            # isn't done then. Only other entries or fields of the file
            # changed meanwhile: saved, and they stay.
            def as_known():
                return (win.active_preset, dict(win.active_values), win.preset_state,
                        dict(win.preset_adjusted), win._confirmed_here,
                        dict(win._slot_confirmed), win._pending_preset)

            def heading():
                d = win.get_visible_dialog()
                return d.get_heading() if isinstance(d, Adw.AlertDialog) else None

            def answer_with(response, meanwhile):
                """Answer the question shown with response, after meanwhile()."""
                d = win.get_visible_dialog()
                if not isinstance(d, Adw.AlertDialog):
                    return False
                meanwhile()
                d.emit("response", response)
                d.force_close()
                return True

            def put_bytes(content):
                write_own(renamed, lambda: renamed.write_bytes(content))

            data = json.loads(before)
            data["values"]["FF"] = 50 if data["values"]["FF"] != 50 else 51
            other_ff = json.dumps(data, indent=2).encode()
            data = json.loads(before)
            data["note"] = "a field of another version"
            data["values"]["XYZ"] = 7
            more = json.dumps(data, indent=2).encode()
            not_saved = i18n._("Could not save preset")
            ff_else = next(v for v in (43, 44, 45) if v not in (
                win.rows["FF"].get(), win.active_values.get("FF")))
            done = []
            events.clear()
            known_before = as_known()
            win._confirm_overwrite(renamed)
            check(answer_with("overwrite", lambda: win.rows["FF"].set(ff_else))
                  and heading() == not_saved and renamed.read_bytes() == before
                  and as_known() == known_before and not of("notify"),
                  f"R5-12b-1: settings changed while asking: {heading()!r}")
            close_dialogs(win)
            win._confirm_overwrite(renamed)
            check(answer_with("overwrite", lambda: put_bytes(other_ff))
                  and heading() == not_saved and renamed.read_bytes() == other_ff
                  and as_known() == known_before and not of("notify"),
                  f"R5-12b-2: file changed while asking: {heading()!r}")
            close_dialogs(win)
            put_bytes(before)
            win._ask_save_changes(lambda: done.append(True), "R5-12b", "")
            check(answer_with("save", lambda: put_bytes(other_ff))
                  and not done and heading() == not_saved
                  and renamed.read_bytes() == other_ff and as_known() == known_before
                  and not of("notify"),
                  f"R5-12b-3: file changed before saving changes: {done} {heading()!r}")
            close_dialogs(win)
            put_bytes(before)
            win._ask_save_changes(lambda: done.append(True), "R5-12b", "")
            ok = write_own(renamed, lambda: answer_with("save", lambda: put_bytes(more)))
            data = json.loads(renamed.read_text(encoding="utf-8"))
            check(ok and done == [True] and win.get_visible_dialog() is None
                  and data.get("note") == "a field of another version"
                  and data["values"].get("XYZ") == 7
                  and data["values"]["FF"] == win.rows["FF"].get() == ff_else
                  and win.active_values == win._applicable(data["values"])
                  and win.preset_state == "saved",
                  f"R5-12b-4: other fields changed only: saved {done} {data}")
            known_saved = as_known()            # as saved in 4.
            put_bytes(b"[1, 2]")                      # JSON, but no preset
            win._confirm_overwrite(renamed)
            check(heading() == i18n._("Could not load preset")
                  and renamed.read_bytes() == b"[1, 2]"
                  and as_known() == known_saved and not of("notify"),
                  f"R5-12b-5: unreadable, no question: {heading()!r}")
            close_dialogs(win)
            put_bytes(before)
            # Saving reads the settings of the wheelbase to bind what it saves
            # to the state it is in (RT.6b.1); it reads nothing else, and
            # writes and shows nothing
            check(not of("write") and not of("display") and not of("display write")
                  and all(e[1] in win.rows for e in of("read")),
                  f"R5-12b: only settings read, nothing written or shown: {events}")
            may_write(renamed)
            win._delete_presets([renamed])              # into the test's bin
            gone(renamed)
            check(win.active_preset is None and win.preset_state is None
                  and win.preset_adjusted == {} and tray().get("C3 Renamed") is None,
                  f"R5-13: deleted: {win.preset_state}")

            # R5-14 (U-001): renamed, what is known of the preset goes with
            # it as far as its file still holds what it was known for: the
            # same values and entries left out, all stays (also fields of
            # other versions changed); other values, saved as it is now;
            # other entries left out, not applied or waiting any more.
            # Stopped part way: told as checked, the old path kept unless
            # the new file took its place; never told as renamed. A toast
            # shown before goes with its Undo. Nothing read, written or
            # shown on the wheelbase for any of it.
            def u1_rename(src, old_name, new_name):
                dst = reserve(new_name)
                may_write(src)
                write_own(dst, lambda: win._rename_preset(src, old_name, new_name))
                gone(src)
                return dst

            def u1_edit(preset, change):
                """The file of preset changed by another program."""
                data = json.loads(preset.read_text(encoding="utf-8"))
                change(data)
                write_own(preset, lambda: preset.write_text(
                    json.dumps(data, indent=2), encoding="utf-8"))

            def u1_snapshot():
                return (win.preset_state, dict(win.preset_adjusted),
                        win._confirmed_here, dict(win._slot_confirmed))

            def u1_moved(info, old, new):
                """info (_SlotConfirmed or None) as a dict, as it is to be
                once old is renamed to new: the same but for its path."""
                if info is None:
                    return None
                return dict(vars(info), path=new if info.path == old else info.path)

            def u1_kept(before, old, new):
                """All known of the preset as before, under new."""
                return ((win.preset_state, win.preset_adjusted) == before[:2]
                        and u1_moved(win._confirmed_here, None, None)
                        == u1_moved(before[2], old, new)
                        and {k: u1_moved(i, None, None)
                             for k, i in win._slot_confirmed.items()}
                        == {k: u1_moved(i, old, new) for k, i in before[3].items()})

            def u1_quiet():
                return (not of("write") and not of("read") and not of("display")
                        and not of("display write"))

            def u1_renamed_told():
                return any(e[1].startswith("Preset renamed to") for e in of("notify"))

            def u1_body():
                d = win.get_visible_dialog()
                return ((d.get_heading(), d.get_body())
                        if isinstance(d, Adw.AlertDialog) else None)

            faults()
            u1a = apply({"FF": ff1, "SHO": sho1}, name="C3 U1 A")
            u1_known = u1_snapshot()
            events.clear()
            u1a2 = u1_rename(u1a, "C3 U1 A", "C3 U1 A2")
            check(u1_known[0] == "applied" and win.active_preset == u1a2
                  and u1_kept(u1_known, u1a, u1a2)
                  and tray().get("C3 U1 A2 (driver values match)") is True
                  and toast() == ("Preset renamed to “C3 U1 A2”", None) and u1_quiet(),
                  f"R5-14a: applied, renamed: still applied {win.preset_state} {events}")
            u1_edit(u1a2, lambda d: d.update(note="a field of another version"))
            u1_known = u1_snapshot()
            events.clear()
            u1a3 = u1_rename(u1a2, "C3 U1 A2", "C3 U1 A3")
            check(win.active_preset == u1a3 and u1_kept(u1_known, u1a2, u1a3)
                  and win.preset_state == "applied" and tray().get("C3 U1 A3 (driver values match)") is True
                  and u1_quiet(),
                  f"R5-14b: only another field changed: still applied "
                  f"{win.preset_state} {events}")
            win.rows["SHO"].set_supported(False)
            try:
                u1b = apply({"FF": ff2, "SHO": sho2}, name="C3 U1 B")
                u1_known = u1_snapshot()
                events.clear()
                u1b2 = u1_rename(u1b, "C3 U1 B", "C3 U1 B2")
                check(u1_known[0] == "limited" and win.active_preset == u1b2
                      and u1_kept(u1_known, u1b, u1b2)
                      and win.preset_label.get_label() == "C3 U1 B2 ≈"
                      and tray().get("C3 U1 B2 (driver values match with limits)") is True and u1_quiet(),
                      f"R5-14c: with limits, renamed: still so {win.preset_state} "
                      f"{tray()}")
            finally:
                win.rows["SHO"].set_supported(True)
            u1d = apply({"FF": ff1}, name="C3 U1 D")
            u1_applied_before = win.preset_state
            u1_edit(u1d, lambda d: d["values"].update(FF=ff3))
            events.clear()
            u1d2 = u1_rename(u1d, "C3 U1 D", "C3 U1 D2")
            u1_stored = json.loads(u1d2.read_text(encoding="utf-8"))["values"]
            check(u1_applied_before == "applied"
                  and win.active_preset == u1d2 and win.preset_state == "saved"
                  and win.preset_adjusted == {} and win._confirmed_here is None
                  and all(i.path != u1d2 for i in win._slot_confirmed.values())
                  and win.active_values == win._applicable(u1_stored)
                  and u1_stored["FF"] == ff3 and tray().get("C3 U1 D2") is False
                  and u1_quiet(),
                  f"R5-14d: its values changed by another program, renamed: saved "
                  f"as it is now {win.preset_state} {win.active_values} {tray()}")
            win.writable = False
            u1_undone = []
            u1_real_rename = config.rename_preset
            u1_games_before = win.games_page.games
            try:
                u1_waits = {"FF": unlike("FF", 41, 42, 43, 44, 45)}
                u1e = apply(u1_waits, name="C3 U1 E")
                u1_ctx = win._pending_preset
                events.clear()
                u1e2 = u1_rename(u1e, "C3 U1 E", "C3 U1 E2")
                u1_moved_ctx = win._pending_preset
                check(u1_ctx is not None and win.preset_state == "pending"
                      and u1_moved_ctx is not None and u1_moved_ctx.path == u1e2
                      and u1_moved_ctx.name == "C3 U1 E2"
                      and u1_moved_ctx.placed is u1_ctx.placed
                      and win._pending_preset_valid(u1_moved_ctx)
                      and tray().get("C3 U1 E2 (waiting for Apply)") is False
                      and u1_quiet(),
                      f"R5-14e: waiting, renamed: still waiting, under its name "
                      f"{u1_moved_ctx} {win.preset_state}")
                u1_edit(u1e2, lambda d: d["values"].update(XYZ=7))
                events.clear()
                u1e3 = u1_rename(u1e2, "C3 U1 E2", "C3 U1 E3")
                check(win.active_preset == u1e3 and win._pending_preset is None
                      and win.preset_state == "saved" and win.preset_adjusted == {}
                      and tray().get("C3 U1 E3") is False and u1_quiet(),
                      f"R5-14f: an entry left out of it added, renamed: not waiting "
                      f"any more {win.preset_state} {tray()}")
                events.clear()
                u1e4 = u1_rename(u1e3, "C3 U1 E3", "C3 U1 E4")
                check(win.active_preset == u1e4 and win._pending_preset is None
                      and win.preset_state == "saved"
                      and tray().get("C3 U1 E4") is False and u1_quiet(),
                      f"R5-14g: renamed again: not waiting again {win.preset_state}")

                # Stopped part way (config.rename_preset() as it may end)
                u1g = apply(dict(u1_waits, FF=unlike("FF", 41, 42, 43, 44, 45)),
                            name="C3 U1 G")
                u1_ctx = win._pending_preset
                u1_known = u1_snapshot()
                u1g2 = reserve("C3 U1 G2")

                def u1_partial(new_file, games, old_file, seen, u1_content=None):
                    def rename_preset(path, new_name):
                        if u1_content is not None:
                            write_own(u1g2, lambda: u1g2.write_bytes(u1_content))
                        raise config.PresetRenameIncomplete(
                            "test: stopped", u1g2, new_file, games, old_file,
                            games_seen=seen)
                    return rename_preset

                u1_loads, u1_saves = [], []

                def u1_try(stand_in):
                    """Renamed, ending as stand_in does, a save's Undo shown
                    before: the dialog then, events cleared before; games.json
                    read (read_games(), also through load_games()) or saved
                    meanwhile in u1_loads and u1_saves (never written here)."""
                    u1_loads.clear()
                    u1_saves.clear()
                    real_load, real_save = config.read_games, config.save_games
                    config.rename_preset = stand_in
                    config.read_games = lambda: u1_loads.append(True) or real_load()
                    config.save_games = lambda games, loaded=None, automatic=False: \
                        u1_saves.append(games)
                    try:
                        win._notify("Saved", "Undo", lambda: u1_undone.append(True))
                        events.clear()
                        win._rename_preset(u1g, "C3 U1 G", "C3 U1 G2")
                    finally:
                        config.rename_preset = u1_real_rename
                        config.read_games, config.save_games = real_load, real_save
                    u1_told = u1_body()
                    close_dialogs(win)
                    return u1_told

                def u1_games_kept():
                    """The games known here before, all as they were: not read
                    again from games.json, nor saved."""
                    return (win.games_page.games is u1_marker
                            and u1_marker == u1_marker_as_was
                            and not u1_loads and not u1_saves)

                u1_heading = i18n._("Could not rename preset")
                u1_look = i18n._("Please review your presets and game "
                                 "assignments before trying again.")
                # A list of games known here, as the games page had it: not
                # to be lost to a games.json that can't be read (C4-3)
                u1_marker = [{"game": "u1:test", "name": "U1 Test",
                              "preset": u1g.name, "auto": True},
                             {"game": "u1:other", "name": "U1 Other",
                              "preset": None, "auto": False}]
                u1_marker_as_was = json.loads(json.dumps(u1_marker))
                win.games_page.games = u1_marker
                u1_told = u1_try(u1_partial("other", "unchanged", "kept", "as_read",
                                            b'{"name": "theirs", "values": {}}'))
                check(u1_told == (u1_heading, "The preset could not be renamed "
                                  "completely: test: stopped\n\nThe preset file of "
                                  "“C3 U1 G” is kept unchanged.\n\nNo game "
                                  "assignments were changed by this operation.\n\n"
                                  + u1_look)
                      and win.active_preset == u1g and win._pending_preset is u1_ctx
                      and u1_ctx.name == "C3 U1 G" and win.preset_state == "pending"
                      and u1_kept(u1_known, u1g, u1g) and win._toast_action is None
                      and u1_games_kept()
                      and not u1_renamed_told() and not u1_undone and u1_quiet(),
                      f"R5-14h: another file made under the new name: the old "
                      f"one stays as it was {u1_told} {win._pending_preset}")
                u1_told = u1_try(u1_partial("removed", "unchanged", "kept", "as_read"))
                check(u1_told == (u1_heading, "The preset could not be renamed: "
                                  "test: stopped\n\nWhat was changed for it was "
                                  "undone.")
                      and win.active_preset == u1g and win._pending_preset is u1_ctx
                      and win._toast_action is None and not u1_renamed_told()
                      and u1_games_kept() and not u1_undone and u1_quiet(),
                      f"R5-14i: undone: {u1_told}")
                # Updated, but games.json can't be read now: not told as
                # updated, nor read again
                u1_told = u1_try(u1_partial("unknown", "updated", "kept", "unreadable"))
                check(u1_told == (u1_heading, i18n._(
                    "The preset could not be renamed completely. Some files or game "
                    "assignments may have changed. Please review your presets and "
                    "game assignments before trying again.")
                    + "\n\nThe preset file of “C3 U1 G” is kept unchanged.")
                      and win.active_preset == u1g and win._pending_preset is u1_ctx
                      and win._toast_action is None and not u1_renamed_told()
                      and u1_games_kept() and not u1_undone and u1_quiet(),
                      f"R5-14j: not known: {u1_told}")
                # Taken back, but games.json seen otherwise (not written
                # here): not told as undone; no game assignment changed here
                u1_told = u1_try(u1_partial("removed", "unchanged", "kept", "other"))
                check(u1_told == (u1_heading, i18n._(
                    "The preset could not be renamed completely. Some files or game "
                    "assignments may have changed. Please review your presets and "
                    "game assignments before trying again.")
                    + "\n\nThe preset file of “C3 U1 G” is kept unchanged.\n\nNo "
                    "game assignments were changed by this operation.")
                      and win.active_preset == u1g and win._pending_preset is u1_ctx
                      and win._toast_action is None and not u1_renamed_told()
                      and u1_games_kept() and not u1_undone and u1_quiet(),
                      f"R5-14l: games.json changed meanwhile: {u1_told}")

                def u1_games_error(path, new_name):
                    raise config.GamesFileError("test: unreadable")
                u1_told = u1_try(u1_games_error)
                check(u1_told == (u1_heading, i18n._(
                    "The list of games can't be read, so the games that use this "
                    "preset can't be updated. Nothing was renamed.\n\n{error}").format(
                        error="test: unreadable"))
                      and win.active_preset == u1g and win._pending_preset is u1_ctx
                      and win.preset_state == "pending" and u1_kept(u1_known, u1g, u1g)
                      and win._toast_action is None and not u1_renamed_told()
                      and u1_games_kept() and not u1_undone and u1_quiet(),
                      f"R5-14m: games.json can't be read: the games known here "
                      f"stay {u1_told} {u1_loads} {u1_saves}")
            finally:
                config.rename_preset = u1_real_rename
                win.games_page.games = u1_games_before
                win.games_page.refresh()
                win._cancel_pending()
                win.writable = True
            # Stopped part way once the new file took the old one's place
            # (games use it): it goes on as the new one, still applied
            u1h = apply({"FF": ff1}, name="C3 U1 H")
            u1_known = u1_snapshot()
            u1h2 = reserve("C3 U1 H2")
            u1_content = json.dumps(dict(json.loads(u1h.read_text(encoding="utf-8")),
                                         name="C3 U1 H2"), indent=2).encode()

            def u1_took_place(path, new_name):
                write_own(u1h2, lambda: u1h2.write_bytes(u1_content))
                raise config.PresetRenameIncomplete("test: stopped", u1h2, "ours",
                                                    "updated", "kept",
                                                    games_seen="as_written")
            config.rename_preset = u1_took_place
            u1_marker = []
            win.games_page.games = u1_marker
            try:
                win._notify("Saved", "Undo", lambda: u1_undone.append(True))
                events.clear()
                win._rename_preset(u1h, "C3 U1 H", "C3 U1 H2")
            finally:
                config.rename_preset = u1_real_rename
            u1_told = u1_body()
            close_dialogs(win)
            check(u1_told == (u1_heading, "The preset could not be renamed "
                              "completely: test: stopped\n\nA preset file for "
                              "“C3 U1 H2” was made and is kept.\n\nThe preset file "
                              "of “C3 U1 H” is kept unchanged.\n\nGames that used "
                              "“C3 U1 H” now use “C3 U1 H2”.\n\n" + u1_look)
                  and u1_known[0] == "applied" and win.active_preset == u1h2
                  and u1_kept(u1_known, u1h, u1h2) and tray().get("C3 U1 H2 (driver values match)") is True
                  and tray().get("C3 U1 H") is False and win._toast_action is None
                  and win.games_page.games is not u1_marker     # seen as written
                  and not u1_renamed_told() and not u1_undone and u1_quiet(),
                  f"R5-14k: took the old one's place: goes on as it {u1_told} "
                  f"{win.active_preset} {win.preset_state}")
            win.games_page.games = u1_games_before
            win.games_page.refresh()

            # --- P1: what the display is asked to show, written for real
            # only by the stand-in's result; the window's own decision runs
            win.preset_display_row.set_active(True)
            try:
                # G. A write that fails: nothing is known shown, so the
                # next one writes again
                display_results[:] = [window_module.display.DENIED]
                fresh()
                check(of("display write") == [("display write", shown_text("C3 Result"))]
                      and win._display_shown is None,
                      f"G: failed write: {events} {win._display_shown!r}")
                fresh()
                check(of("display write") == [("display write", shown_text("C3 Result"))]
                      and win._display_shown == shown_text("C3 Result"),
                      f"G: written next time: {events}")
                # The same preset applied again: shown already
                fresh()
                check(not of("display write"), f"again: nothing written: {events}")
                # Not confirmed: nothing; E. then confirmed: shown
                faults(u=["FF"])
                apply({"FF": ff2}, name="Rally C3")
                faults()
                check(not of("display write")
                      and win._display_shown == shown_text("C3 Result"),
                      f"E: not confirmed: nothing written: {events}")
                apply({"FF": ff1}, name="Rally C3")
                check(of("display write") == [("display write", shown_text("Rally C3"))],
                      f"E: confirmed: shown: {events}")
                # Switching slots asks nothing written (P1), named or not
                events.clear()
                shown = win._display_shown
                win._show_preset_name("C3 Result", confirmed=False)
                win._show_preset_name(None, confirmed=False)
                check(not of("display write") and win._display_shown == shown,
                      f"slot: nothing written: {events}")
                # D. then the same preset again: as shown, nothing written
                fresh()
                win._show_preset_name("Rally C3", confirmed=False)
                win._show_preset_name(None, confirmed=False)
                fresh()
                check(not of("display write"), f"D: nothing more: {events}")
                # J. another preset not confirmed, then its slot
                faults(u=["FF"])
                apply({"FF": ff2}, name="Rally C3")
                faults()
                win._show_preset_name("Rally C3", confirmed=False)
                check(not of("display write")
                      and win._display_shown == shown_text("C3 Result"),
                      f"J: nothing written: {events}")
                # K. a name the display can't show, not confirmed, then a slot
                # without preset: nothing; applied as confirmed: cleared
                faults(u=["FF"])
                apply({"FF": ff1}, name="kmx")
                faults()
                win._show_preset_name(None, confirmed=False)
                check(not of("display write")
                      and win._display_shown == shown_text("C3 Result"),
                      f"K: nothing written: {events}")
                apply({"FF": ff2}, name="kmx")
                check(of("display write") == [("display write",
                                               window_module.display.CLEAR_TEXT)],
                      f"K: applied: cleared as before: {events}")
                # Removing an association has no display side effect.
                fresh()
                before_display = win._display_shown
                events.clear()
                win._remove_preset_from_slot()
                check(not of("display write") and win._display_shown == before_display
                      and win.active_preset is None,
                      f"removed from the slot without a display write: {events}")

                # --- R1: PresetApply can't be made after the write
                real_model = presets_module.PresetApply

                def broken(**_facts):
                    raise ValueError("facts that don't fit (test)")

                def untold(stored, **how):
                    presets_module.PresetApply = broken
                    try:
                        apply(stored, name="C3 Untold", **how)
                    finally:
                        presets_module.PresetApply = real_model
                    return True                 # back without the ValueError

                told = ("Preset “C3 Untold”: what became of it could not be told "
                        "for certain.")
                # A. After a write that went well
                fresh()
                logged = len(untold_logged)
                check(untold({"FF": ff2}) and of("write") == [
                    ("write", [(path("FF"), ff2)])] and io_as_before()
                    and win.active_preset == p and win.preset_state == "unconfirmed"
                    and win.rows["FF"].baseline == ff1 and not of("display")
                    and not_confirmed in events and toast() == (told, report)
                    and untold_logged[logged:] == [True],
                    f"R1-A: can't be told: {win.preset_state} {toast()} {untold_logged}")
                # B. With another change whose write failed; c4 (E-4): no
                # tile shows what was read back, FOR shows the value by hand.
                # FOR, pending before, is written first: FF isn't tried
                fresh()
                fo_hand = other_for()
                by_hand("FOR", fo_hand)
                faults(f=[path("FOR")])
                check(untold({"FF": ff2})
                      and ("status", i18n._("Write failed: {names}").format(
                          names="FOR, FF")) in events
                      and toast() == (with_hold(told + " Details: could not "
                                                "write: FOR, FF."), report)
                      and drv.values()[-1] == ("FOR", str(fo_hand))
                      and win.preset_state == "unconfirmed"
                      and win.rows["FOR"].get() == fo_hand
                      and win.device_values["FOR"] != fo_hand
                      and of("finish") == [("finish", None, None)],
                      f"R1-B: other write failed: {toast()}")
                # (C., a failed path that is none written: gone, see 17.)
                faults()
                # D. For a game and from the tray, while the window is closed
                fresh()
                win._in_background = True
                try:
                    check(untold({"FF": ff2}, game="C3 Game")
                          and of("desktop") == [("desktop", "game-preset",
                                                 "C3 Game started", told)]
                          and toast() == ("C3 Game started: " + told, report),
                          f"R1-D: game: {events}")
                    check(untold({"FF": ff1}) and of("desktop") == [
                        ("desktop", "tray-preset", "Understeer", told)],
                        f"R1-D: tray: {events}")
                finally:
                    win._in_background = kept["background"]
                check(not of("display write") and untold_logged[logged:] == [True] * 4,
                      f"R1: nothing on the display, each logged: {untold_logged}")
                # E. A write that failed, the result not told: from write()
                # on the desktop adds that value writes are blocked (V-2),
                # last, and the window V-1; before write() neither does
                # Each of the four cases below makes PresetApply fail on
                # purpose (untold()), which logs one ERROR; with the four
                # of the step table, eight in this step
                expect_error(
                    "What became of the values of a preset can't be told",
                    4,
                )
                logged = len(untold_logged)
                detail = " Details: could not write: FF."
                for how, kind, title, lead in (
                        ({}, "tray-preset", "Understeer", ""),
                        (dict(game="C3 Game"), "game-preset", "C3 Game started",
                         "C3 Game started: ")):
                    for attempted in (True, False):
                        fresh()
                        mark = drv.mark()
                        opened = len(drv.open_failed)
                        if attempted:
                            faults(f=[path("FF")])
                        else:
                            faults()
                            drv.fail_open["FF"] = errno.EACCES
                        win._in_background = True
                        try:
                            done = untold({"FF": ff2}, **how)
                        finally:
                            win._in_background = kept["background"]
                            drv.fail_open.clear()
                            faults()
                        sent = [("desktop", kind, title,
                                 told + detail + (" " + V2_DESKTOP_NOTE
                                                  if attempted else ""))]
                        shown_toast = ((with_hold(lead + told + detail), report)
                                       if attempted
                                       else (lead + told + detail, report))
                        check(done and of("desktop") == sent
                              and toast() == shown_toast
                              and drv.writes[mark:] == (
                                  [(dev.name, "FF", str(ff2))] if attempted else [])
                              and drv.open_failed[opened:] == (
                                  [] if attempted else ["FF"]),
                              f"R1-E: failed write, not told, {kind}, "
                              f"attempted {attempted}: {events}")
                check(untold_logged[logged:] == [True] * 4,
                      f"R1-E: each logged: {untold_logged}")
            finally:
                display_results.clear()
                win.preset_display_row.set_active(bool(kept["display"][0]))
            faults()
            # 33.-36. Nothing else written, read or asked for a password
            check(len(guard.violations) == violations
                  and device.run_privileged is _privileged,
                  "no privileged call, no password asked for")
        finally:
            faults()
            for name in reversed(put):
                delattr(win, name)
            window_module.write_tuning = real_write
            window_module.display.write = real_display
            presets_module.PresetApply = kept["model"]
            logging.getLogger("understeer.window").removeHandler(untold_handler)
            win.device_path = device_path
            win._in_background = kept["background"]
            win.preset_display_row.set_active(bool(kept["display"][0]))
            win._display_shown = kept["display"][1]     # nothing was written
            win._cancel_pending()       # nothing was pending before
            win.writable = kept["writable"]
            win.rows["SEN"].set_upper(*kept["upper"])
            odd = not_fake(kept["files"])
            check(not odd, f"preset results: not put back, no fake files: {odd}")
            if not odd:
                for a, data in kept["files"].items():
                    (dev / a).write_bytes(data)
            win.device_values = dict(kept["device_values"])
            put_tile_states(win, kept["states"])
            for a, row in win.rows.items():
                if row.get() != kept["shown"][a]:
                    row.set(kept["shown"][a])
                row.set_baseline(kept["baselines"][a])
            for preset, ownership_state in owned.items():
                if ownership_state == "made" and plain_there(preset):
                    preset.unlink()             # made by this step, nothing else
                elif os.path.lexists(preset):
                    # Not known for certain to be this step's own: left there
                    check(False, f"preset results: not removed, not known as "
                                 f"its own: {preset} ({ownership_state})")
            win._set_active_preset(*kept["active"])
            win._preset_unwritten = kept["unwritten"]
            win._pending_preset = kept["waiting"]
            win._preset_slot, win._slot_presets = kept["slot"][0], dict(kept["slot"][1])
            win._confirmed_here = kept["confirmed"][0]
            win._slot_confirmed = dict(kept["confirmed"][1])
            win._slot_unsure = kept["unsure"]
        check(window_module.write_tuning is real_write
              and window_module.display.write is real_display
              and presets_module.PresetApply is kept["model"]
              and all(getattr(getattr(win, n), "__func__", None) is getattr(TunerWindow, n)
                      for n in names),
              "preset results: every stand-in taken away again")
        after = state()
        check(after == kept and not win.pending and not win._live_timer,
              "preset results: left as found: " + ", ".join(
                  k for k in kept if after[k] != kept[k]))
    yield "preset results", preset_results

    def device_context():
        """c5b (E10, NF-2): what is known of a preset holds for the wheelbase
        and the slot it was applied in only. Connecting, disconnecting and
        switching slots run through the window's own code; only the folder
        the wheelbase is looked for in changes (device.SYSFS_GLOB, as in
        "library wheelbase gone"), and a second fake wheelbase, made new in
        the test's folder, is moved there and back to be unplugged."""
        TunerWindow = window_module.TunerWindow
        names = ("_read_state", "_notify")
        root = os.path.realpath(scratch)
        sysfs = os.path.join(root, "sysfs")
        fake_glob = device.SYSFS_GLOB
        none_glob = str(scratch / "sysfs" / "none" / "*")
        other_root = scratch / "sysfs" / "other"
        other = other_root / "ftec_tuning" / dev.name     # same model, own folder
        away = other_root / "away" / dev.name
        other_glob = str(other.parent / "*")
        # Where each fake folder must be: from the test's own folder only
        expected = {str(dev): os.path.join(sysfs, "ftec_tuning", dev.name),
                    str(other): os.path.join(sysfs, "other", "ftec_tuning", dev.name),
                    str(away): os.path.join(sysfs, "other", "away", dev.name)}
        presets_dir = os.path.realpath(config.CONFIG_DIR)

        def fake_dir(folder):
            """folder, as the window has it, is the folder of one of the two
            fake wheelbases: a plain folder, exactly where it must be."""
            folder = str(folder)
            return (folder in (str(dev), str(other)) and not os.path.islink(folder)
                    and os.path.isdir(folder)
                    and os.path.realpath(folder) == expected[folder])

        def fake_file(p):
            """p is a setting file of a fake wheelbase: its own plain file
            (no link, no second name), exactly where it must be."""
            folder, attr = os.path.split(str(p))
            if attr not in VALUES or not fake_dir(folder) or os.path.islink(p):
                return False
            try:
                links = os.lstat(p).st_nlink
            except OSError:
                return False
            return (os.path.isfile(p) and links == 1
                    and os.path.realpath(p) == os.path.join(expected[folder], attr))

        def not_fake(folder):
            return [a for a in VALUES if not fake_file(os.path.join(str(folder), a))]

        problems = [what for what, ok in (
            ("the fake wheelbase", win.device_path == str(dev) and fake_dir(dev)),
            ("its files", not not_fake(dev)),
            ("its folder looked in", fake_glob == str(scratch / "sysfs" / "ftec_tuning" / "*")),
            ("nothing pending", not win.pending and not win._live_timer),
            ("display option off", not config.get_setting("preset_on_display")),
            ("window shown", not win._in_background),
            ("no game running with a preset", not any(
                g["auto"] and g["game"] in win._game_watch.running
                for g in win.games_page.games)),
            ("no second wheelbase yet", not os.path.lexists(other_root)),
            ("the presets in the test's folder", presets_dir.startswith(root + os.sep)),
            ("no stand-ins in place", window_module.write_tuning is device.write_tuning
             and not drv.fail and window_module.find_device_path is device.find_device_path
             and all(getattr(getattr(win, n), "__func__", None) is getattr(TunerWindow, n)
                     for n in names)),
        ) if not ok]
        check(not problems, f"device context: not run, not as expected: {problems}")
        if problems:
            return

        def state():
            return dict(
                device=(win.device_path, win.writable, win.rumble_path,
                        win.angle_max, win.angle_auto, dict(win.wheel),
                        win.capabilities, win.tuning_mode.advanced),
                slot_names=(win.model, dict(win.slot_names),
                            dict(win.standard_slot_names)),
                plug_tick=getattr(win, "_plug_tick", None),
                device_values=dict(win.device_values),
                files=None if not_fake(dev) else
                {a: (dev / a).read_bytes() for a in VALUES},
                shown={a: r.get() for a, r in win.rows.items()},
                baselines={a: r.baseline for a, r in win.rows.items()},
                supported={a: r.row.get_sensitive() for a, r in win.rows.items()},
                states=tile_states(win),
                active=(win.active_preset, dict(win.active_values),
                        win.preset_state, dict(win.preset_adjusted)),
                unwritten=win._preset_unwritten,
                confirmed=(win._confirmed_here, dict(win._slot_confirmed)),   # E9-b
                unsure=win._slot_unsure,
                waiting=win._pending_preset,          # c5c
                slot=(win._preset_slot, dict(win._slot_presets)),
                upper=(int(win.rows["SEN"].adj.get_upper()), win.rows["SEN"].has_auto),
                glob=device.SYSFS_GLOB,
                display=(config.get_setting("preset_on_display"), win._display_shown),
                games=([dict(g) for g in win.games_page.games],
                       set(win._game_watch.running)),
                background=win._in_background)
        kept = state()
        games_list = win.games_page.games       # the same list put back
        real_write, real_read = window_module.write_tuning, win._read_state
        real_notify, real_display = win._notify, window_module.display.write
        real_find = window_module.find_device_path
        reads, writes, shows, told, put = [], [], [], [], []

        def read(attr_id):
            path = os.path.join(win.device_path or "", attr_id)
            if win.device_path is None or not fake_file(path):
                raise AssertionError(f"read outside the fake wheelbases: {path}")
            reads.append(attr_id)
            return real_read(attr_id)

        def write(permit, values):
            """write_tuning(), noted as {path: value} in the folder the
            window has: only under a value permit of the app's guard for
            that very folder, a fake one."""
            folder = win.device_path or ""
            paths = {os.path.join(folder, a): v for a, v in values.items()}
            outside = [p for p in paths if not fake_file(p)]
            bound = getattr(getattr(permit, "expectation", None), "folder", None)
            if outside or bound != os.path.realpath(folder):   # never handed on
                raise AssertionError(f"write outside the fake wheelbases: "
                                     f"{bound} {outside}")
            if not (isinstance(permit, device.TuningPermit)
                    and permit.guard is win.tuning_guard
                    and permit.op == device.OP_VALUES):
                raise AssertionError(f"not a value permit of the app's guard: "
                                     f"{permit!r}")
            writes.append(paths)
            return real_write(permit, values)

        def display_write(path, text):
            shows.append(text)          # never written
            return window_module.display.OK

        def notify(text, button=None, action=None):
            told.append(text)
            real_notify(text, button, action)

        # The test presets, as in "preset results": "reserved" (checked not
        # there, nothing written yet), "made" (written by this step, a plain
        # file there after each write; saving may replace the file, so no
        # inode is kept), "gone" (renamed on purpose, checked not there).
        owned = {}

        def plain_there(preset):
            """preset is a plain file of its own in the folder of the test's
            presets."""
            return (os.path.isfile(preset) and not os.path.islink(preset)
                    and not os.path.islink(preset.parent)
                    and os.path.realpath(preset.parent) == presets_dir
                    and os.path.realpath(preset) == os.path.join(presets_dir, preset.name)
                    and os.lstat(preset).st_nlink == 1)

        def reserve(name):
            preset = config.preset_path(name)
            if (preset in owned or os.path.lexists(preset)
                    or os.path.islink(preset.parent)
                    or os.path.realpath(preset.parent) != presets_dir):
                raise AssertionError(f"no new test preset there: {preset}")
            owned[preset] = "reserved"
            return preset

        def may_write(preset):
            state_of = owned.get(preset)
            if not (state_of == "reserved" and not os.path.lexists(preset)
                    or state_of == "made" and plain_there(preset)):
                raise AssertionError(f"test preset not its own: {preset} {state_of}")

        def made(preset):
            if not plain_there(preset):
                raise AssertionError(f"test preset not written as expected: {preset}")
            owned[preset] = "made"

        def gone(preset):
            if os.path.lexists(preset):
                raise AssertionError(f"test preset still there: {preset}")
            owned[preset] = "gone"

        def write_own(preset, call):
            """call(), which writes preset (through the window's own code or
            config), checked before and after."""
            may_write(preset)
            result = call()
            made(preset)
            return result

        def preset(name, values):
            path = config.preset_path(name)
            if owned.get(path) != "made":
                path = reserve(name)
            write_own(path, lambda: config.write_preset(path, name, values))
            return path

        # The second fake wheelbase: "none" (not made), "here" (in its
        # folder, looked for), "away" (moved out: unplugged)
        where = ["none"]

        def make_other(slot):
            """The second fake wheelbase, made new: folders and files that
            weren't there, each checked where it must be."""
            for folder in (other_root, other_root / "ftec_tuning", other,
                           other_root / "away"):
                folder.mkdir()          # an error if it is there already
                rel = os.path.relpath(str(folder), str(scratch / "sysfs"))
                if os.path.islink(folder) or os.path.realpath(folder) != \
                        os.path.join(sysfs, rel):
                    raise AssertionError(f"second wheelbase not where made: {folder}")
            # never over another file; its HID part only what the slot
            # interface needs (rim_id): no display, no firmware told
            fake_tuning_files(other, slot, other_root / "hid")
            where[0] = "here"
            odd = not_fake(other)
            if odd:
                raise AssertionError(f"second wheelbase not as made: {odd}")

        def move(to_away):
            """Unplug the second fake wheelbase (to_away) or plug it in
            again: only from and to where this step keeps it."""
            src, dst = (other, away) if to_away else (away, other)
            if not (where[0] == ("here" if to_away else "away")
                    and not os.path.islink(src) and os.path.isdir(src)
                    and os.path.realpath(src) == expected[str(src)]
                    and not os.path.lexists(dst) and not os.path.islink(dst.parent)
                    and os.path.realpath(dst.parent)
                    == os.path.dirname(expected[str(dst)])):
                raise AssertionError(f"not moved, not as made: {src} -> {dst}")
            os.rename(src, dst)
            where[0] = "away" if to_away else "here"
            if os.path.lexists(src) or not os.path.isdir(dst):
                raise AssertionError(f"not moved as asked: {src} -> {dst}")

        def io():
            """(reads, writes, display writes) since the last call."""
            result = (list(reads), list(writes), list(shows))
            reads.clear(), writes.clear(), shows.clear()
            return result

        def reload_only(result):
            """One read of every setting, nothing written or shown."""
            return result == (list(win.rows), [], [])

        def tray():
            return {e[0]: e[2] for e in application._tray_presets() if len(e) == 3}

        def label():
            return win.preset_label.get_label()

        def to_slot(slot):
            """The wheelbase switched slots, as in "preset per slot": its
            file (checked first), then the window reads the values again."""
            path = os.path.join(win.device_path or "", "SLOT")
            if win.device_path is None or not fake_file(path):
                raise AssertionError(f"slot file not a fake one: {path}")
            with open(path, "w") as f:
                f.write(f"{slot}\n")
            win._load_from_device()

        def plug(glob):
            """The folder looked in for a wheelbase, then a look right now."""
            device.SYSFS_GLOB = glob
            win._plug_tick = -1
            return win._check_plugged()

        def apply(path, writable=True):
            """writable False: no write access, until the next
            preset applied right away (as R7 does it, by hand)."""
            win.writable = writable
            win._apply_preset(path, bound=win._capture_values())
            complete_preset_readback()

        first = int((dev / "SLOT").read_text())     # checked above
        second = 2 if first != 2 else 3
        ff = [v for v in (41, 42, 43, 44, 45) if v != win.device_values.get("FF")]
        connected = i18n._("Wheelbase connected")
        disconnected = i18n._("Wheelbase disconnected")
        try:
            win._slot_presets = {}          # this step's slots only (kept above)
            window_module.write_tuning = write
            window_module.display.write = display_write
            for name, stand_in in zip(names, (read, notify)):
                setattr(win, name, stand_in)
                put.append(name)
            win.writable = True
            a = preset("C5 A", {"FF": ff[0]})
            lim = preset("C5 L", {"FF": ff[1], "XYZ": 1})
            p = preset("C5 P", {"FF": ff[2]})
            off = preset("C5 O", {"FF": ff[3]})
            # 1200, a valid value in the steps of the angle (as read, see
            # sharing.clean_values()); the tile, cut to 1080 just before it is
            # applied, shows and writes 1080: applied with limits
            cut = preset("C5 Cut", {"SEN": 1200, "FF": ff[0]})
            io()

            # 1. Start from a full read after the previous test fixture.
            win._load_from_device()
            apply(a)
            key = win._preset_slot
            io()
            check(not plug(fake_glob) and win.device_path == str(dev)
                  and win.preset_state == "applied" and tray().get("C5 A (driver values match)") is True
                  and win._preset_slot == key and io() == ([], [], []),
                  f"c5b-1: same wheelbase: {win.preset_state} {win._preset_slot}")

            # 2./5./6. Applied, a slot each, then the wheelbase goes away:
            # not confirmed, no tick, the slots forgotten, nothing read
            to_slot(second)
            to_slot(first)
            check(win._slot_presets.get((key[0], second)) is None
                  and win.active_preset == a, f"slot back: {win._slot_presets}")
            apply(a)
            to_slot(second)
            check(win._slot_presets.get(key) == a, f"A kept for its slot: {win._slot_presets}")
            to_slot(first)
            apply(a)                        # applied, as confirmed, when it goes
            check(win.preset_state == "applied", f"applied: {win.preset_state}")
            io()
            device.SYSFS_GLOB = none_glob
            win._detect_device()
            check(win.device_path is None and win.active_preset == a
                  and win.preset_state == "unconfirmed" and label() == "C5 A ?"
                  and tray().get("C5 A (not confirmed)") is False
                  and win._slot_presets == {} and win._preset_slot is None
                  and win._preset_unwritten and not win.pending
                  and not win._live_timer and io() == ([], [], []),
                  f"c5b-2: applied, disconnected: {win.preset_state} {label()} "
                  f"{win._slot_presets}")
            # 7./13.-15. Connected again (the window's own look): read once,
            # nothing confirmed by that; not in its first slot, nor in the
            # one before when switching
            check(plug(fake_glob) and win.device_path == str(dev)
                  and reload_only(io()) and win.preset_state == "unconfirmed"
                  and tray().get("C5 A (not confirmed)") is False
                  and win._preset_slot == key and win._slot_presets == {}
                  and connected in told,
                  f"c5b-7: connected again: {win.preset_state} {win._preset_slot}")
            to_slot(second)
            check(win._slot_presets == {} and win.active_preset is None
                  and reload_only(io()),
                  f"c5b-15: no slot of it: {win._slot_presets} {win.active_preset}")
            to_slot(first)
            check(win.active_preset is None and win._slot_presets == {},
                  f"c5b-14: none in its slot either: {win.active_preset}")

            # 3. With limits (26.: and what its tiles showed is forgotten)
            apply(lim)
            check(win.preset_state == "limited", f"limited: {win.preset_state}")
            io()
            device.SYSFS_GLOB = none_glob
            win._detect_device()
            check(win.preset_state == "unconfirmed" and label() == "C5 L ?"
                  and tray().get("C5 L (not confirmed)") is False
                  and io() == ([], [], []),
                  f"c5b-3: limited, disconnected: {win.preset_state} {label()}")
            plug(fake_glob)
            # 26. A value its tile showed otherwise (cut to the largest angle
            # it had then): that was the wheelbase before; now a difference
            # again ("•"). The events are taken before each check, so that
            # one failing check leaves none of them to the next.
            io()
            win.rows["SEN"].set_upper(1080, True)       # shown, nothing queued
            cut_set = io()
            check(sharing.clean_values({"SEN": 1200}) == {"SEN": 1200}
                  and int(win.rows["SEN"].adj.get_upper()) == 1080
                  and not win.pending and not win._live_timer
                  and cut_set == ([], [], []),
                  f"cut: the tile cut to 1080 only: {win.pending} {cut_set}")
            apply(cut)
            cut_io = io()
            check(win.preset_state == "limited"
                  and win.preset_adjusted == {"SEN": (1200, 1080)}
                  and win.active_values.get("SEN") == 1200
                  and win.rows["SEN"].get() == 1080
                  and win.device_values.get("SEN") == 1080
                  and label() == "C5 Cut ≈"
                  and cut_io == (["SEN", "FF", "SEN", "FF"], [{os.path.join(str(dev), "SEN"): 1080,
                                                  os.path.join(str(dev), "FF"): ff[0]}], []),
                  f"cut: {win.preset_state} {win.preset_adjusted} {label()} {cut_io}")
            device.SYSFS_GLOB = none_glob
            win._detect_device()
            gone_io = io()
            check(win.preset_adjusted == {} and win.preset_state == "unconfirmed"
                  and label() == "C5 Cut ? •"
                  and tray().get("C5 Cut (not confirmed)") is False
                  and win._slot_presets == {} and gone_io == ([], [], []),
                  f"c5b-26: no reference of the wheelbase before: "
                  f"{win.preset_adjusted} {label()} {gone_io}")
            plug(fake_glob)
            back_io = io()
            check(win.preset_adjusted == {} and win.preset_state == "unconfirmed"
                  and reload_only(back_io),
                  f"c5b-26: none after connecting: {win.preset_adjusted} {back_io}")

            # 4. Waiting for Apply, then the wheelbase goes away
            apply(a)
            io()
            apply(p, writable=False)
            check(win.preset_state == "pending" and win.pending
                  and io() == ([], [], []),
                  f"pending: {win.preset_state} {win.pending}")
            device.SYSFS_GLOB = none_glob
            win._detect_device()
            check(win.preset_state == "unconfirmed" and not win.pending
                  and not win._live_timer and label() == "C5 P ?"
                  and tray().get("C5 P (not confirmed)") is False
                  and io() == ([], [], []),
                  f"c5b-4: pending, disconnected: {win.preset_state} {win.pending}")

            # 11./12. Loaded without a wheelbase, then connected: still not
            # written, in no slot
            apply(off)
            check(win.preset_state == "offline" and win._preset_unwritten
                  and label() == "C5 O ○" and io() == ([], [], []),
                  f"c5b-11: offline: {win.preset_state}")
            plug(fake_glob)
            check(win.preset_state == "offline" and win._preset_unwritten
                  and tray().get("C5 O (not written)") is False
                  and win._slot_presets == {} and reload_only(io())
                  and not win.pending and not win._live_timer,
                  f"c5b-12: offline, connected: {win.preset_state} {label()}")
            to_slot(second)
            to_slot(first)
            check(win._slot_presets == {} and win.active_preset is None,
                  f"c5b-12: in no slot: {win._slot_presets}")

            # 16.-22. NF-2: A applied in the first slot, P chosen without
            # write access and thrown away in several ways: the first slot
            # keeps A; back there, A again, not confirmed (E9-a)
            def a_in_first():
                apply(a)
                to_slot(second)
                to_slot(first)
                check(win.active_preset == a and win._slot_presets.get(key) == a,
                      f"A in the first slot: {win._slot_presets}")
                apply(a)
                apply(p, writable=False)
                io()

            def back_to_a(case):
                io()
                to_slot(second)
                check(win._slot_presets.get(key) == a and win.active_preset is None
                      and reload_only(io()),
                      f"{case}: the first slot keeps A: {win._slot_presets}")
                to_slot(first)
                check(win.active_preset == a and win.preset_state == "unconfirmed"
                      and tray().get("C5 A (not confirmed)") is False
                      and reload_only(io()),
                      f"{case}: back: A, not confirmed: {win.active_preset} "
                      f"{win.preset_state}")

            a_in_first()
            win._undo_all()                                 # 16. Discard
            check(win.active_preset == p and win.preset_state == "unconfirmed"
                  and win._preset_unwritten and not win.pending
                  and io() == ([], [], []),
                  f"c5b-16: discarded: {win.preset_state}")
            back_to_a("c5b-16/20/21")
            a_in_first()
            win.writable = False                            # 17. taken back
            try:
                win.rows["FF"].set(win.device_values["FF"], silent=False)
            finally:
                win.writable = True
            check(not win.pending and win.preset_state == "unconfirmed"
                  and win._preset_unwritten and io() == ([], [], []),
                  f"c5b-17: taken back: {win.pending}")
            back_to_a("c5b-17")
            a_in_first()
            win._load_from_device()                         # 18. read again
            check(not win.pending and win.active_preset == p
                  and win._preset_unwritten and reload_only(io()),
                  f"c5b-18: read again: {win.active_preset}")
            back_to_a("c5b-18")
            a_in_first()
            to_slot(second)                                 # 19. on the wheelbase
            check(not win.pending and win._slot_presets.get(key) == a
                  and win.active_preset is None and reload_only(io()),
                  f"c5b-19: slot switched while waiting: {win._slot_presets}")
            to_slot(first)
            check(win.active_preset == a and win.preset_state == "unconfirmed"
                  and reload_only(io()),
                  f"c5b-19: back: {win.active_preset}")
            # 23./22. Taken out of the slot by hand, then P thrown away: the
            # slot has none and keeps none
            win._remove_preset_from_slot()
            check(win.active_preset is None and key not in win._slot_presets
                  and io() == ([], [], []),
                  f"c5b-23: removed: {win._slot_presets}")
            apply(p, writable=False)
            win._undo_all()
            to_slot(second)
            to_slot(first)
            check(key not in win._slot_presets and win.active_preset is None,
                  f"c5b-22: no slot of P, none of A again: {win._slot_presets}")
            # 24. Another language: P still kept out of the slots
            apply(p, writable=False)
            win._undo_all()
            io()
            win.relocalize()
            check(win.active_preset == p and win._preset_unwritten
                  and win.preset_state == "unconfirmed" and reload_only(io()),
                  f"c5b-24: language: {win.active_preset} {win._preset_unwritten}")
            to_slot(second)
            to_slot(first)
            check(key not in win._slot_presets, f"c5b-24: no slot: {win._slot_presets}")
            # 25. Saved: the same preset as it is stays out; a new one saved
            # from the values shown is in the slot, as before
            apply(p, writable=False)
            win._undo_all()
            io()
            check(write_own(p, lambda: save_into(win, p, "C5 P"))
                  and win.preset_state == "saved" and win._preset_unwritten
                  and io() == ([], [], []),
                  f"c5b-25: saved again: {win.preset_state}")
            to_slot(second)
            to_slot(first)
            check(key not in win._slot_presets and p not in win._slot_presets.values(),
                  f"c5b-25: still none: {win._slot_presets}")
            # 28. Renamed (NF-2): a preset of its own (P is in no slot and so
            # not active any more), chosen without write access and thrown
            # away, then renamed while still active: the same choice under
            # another name, still never written; nothing written or read,
            # in no slot afterwards
            chosen = preset("C5 R", {"FF": ff[2]})
            apply(chosen, writable=False)
            check(win.preset_state == "pending" and win.pending,
                  f"c5b-28: waiting: {win.preset_state} {win.pending}")
            win._undo_all()
            check(win.active_preset == chosen and win.preset_state == "unconfirmed"
                  and win._preset_unwritten and not win.pending,
                  f"c5b-28: thrown away: {win.active_preset} {win.preset_state}")
            renamed = reserve("C5 R Renamed")
            may_write(chosen)
            io()
            write_own(renamed, lambda: win._rename_preset(chosen, "C5 R", "C5 R Renamed"))
            gone(chosen)
            check(win.active_preset == renamed and win.preset_state == "unconfirmed"
                  and win._preset_unwritten and not win.pending and not win._live_timer
                  and io() == ([], [], []),
                  f"c5b-28: renamed: {win.active_preset} {win._preset_unwritten}")
            to_slot(second)
            to_slot(first)
            check(key not in win._slot_presets
                  and renamed not in win._slot_presets.values()
                  and chosen not in win._slot_presets.values(),
                  f"c5b-28: no slot: {win._slot_presets}")
            new = reserve("C5 Saved")
            check(write_own(new, lambda: save_into(win, new, "C5 Saved"))
                  and win.active_preset == new and not win._preset_unwritten,
                  f"c5b-25: saved new: {win.active_preset}")
            to_slot(second)
            check(win._slot_presets.get(key) == new,
                  f"c5b-25: a new one saved is in its slot, as before: {win._slot_presets}")
            to_slot(first)

            # 8. A second wheelbase (same model, its own folder, no HID part:
            # no display, no firmware told): connected after the first went,
            # unplugged and plugged in again under the same path; 9./10.
            # nothing of the first one's slots
            apply(a)
            to_slot(second)
            to_slot(first)
            check(win._slot_presets.get(key) == a, f"A in its slot: {win._slot_presets}")
            make_other(first)
            device.SYSFS_GLOB = none_glob
            win._detect_device()
            io()
            check(plug(other_glob) and win.device_path == str(other)
                  and reload_only(io()) and win._slot_presets == {}
                  and win.active_preset == a and win.preset_state == "unconfirmed"
                  and tray().get("C5 A (not confirmed)") is False,
                  f"c5b-9/10: another wheelbase: {win.device_path} {win._slot_presets}")
            move(True)                                      # unplugged
            check(plug(other_glob) and win.device_path is None
                  and disconnected in told and io() == ([], [], []),
                  f"c5b-8: unplugged: {win.device_path}")
            move(False)                                     # plugged in again
            apply(a)                                        # offline: chosen only
            check(win.preset_state == "offline", f"offline: {win.preset_state}")
            io()
            check(plug(other_glob) and win.device_path == str(other)
                  and reload_only(io()) and win.preset_state == "offline"
                  and win._preset_unwritten and win._slot_presets == {},
                  f"c5b-8: the same path again: {win.preset_state}")

            # R4. Gone and back within one look: its folder is gone when
            # looked at, found again (the same path) when looked for: the
            # look for it is the stand-in that puts it back first, all else
            # the window's own (_check_plugged, _detect_device). Never
            # without a wheelbase in between, and still nothing kept of it.
            # The tile cut to 1080 before each application (connecting gave
            # it the largest angle of this one again; reading the slot's
            # values doesn't change it, it is cut again all the same)
            win.rows["SEN"].set_upper(1080, True)
            apply(cut)
            to_slot(second)
            to_slot(first)
            win.rows["SEN"].set_upper(1080, True)
            apply(cut)
            check(win.preset_state == "limited" and win._slot_presets.get(key) == cut
                  and win.preset_adjusted == {"SEN": (1200, 1080)}
                  and win.rows["SEN"].get() == 1080
                  and win.device_values.get("SEN") == 1080,
                  f"R4: applied there: {win.preset_state} {win._slot_presets} "
                  f"{win.preset_adjusted}")
            move(True)
            seen = []

            def find_back():
                seen.append(win.device_path)
                if where[0] == "away":
                    move(False)         # back before it is looked for
                return real_find()
            io()
            told.clear()
            window_module.find_device_path = find_back
            try:
                looked = plug(other_glob)
            finally:
                window_module.find_device_path = real_find
            found_io = io()
            check(looked and seen == [str(other), str(other)] and where[0] == "here"
                  and win.device_path == str(other) and connected in told
                  and reload_only(found_io) and win.preset_state == "unconfirmed"
                  and tray().get("C5 Cut (not confirmed)") is False
                  and label() == "C5 Cut ? •" and win.preset_adjusted == {}
                  and win._slot_presets == {} and win._preset_unwritten
                  and not win.pending and not win._live_timer,
                  f"R4: gone and back at once: {seen} {win.preset_state} {label()} "
                  f"{win._slot_presets} {found_io}")

            # 27. A game running with its preset: connecting reads the
            # wheelbase anew and applies nothing (DRV-3f.9: no preset applied
            # on connecting, only when a game starts); nothing in the slot
            move(True)
            win.games_page.games = [dict(game="c5-game", name="C5 Game", auto=True,
                                         preset=a.name)]
            win._game_watch.running.add("c5-game")
            io()
            told.clear()
            mark = drv.mark()
            plug(fake_glob)                 # the other one gone, the first back
            r, w, s = io()
            check(win.device_path == str(dev) and reload_only((r, w, s))
                  and drv.writes[mark:] == [] and connected in told
                  and not any("C5 Game" in t or "C5 A" in t for t in told)
                  and not (win.active_preset == a and win.preset_state == "applied")
                  and not win.pending and not win._live_timer,
                  f"c5b-27: nothing applied for the game running: {w} {told} "
                  f"{win.preset_state}")
            win._check_games()              # still running: not started again
            check(io() == ([], [], []) and drv.writes[mark:] == [],
                  f"c5b-27: not applied later either: {drv.writes[mark:]}")
            win.games_page.games = games_list
            win._game_watch.running.discard("c5-game")
            to_slot(second)
            check(win._slot_presets.get(key) != a,
                  f"c5b-27: nothing applied in its slot: {win._slot_presets}")
            to_slot(first)

            # c5b-28 (R-d). A slot switch held on the second wheelbase
            # (chosen in the slot menu, the write failed: held), then it is
            # unplugged: no wheelbase, nothing read anew, release() not
            # asked, still held, not known, nothing written. The first one
            # is found then in place of it (another identity, the folder of
            # the switch gone): read anew, let go by the guard's own
            # release() (_replaced()). Each release() asked is noted, the
            # guard's own called as it is
            move(False)
            device.SYSFS_GLOB = none_glob
            win._detect_device()
            plug(other_glob)
            held_guard = win.tuning_guard
            slot_menu = list(win._slot_list)
            other_slot = win.device_values.get("SLOT")
            target = next((s for s in (second, first)
                           if s in slot_menu and s != other_slot), None)
            ready = (win.device_path == str(other) and where[0] == "here"
                     and not held_guard.busy and win.writable and not drv.fail
                     and target is not None and other_slot in slot_menu
                     and slot_menu[win.slot_dropdown.get_selected()] == other_slot)
            check(ready, f"c5b-28: not run, not as expected: {win.device_path} "
                         f"{where[0]} {held_guard.busy} {slot_menu} {other_slot}")
            if ready:
                held_change = None
                real_release = held_guard.release
                release_calls = []      # (the switch held, folder, why)

                def noted_release(change, folder=None, *, sample=None):
                    why = real_release(change, folder=folder, sample=sample)
                    release_calls.append((change is held_change, folder, why))
                    return why
                held_guard.release = noted_release
                try:
                    io()
                    mark = drv.mark()
                    drv.fail["SLOT"] = errno.EIO
                    try:
                        win.slot_dropdown.set_selected(slot_menu.index(target))
                    finally:
                        drv.fail.clear()
                    held_change = held_guard.change
                    held = (held_guard.busy and held_change is not None
                            and drv.writes[mark:] == [(dev.name, "SLOT", str(target))]
                            and io()[1] == [])
                    # Unplugged, then followed: no state to read
                    move(True)
                    plug(other_glob)
                    gone_io = io()
                    undo_held = {a: r.baseline for a, r in win.rows.items()}
                    win._follow_switch()
                    check(held and win.device_path is None and gone_io == ([], [], [])
                          and io() == ([], [], []) and release_calls == []
                          and held_guard.busy and held_guard.change is held_change
                          and win._slot_unsure
                          and {a: r.baseline for a, r in win.rows.items()} == undo_held
                          and drv.writes[mark:] == [(dev.name, "SLOT", str(target))],
                          f"c5b-28: unplugged while held: {held} {win.device_path} "
                          f"{gone_io} {release_calls} {held_guard.busy}")
                    # The first wheelbase found in place of it, then followed
                    plug(fake_glob)
                    found_io = io()
                    win._follow_switch()
                    follow_io = io()
                    check(win.device_path == str(dev) and where[0] == "away"
                          and found_io == ([], [], []) and reload_only(follow_io)
                          and not held_guard.busy and not win._slot_unsure
                          and release_calls == [(True, str(dev), None)]
                          and drv.writes[mark:] == [(dev.name, "SLOT", str(target))],
                          f"c5b-28: another wheelbase in its place, let go: "
                          f"{win.device_path} {found_io} {follow_io} "
                          f"{held_guard.busy} {release_calls}")
                finally:
                    vars(held_guard).pop("release", None)
                check("release" not in vars(held_guard),
                      "c5b-28: the guard's own release() again")
            check(not shows, f"no display written: {shows}")
        finally:
            try:
                # No game of this step: nothing applied by connecting below
                win.games_page.games = games_list
                win._game_watch.running.clear()
                win._game_watch.running.update(kept["games"][1])
                window_module.find_device_path = real_find
                # The second wheelbase where it was made (out of every look)
                if where[0] == "away":
                    try:
                        move(False)
                    except AssertionError as e:
                        check(False, f"device context: second wheelbase left: {e}")
                # The first wheelbase again, read through the checked stand-ins
                device.SYSFS_GLOB = fake_glob
                if win.device_path != str(dev):
                    win._detect_device()
                win._cancel_pending()
                win.writable = kept["device"][1]
                win.rows["SEN"].set_upper(*kept["upper"])
                odd = not_fake(dev)
                check(not odd and kept["files"] is not None,
                      f"device context: not put back, no fake files: {odd}")
                if not odd:
                    for k, data in kept["files"].items():
                        (dev / k).write_bytes(data)
                win.device_values = dict(kept["device_values"])
                put_tile_states(win, kept["states"])
                for k, row in win.rows.items():
                    if row.get() != kept["shown"][k]:
                        row.set(kept["shown"][k])
                    row.set_baseline(kept["baselines"][k])
                for path, ownership in owned.items():
                    if ownership == "made" and plain_there(path):
                        path.unlink()           # made by this step, nothing else
                    elif os.path.lexists(path):
                        # Not known for certain to be this step's own: left there
                        check(False, f"device context: not removed, not known as "
                                     f"its own: {path} ({ownership})")
                win._set_active_preset(*kept["active"])
                win._preset_unwritten = kept["unwritten"]
                win._pending_preset = kept["waiting"]
                win._preset_slot, win._slot_presets = kept["slot"][0], dict(kept["slot"][1])
                win._confirmed_here = kept["confirmed"][0]
                win._slot_confirmed = dict(kept["confirmed"][1])
                win._slot_unsure = kept["unsure"]
                win._display_shown = kept["display"][1]     # nothing was written
                if kept["plug_tick"] is None:
                    vars(win).pop("_plug_tick", None)
                else:
                    win._plug_tick = kept["plug_tick"]
            finally:
                for name in reversed(put):
                    delattr(win, name)
                window_module.write_tuning = real_write
                window_module.display.write = real_display
                window_module.find_device_path = real_find
        check(window_module.write_tuning is real_write
              and window_module.display.write is real_display
              and window_module.find_device_path is real_find
              and all(getattr(getattr(win, n), "__func__", None) is getattr(TunerWindow, n)
                      for n in names),
              "device context: every stand-in taken away again")
        after = state()
        check(after == kept and not win.pending and not win._live_timer,
              "device context: left as found: " + ", ".join(
                  k for k in kept if after[k] != kept[k]))
    yield "device and slot context", device_context

    def pending_context():
        """c5c: a preset waiting for Apply (no write access) is
        told for what it is once Apply writes it, from the facts of placing
        it and of that one write, if those still fit: nothing changed of it
        meanwhile, same wheelbase, slot and tuning menu. Else, and for every
        other write (switching slots, live, several values at once), the
        write as before, telling nothing of it. The display is never
        written then (C5-1). Apply is the real button of the window. The
        recorders show what was handed to write_tuning() and read back, the
        fake files what was written. A write that fails is one the driver
        rejects (EINVAL); the batch ends there. The guard's hold of value
        writes after it is let go before the next case (faults())."""
        from understeer.apply_result import APPLIED, FAILED, PARTLY, UNCONFIRMED
        from understeer.ui import presets as presets_module
        TunerWindow = window_module.TunerWindow
        names = ("_read_state", "_notify", "_set_status", "_desktop_notify",
                 "_show_preset_name", "_finish_preset")
        root = os.path.realpath(scratch)
        sysfs = os.path.join(root, "sysfs")
        fake_glob = device.SYSFS_GLOB
        none_glob = str(scratch / "sysfs" / "none" / "*")
        expected = os.path.join(sysfs, "ftec_tuning", dev.name)
        presets_dir = os.path.realpath(config.CONFIG_DIR)

        def fake_dir():
            return (win.device_path == str(dev) and not os.path.islink(dev)
                    and os.path.isdir(dev) and os.path.realpath(dev) == expected)

        def fake_file(p):
            """p is a setting file of the fake wheelbase: its own plain file
            (no link, no second name), exactly where it must be."""
            folder, attr = os.path.split(str(p))
            if (folder != str(dev) or attr not in VALUES or not fake_dir()
                    or os.path.islink(p)):
                return False
            try:
                links = os.lstat(p).st_nlink
            except OSError:
                return False
            return (os.path.isfile(p) and links == 1
                    and os.path.realpath(p) == os.path.join(expected, attr))

        def not_fake():
            return [a for a in VALUES if not fake_file(os.path.join(str(dev), a))]

        problems = [what for what, ok in (
            ("the fake wheelbase", fake_dir()),
            ("its files", not not_fake()),
            ("its folder looked in", fake_glob == str(scratch / "sysfs" / "ftec_tuning" / "*")),
            ("nothing pending", not win.pending and not win._live_timer),
            ("no preset waiting", win._pending_preset is None),
            ("display option off", not config.get_setting("preset_on_display")),
            ("window shown", not win._in_background),
            ("the presets in the test's folder", presets_dir.startswith(root + os.sep)),
            ("no game running with a preset", not any(
                g["auto"] and g["game"] in win._game_watch.running
                for g in win.games_page.games)),
            ("no stand-ins in place", window_module.write_tuning is device.write_tuning
             and not drv.fail and presets_module.PresetApply.__name__ == "PresetApply"
             and "poll" not in vars(win.tuning_mode)
             and all(getattr(getattr(win, n), "__func__", None) is getattr(TunerWindow, n)
                     for n in names)),
        ) if not ok]
        check(not problems, f"pending context: not run, not as expected: {problems}")
        if problems:
            return

        def state():
            """What this step changes, each as a copy of its own."""
            mode = win.tuning_mode
            return dict(
                device=(win.device_path, win.writable, win.rumble_path,
                        win.angle_max, win.angle_auto, dict(win.wheel),
                        win.capabilities),
                mode=(mode, mode.advanced, "poll" in vars(mode),
                      win.tuning_guard.busy),
                slot_names=(win.model, dict(win.slot_names),
                            dict(win.standard_slot_names)),
                plug_tick=getattr(win, "_plug_tick", None),
                device_values=dict(win.device_values),
                files=None if not_fake() else
                {a: (dev / a).read_bytes() for a in VALUES},
                shown={a: r.get() for a, r in win.rows.items()},
                baselines={a: r.baseline for a, r in win.rows.items()},
                supported={a: r.row.get_sensitive() for a, r in win.rows.items()},
                states=tile_states(win),
                active=(win.active_preset, dict(win.active_values),
                        win.preset_state, dict(win.preset_adjusted)),
                unwritten=win._preset_unwritten, waiting=win._pending_preset,
                pending=dict(win.pending),
                slot=(win._preset_slot, dict(win._slot_presets)),
                confirmed=(win._confirmed_here, dict(win._slot_confirmed)),   # E9-b
                unsure=win._slot_unsure,
                upper=(int(win.rows["SEN"].adj.get_upper()), win.rows["SEN"].has_auto),
                glob=device.SYSFS_GLOB,
                display=(config.get_setting("preset_on_display"), win._display_shown),
                games=([dict(g) for g in win.games_page.games],
                       set(win._game_watch.running)),
                background=win._in_background, model=presets_module.PresetApply)
        kept = state()
        real_write, real_read = window_module.write_tuning, win._read_state
        real_notify, real_status = win._notify, win._set_status
        real_show, real_display = win._show_preset_name, window_module.display.write
        real_finish = win._finish_preset
        real_mode = win.tuning_mode
        events, put, display_writes = [], [], []
        failing, unread, otherwise = [], set(), {}
        held_back = []          # a write failed: the guard holds values back

        def let_go():
            """The guard's hold after a failed write let go, as a report of
            another slot and back does it (read by check_tuning()); nothing
            of the window is told or changed, nothing written."""
            if not held_back:
                return
            held_back.clear()
            slot = (dev / "SLOT").read_text()
            wb_report(SLOT=2 if slot.strip() != "2" else 3)
            try:
                expected, why = device.expect_tuning(win.tuning_guard, str(dev),
                                                     win.slot_count)
                if why is None:
                    _permit, why = device.check_tuning(
                        win.tuning_guard, expected, device.OP_VALUES, {"FF"})
            finally:
                (dev / "SLOT").write_text(slot)
            win._load_from_device()
            if why is not None:
                raise AssertionError(f"value writes still held back: {why}")

        def faults(f=(), u=(), o=None):
            """f: the ids (or their paths) whose write the driver rejects."""
            let_go()
            failing[:] = [os.path.basename(x) for x in f]
            unread.clear()
            unread.update(u)
            otherwise.clear()
            otherwise.update(o or {})

        def read(attr_id):
            if attr_id in unread:
                got = UNREAD_EIO
            elif attr_id in otherwise:
                # Read back as another value, taken as valid as it is (a
                # stand-in of the driver: not looked at by plausible())
                got = (device.VALUE_READY, otherwise[attr_id], None)
            elif not fake_file(os.path.join(win.device_path or "", attr_id)):
                raise AssertionError(f"read outside the fake wheelbase: {attr_id}")
            else:
                got = real_read(attr_id)
            events.append((read_stage, attr_id))
            return got

        def write(permit, values):
            paths = {os.path.join(win.device_path or "", a): v
                     for a, v in values.items()}
            outside = [p for p in paths if not fake_file(p)]
            bound = getattr(getattr(permit, "expectation", None), "folder", None)
            if outside or bound != os.path.realpath(dev):   # never handed on
                raise AssertionError(f"write outside the fake wheelbase: "
                                     f"{bound} {outside}")
            if not (isinstance(permit, device.TuningPermit)
                    and permit.guard is win.tuning_guard
                    and permit.op == device.OP_VALUES):
                raise AssertionError(f"not a value permit of the app's guard: "
                                     f"{permit!r}")
            events.append(("write", paths))
            drv.fail.update(dict.fromkeys(failing, errno.EINVAL))
            try:
                result = real_write(permit, values)
            finally:
                drv.fail.clear()
            if result.failed:
                held_back[:] = [True]
            return result

        def display_write(path, text):
            events.append(("display write", text))      # never written
            display_writes.append(text)
            return window_module.display.OK

        def notify(text, button=None, action=None):
            phase = ("checking notice" if text.startswith(
                "The driver accepted the preset writes. Checking the values.") else "notify")
            events.append((phase, text, button))
            real_notify(text, button, action)

        def status(text):
            events.append(("status", text))
            real_status(text)

        def desktop(key, title, body):
            phase = ("checking desktop" if body.startswith(
                "The driver accepted the preset writes. Checking the values.") else "desktop")
            events.append((phase, key, title, body))   # not sent

        def show_name(name, confirmed=True):
            events.append(("display", name, confirmed))
            real_show(name, confirmed)

        def finish(*args, **kwargs):
            cls = real_finish(*args, **kwargs)
            events.append(("finish", args[3], cls, kwargs.get("show_name", True)))
            return cls

        # The test presets, as in "preset results"; reserved targets and
        # their folder are checked again right before each write
        owned = {}

        def plain_there(preset):
            return (os.path.isfile(preset) and not os.path.islink(preset)
                    and not os.path.islink(preset.parent)
                    and os.path.realpath(preset.parent) == presets_dir
                    and os.path.realpath(preset) == os.path.join(presets_dir, preset.name)
                    and os.lstat(preset).st_nlink == 1)

        def reserve(name):
            preset = config.preset_path(name)
            if (preset in owned or os.path.lexists(preset)
                    or os.path.islink(preset.parent)
                    or os.path.realpath(preset.parent) != presets_dir):
                raise AssertionError(f"no new test preset there: {preset}")
            owned[preset] = "reserved"
            return preset

        def may_write(preset):
            state_of = owned.get(preset)
            if not (state_of == "reserved" and not os.path.lexists(preset)
                    and not os.path.islink(preset.parent)
                    and os.path.realpath(preset.parent) == presets_dir
                    or state_of == "made" and plain_there(preset)):
                raise AssertionError(f"test preset not its own: {preset} {state_of}")

        def made(preset):
            if not plain_there(preset):
                raise AssertionError(f"test preset not written as expected: {preset}")
            owned[preset] = "made"

        def gone(preset):
            if os.path.lexists(preset):
                raise AssertionError(f"test preset still there: {preset}")
            owned[preset] = "gone"

        def write_own(preset, call):
            may_write(preset)
            result = call()
            made(preset)
            return result

        def preset(name, values):
            path = config.preset_path(name)
            if owned.get(path) != "made":
                path = reserve(name)
            write_own(path, lambda: config.write_preset(path, name, values))
            return path

        def take():
            """The events since the last call, which are gone then."""
            got = list(events)
            events.clear()
            return got

        def of(got, kind):
            return [e[1:] for e in got if e[0] == kind]

        def path(attr_id):
            return os.path.join(str(dev), attr_id)

        def once(got, *values):
            """One write_tuning() of these (id, value), in this very order,
            then a read of each of them in that order, nothing on the
            display."""
            return ([list(w.items()) for (w,) in of(got, "write")]
                    == [[(path(a), v) for a, v in values]]
                    and [e[0] for e in of(got, "read")] == [a for a, _v in values]
                    and not of(got, "display write"))

        def told_once(got):
            """What became of the preset, told once by Apply: (PresetApply,
            Classification), or (None, None)."""
            found = of(got, "finish")
            if len(found) != 1 or found[0][2] is not True:
                return None, None
            verified = of(got, "verification")
            if len(verified) == 1:
                result, = verified[0]
                return result, presets_module.classify(result)
            return found[0][:2]

        def on_file(attr_id):
            p = path(attr_id)
            if not fake_file(p):
                raise AssertionError(f"not the fake file: {p}")
            return int(open(p).read())

        def set_file(attr_id, value):
            """A value on the fake wheelbase itself, its file checked first."""
            p = path(attr_id)
            if not fake_file(p):
                raise AssertionError(f"not the fake file: {p}")
            with open(p, "w") as f:
                f.write(f"{value}\n")

        def unlike(attr_id, *choices):
            """A value neither shown, known, on file nor the tile's Undo."""
            return next(v for v in choices if v != win.rows[attr_id].get()
                        and v != win.device_values.get(attr_id)
                        and v != on_file(attr_id)
                        and v != win.rows[attr_id].baseline)

        def by_hand(attr_id, value):
            """A change by hand, without write access: pending."""
            win.rows[attr_id].set(value, silent=False)

        def pend(name, values):
            """name applied with values, without write access."""
            p = preset(name, values)
            win.writable = False
            take()
            win._apply_preset(p, bound=win._capture_values())
            complete_preset_readback()
            return p, take(), win._pending_preset

        def apply_button():
            return next(w for w in walk(win.pending_bar) if isinstance(w, Gtk.Button)
                        and w.get_label() == i18n._("Apply"))

        def click():
            """Apply, the window's own button."""
            take()
            apply_button().emit("clicked")
            result = complete_preset_readback()
            if result is not None:
                events.append(("verification", result))
            return take()

        def tray():
            return {e[0]: e[2] for e in application._tray_presets() if len(e) == 3}

        def label():
            return win.preset_label.get_label()

        def status_line():
            return win.status_label.get_label()

        def undo_to():
            return {a: r.baseline for a, r in win.rows.items()}

        def to_slot(slot):
            set_file("SLOT", slot)
            win._load_from_device()

        def plug(glob):
            device.SYSFS_GLOB = glob
            win._plug_tick = -1
            return win._check_plugged()

        report = i18n._("Report…")
        in_sync = i18n._("In sync with the driver")
        not_confirmed = "Not confirmed by the driver's readback"

        def write_failed(names):
            return i18n._("Write failed: {names}").format(names=names)

        first = on_file("SLOT")
        second = 2 if first != 2 else 3
        try:
            window_module.write_tuning = write
            window_module.display.write = display_write
            for name, stand_in in zip(names, (read, notify, status, desktop,
                                              show_name, finish)):
                setattr(win, name, stand_in)
                put.append(name)
            win._slot_presets = {}          # this step's slots only (kept above)

            def a_in_slot():
                """A applied right away (41.: as before, the display asked
                for its name) and kept for this slot: shown to be so."""
                a = preset("C5c A", {"FF": unlike("FF", 41, 42, 43, 44, 45)})
                win.writable = True
                take()
                win._apply_preset(a, bound=win._capture_values())
                complete_preset_readback()
                got = take()
                to_slot(second)
                to_slot(first)
                check(not of(got, "display") and win.preset_state == "applied"
                      and [e[2] for e in of(got, "finish")] == [True]
                      and win._slot_presets.get(win._preset_slot) == a,
                      f"c5c-41: applied right away, as before: {got} {win._slot_presets}")
                take()
                return a

            def in_slot_after(expected):
                """Leaving the slot and back: which preset the slot has."""
                to_slot(second)
                found = win._slot_presets.get(key)
                to_slot(first)
                take()
                return found == expected

            def placed(p, got, ctx, own, left_out=()):
                """p waits for Apply, placed as own (id: value queued)."""
                return (win.active_preset == p and win.preset_state == "pending"
                        and ctx is not None and ctx.path == p
                        and dict(ctx.placed.queued) == own
                        and tuple(ctx.placed.left_out) == tuple(left_out)
                        and ctx.device_path == str(dev)
                        and ctx.slot_key == (win.tuning_mode.advanced, first)
                        and not of(got, "write") and not of(got, "read")
                        and win._preset_unwritten)

            # C5c-1./2./39. Placed, then Apply: that write once, told as
            # applied; Undo to it; in its slot now; nothing on the display
            a = a_in_slot()
            key = win._preset_slot
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            p, got, ctx = pend("C5c P", {"FF": ff, "SHO": sho})
            check(placed(p, got, ctx, {"FF": ff, "SHO": sho})
                  and dict(ctx.values) == {"FF": ff, "SHO": sho}
                  and label() == "C5c P …"
                  and tray().get("C5c P (waiting for Apply)") is False,
                  f"c5c-1: placed: {win.preset_state} {ctx} {got}")
            got = click()
            result, cls = told_once(got)
            check(once(got, ("FF", ff), ("SHO", sho)) and cls == (APPLIED, False)
                  and win.preset_state == "applied" and label() == "C5c P"
                  and tray().get("C5c P (driver values match)") is True and win.preset_adjusted == {}
                  and win.rows["FF"].baseline == ff and win.rows["SHO"].baseline == sho
                  and not win._preset_unwritten and win._pending_preset is None
                  and not win.pending and not win._live_timer
                  and of(got, "notify") == [("Preset “C5c P” matches the values read from the driver.", None)]
                  and not of(got, "display") and not of(got, "desktop")
                  and status_line() == in_sync,
                  f"c5c-2: applied by Apply: {cls} {win.preset_state} {got}")
            check(in_slot_after(p), f"c5c-39: in its slot now: {win._slot_presets}")

            # C5c-3. With limits: the preset 1200, the tile cut to 1080; the
            # wheelbase first at 900 (its file, read again as usual)
            take()
            set_file("SEN", 900)
            win._load_from_device()
            reload_got = take()
            win.rows["SEN"].set_upper(1080, True)
            ready = (sharing.clean_values({"SEN": 1200}) == {"SEN": 1200}
                     and int(win.rows["SEN"].adj.get_upper()) == 1080
                     and win.device_values.get("SEN") == 900
                     and win.rows["SEN"].get() == 900 and "SEN" not in win.pending
                     and [e[0] for e in of(reload_got, "read")] == list(win.rows)
                     and not of(reload_got, "write"))
            ff = unlike("FF", 41, 42, 43, 44, 45)
            lim, got, ctx = pend("C5c Lim", {"SEN": 1200, "FF": ff})
            check(ready and placed(lim, got, ctx, {"SEN": 1080, "FF": ff})
                  and dict(ctx.placed.adjusted) == {"SEN": 1080}
                  and dict(ctx.values)["SEN"] == 1200 and win.pending.get("SEN") == 1080,
                  f"c5c-3: placed cut: {ready} {ctx} {got}")
            got = click()
            result, cls = told_once(got)
            check(once(got, ("SEN", 1080), ("FF", ff)) and cls == (APPLIED, True)
                  and win.preset_state == "limited" and label() == "C5c Lim ≈"
                  and win.preset_adjusted == {"SEN": (1200, 1080)}
                  and win.active_values.get("SEN") == 1200
                  and win.rows["SEN"].get() == win.device_values.get("SEN") == 1080
                  and win.rows["SEN"].baseline == 1080 and win.rows["FF"].baseline == ff
                  and tray().get("C5c Lim (driver values match with limits)") is True
                  and not win._preset_unwritten and not of(got, "display"),
                  f"c5c-3: with limits: {cls} {win.preset_adjusted} {got}")
            check(in_slot_after(lim), f"c5c-39: limited, in its slot: {win._slot_presets}")
            win.rows["SEN"].set_upper(*kept["upper"])

            # C5c-4.-11. What became of it, as for a preset applied right
            # away: failed, not read back, read back otherwise, not certain,
            # the result not to be told; never confirmed by a read back alone,
            # Undo only to what is confirmed, and (R3) never in the slot: A
            # stays there, shown to be there before each try
            cut = "Preset “C5c P” could not be written completely. Failed: "
            partly = "Preset “C5c P” was not applied completely. Details: "
            unsure = ("Preset “C5c P” is not confirmed by the driver's "
                      "readback. Details: ")
            told = ("Preset “C5c P”: what became of it could not be told for "
                    "certain.")
            # (10., a batch whose results are not certain: gone with
            # write_tuning(), whose results name each id.) The one that fails
            # comes last in 4. and 9.: the batch ends there; in 5. the first
            # fails, the other isn't tried
            for case in ("4 one failed", "5 all failed", "6 not read back",
                         "7 read back otherwise", "8 not shown", "9 failed, as asked",
                         "11 not to be told"):
                n = case.split()[0]
                a = a_in_slot()                 # 40.: A in the slot, just now
                ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
                old_ff, old_sho = on_file("FF"), on_file("SHO")
                p, got, ctx = pend("C5c P", {"FF": ff, "SHO": sho})
                ok = placed(p, got, ctx, {"FF": ff, "SHO": sho})
                base = undo_to()
                faults(**{
                    "4": dict(f=[path("SHO")]),
                    "5": dict(f=[path("FF"), path("SHO")]),
                    "6": dict(u=["SHO"]),
                    "7": dict(o={"SHO": 30}),
                    "8": dict(o={"SHO": 35}),
                    "9": dict(f=[path("SHO")], o={"SHO": sho}),
                    "11": dict(o={"SHO": 30}),
                }[n])
                if n == "11":
                    def no_model(**_facts):
                        raise ValueError("facts that don't fit (test)")
                    presets_module.PresetApply = no_model
                try:
                    got = click()
                finally:
                    presets_module.PresetApply = kept["model"]
                    failing.clear()
                    unread.clear()
                    otherwise.clear()
                result, cls = told_once(got)
                toast = of(got, "notify")
                # outcome, toast, status, what Undo goes to now, the
                # reference of the tiles, and what they show
                expect = {
                    "4": ((PARTLY, False),
                          (with_hold(cut + f"SHO ({sho} → {old_sho})"), report),
                          write_failed("SHO"), base,
                          {"SHO": (sho, old_sho)}, (ff, old_sho)),
                    "5": ((FAILED, False),
                          (with_hold(f"Preset “C5c P” could not be written. "
                                     f"Details: could not write: FF ({ff} → "
                                     f"{old_ff}), SHO ({sho} → {old_sho})."),
                           report), write_failed("FF, SHO"), base, {},
                          (old_ff, old_sho)),
                    "6": ((UNCONFIRMED, False), (unsure + "not read back: SHO.", None),
                          not_confirmed, base, {}, (ff, sho)),
                    "7": ((PARTLY, False),
                          (partly + f"read back otherwise: SHO ({sho} → 30).", None),
                          not_confirmed, base, {"SHO": (sho, 30)},
                          (ff, 30)),
                    "8": ((PARTLY, False),
                          (partly + "read back as a value that can't be shown "
                           f"here: SHO ({sho} → 35).", None), not_confirmed,
                          base, {}, (ff, sho)),
                    "9": ((PARTLY, False), (with_hold(cut + "SHO"), report),
                          write_failed("SHO"),
                          base, {}, (ff, sho)),
                    "11": (None, (told, report), not_confirmed, base, {}, (ff, sho)),
                }[n]
                check(ok and once(got, ("FF", ff), ("SHO", sho))
                      and (cls == expect[0] if n != "11"
                           else of(got, "finish") == [(None, None, True)])
                      and win.active_preset == p and win.preset_state == "unconfirmed"
                      and label().startswith("C5c P ?")
                      and tray().get("C5c P (not confirmed)") is False
                      and toast == [expect[1]] and status_line() == expect[2]
                      and undo_to() == expect[3] and win.preset_adjusted == expect[4]
                      and (win.rows["FF"].get(), win.rows["SHO"].get()) == expect[5]
                      and win._preset_unwritten
                      and win._pending_preset is None and not win.pending
                      and not win._live_timer and not of(got, "display")
                      and not of(got, "desktop"),
                      f"c5c-{case}: {cls} {win.preset_state} {toast} {status_line()!r} "
                      f"{win.preset_adjusted} {got}")
                if n == "7":
                    # Compared to what it shows now, read back: a change by hand
                    win.rows["SHO"].set(sho)            # the tile only
                    win._update_preset_indicator()
                    marked = label() == "C5c P ? •" and not win.pending
                    win.rows["SHO"].set(30)
                    win._update_preset_indicator()
                    check(marked and label() == "C5c P ?",
                          f"c5c-7: a change by hand marked: {marked} {label()}")
                check(in_slot_after(a), f"c5c-40 ({case}): the slot keeps A: "
                                        f"{win._slot_presets}")
                let_go()

            # C5c-12.-15., 43.-46. Others' changes, and its own values pending
            # before: written with it, as before; it still told for what it is
            for case in ("12 before", "13 after", "14 changed after", "15 taken back",
                         "43 other write failed", "44 other read back otherwise",
                         "45 its own value pending already",
                         "46 another value of its own pending"):
                n = case.split()[0]
                fo = unlike("FOR", 70, 80, 90, 110)
                ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
                old_fo = on_file("FOR")
                win.writable = False
                if n in ("12", "14", "15", "44"):
                    by_hand("FOR", fo)
                elif n == "45":
                    by_hand("FF", ff)
                elif n == "46":
                    by_hand("FF", next(v for v in (41, 42, 43, 44, 45, 46, 47)
                                       if v not in (ff, win.rows["FF"].get(),
                                                    win.device_values.get("FF"))))
                p, got, ctx = pend("C5c P", {"FF": ff, "SHO": sho})
                ok = placed(p, got, ctx, {"FF": ff, "SHO": sho})
                order = [("FF", ff), ("SHO", sho)]
                if n in ("12", "44"):
                    order = [("FOR", fo)] + order
                elif n in ("13", "43"):
                    # 43.: after it, so written last: failing, it ends the
                    # batch after the preset's own (one failing first ends it
                    # before them: "preset results", 20.)
                    by_hand("FOR", fo)
                    order = order + [("FOR", fo)]
                elif n == "14":
                    fo = unlike("FOR", 70, 80, 90, 110)
                    by_hand("FOR", fo)
                    order = [("FOR", fo)] + order
                elif n == "15":
                    by_hand("FOR", win.device_values["FOR"])    # out of pending
                if n in ("45", "46"):
                    ok = ok and ctx.placed.change("FF") == ("again" if n == "45"
                                                            else "replaced")
                kept_ctx = win._pending_preset is ctx
                faults(**{"43": dict(f=[path("FOR")]),
                          "44": dict(o={"FOR": 60})}.get(n, {}))
                try:
                    got = click()
                finally:
                    failing.clear()
                    unread.clear()
                    otherwise.clear()
                result, cls = told_once(got)
                note = {"43": (with_hold(f"Preset “C5c P” matches the values read from the driver. Details: other "
                                         f"changes could not be written: FOR "
                                         f"({fo} → {old_fo})."), report),
                        "44": (f"Preset “C5c P” matches the values read from the driver. Details: other changes read "
                               f"back otherwise: FOR ({fo} → 60).", None)}.get(
                                   n, ("Preset “C5c P” matches the values read from the driver.", None))
                line = {"43": write_failed("FOR"), "44": not_confirmed}.get(n, in_sync)
                check(ok and kept_ctx and once(got, *order) and cls == (APPLIED, False)
                      and win.preset_state == "applied" and not win._preset_unwritten
                      and of(got, "notify") == [note] and status_line() == line,
                      f"c5c-{case}: {cls} {of(got, 'notify')} {status_line()!r} {got}")
                let_go()

            # C5c-16.-19. One of its own settings changed meanwhile (also
            # back to its value, also one left out as there already): its
            # result isn't told; written as before, not confirmed
            for case in ("16 changed", "17 taken out", "18 changed and back",
                         "19 left out, changed"):
                ff = unlike("FF", 41, 42, 43, 44, 45)
                sho = (win.device_values["SHO"] if case.startswith("19")
                       else unlike("SHO", 40, 50, 60, 70))
                p, got, ctx = pend("C5c P", {"FF": ff, "SHO": sho})
                ok = (placed(p, got, ctx, {"FF": ff}, left_out=("SHO",))
                      if case.startswith("19")
                      else placed(p, got, ctx, {"FF": ff, "SHO": sho}))
                if case.startswith("16"):
                    by_hand("FF", unlike("FF", 41, 42, 43, 44, 45))
                elif case.startswith("17"):
                    by_hand("FF", win.device_values["FF"])
                elif case.startswith("18"):
                    by_hand("FF", unlike("FF", 41, 42, 43, 44, 45))
                    by_hand("FF", ff)
                else:
                    by_hand("SHO", unlike("SHO", 40, 50, 60, 70))
                dropped = win._pending_preset is None and win.preset_state == "pending"
                waiting = list(win.pending.items())
                got = click()
                check(ok and dropped and not of(got, "finish") and once(got, *waiting)
                      and win.preset_state == "unconfirmed" and win._preset_unwritten
                      and not of(got, "notify") and status_line() == in_sync,
                      f"c5c-{case}: not told: {dropped} {win.preset_state} {got}")

            # C5c-20./21./47. Another preset: the one before is no more; an
            # empty one, or one this version can use none of, drops it too
            # (the values stay pending, as before)
            ff = unlike("FF", 41, 42, 43, 44, 45)
            p, got, ctx = pend("C5c P", {"FF": ff})
            sho = unlike("SHO", 40, 50, 60, 70)
            q, got, ctx = pend("C5c Q", {"SHO": sho})
            ok = (placed(q, got, ctx, {"SHO": sho})
                  and dict(ctx.placed.pending_before) == {"FF": ff})
            got = click()
            result, cls = told_once(got)
            check(ok and once(got, ("FF", ff), ("SHO", sho)) and cls == (APPLIED, False)
                  and win.active_preset == q and win.preset_state == "applied",
                  f"c5c-20: the other preset told: {cls} {got}")
            for case, other in (("21 empty", {}), ("47 none of it known", {"XYZ": 1})):
                ff = unlike("FF", 41, 42, 43, 44, 45)
                p, got, ctx = pend("C5c P", {"FF": ff})
                e, got, ctx = pend("C5c E", other)
                ok = (ctx is None and win.active_preset == p
                      and win.preset_state == "pending" and win.pending == {"FF": ff})
                got = click()
                check(ok and not of(got, "finish") and win.preset_state == "unconfirmed"
                      and once(got, ("FF", ff)),
                      f"c5c-{case}: drops it: {ok} {got}")

            # C5c-22.-25. Thrown away, taken back, undone by hand: no more
            for case in ("22 Discard", "23 last value back", "24 Undo of a tile",
                         "25 Undo All with another change"):
                ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
                values = {"FF": ff} if case.startswith("23") else {"FF": ff, "SHO": sho}
                if case.startswith("25"):
                    win.writable = False
                    by_hand("FOR", unlike("FOR", 70, 80, 90, 110))
                p, got, ctx = pend("C5c P", values)
                ok = ctx is not None
                if case.startswith(("22", "25")):
                    win._undo_all()
                elif case.startswith("23"):
                    by_hand("FF", win.device_values["FF"])
                else:
                    win.rows["FF"].revert()         # back to its Undo value
                got = take()
                check(ok and win._pending_preset is None and win.active_preset == p
                      and win.preset_state in ("unconfirmed", "pending")
                      and not of(got, "write") and not of(got, "finish"),
                      f"c5c-{case}: dropped: {win._pending_preset} {win.preset_state}")
                if win.pending:
                    waiting = list(win.pending.items())
                    got = click()
                    check(not of(got, "finish") and once(got, *waiting)
                          and win.preset_state == "unconfirmed",
                          f"c5c-{case}: Apply tells nothing of it: {got}")
                win._cancel_pending()

            # C5c-26./27. The wheelbase gone, and back under the same path
            ff = unlike("FF", 41, 42, 43, 44, 45)
            p, got, ctx = pend("C5c P", {"FF": ff})
            ok = ctx is not None
            device.SYSFS_GLOB = none_glob
            win._detect_device()
            gone_ok = win._pending_preset is None and not win.pending
            plug(fake_glob)
            got = take()
            check(ok and gone_ok and win.device_path == str(dev)
                  and win._pending_preset is None and win.preset_state == "unconfirmed"
                  and not of(got, "write") and not of(got, "finish")
                  and [e[0] for e in of(got, "read")] == list(win.rows),
                  f"c5c-26/27: gone and back: {win._pending_preset} {got}")

            # C5c-29. Another slot (on the wheelbase): thrown away, no more
            ff = unlike("FF", 41, 42, 43, 44, 45)
            p, got, ctx = pend("C5c P", {"FF": ff})
            ok = ctx is not None
            to_slot(second)
            check(ok and win._pending_preset is None and not win.pending,
                  f"c5c-29: another slot: {win._pending_preset}")
            to_slot(first)

            # C5c-30. The tuning menu seen to change (the window's own poll
            # of it, the event a stand-in): no more, though it is the same
            # menu again; the values pending were bound to the menu before:
            # thrown away with it (_cancel_pending()), the new menu read
            # again, and Apply then writes none of them, queues none again
            # and leaves nothing to be taken up later
            ff = unlike("FF", 41, 42, 43, 44, 45)
            p, got, ctx = pend("C5c P", {"FF": ff})
            ok = ctx is not None
            events_left = [real_mode.CHANGED]
            real_mode.poll = lambda: events_left.pop() if events_left else None
            try:
                changed = win._check_tuning_mode()
            finally:
                del real_mode.poll
            seen = take()
            dropped = (changed and win._pending_preset is None and not win.pending
                       and not win._live_timer and win._values_expected is None
                       and not of(seen, "write") and not of(seen, "finish")
                       and [e[0] for e in of(seen, "read")] == list(win.rows))
            got = click()
            check(ok and dropped and got == [] and not win.pending
                  and win._pending_preset is None and not win._live_timer
                  and win._values_expected is None and on_file("FF") != ff
                  and win.preset_state == "unconfirmed",
                  f"c5c-30: the tuning menu changed: {dropped} {got} {win.pending}")

            # (The stand-in of a TuningMode switching: gone, a switch is the
            # guard's now, see "switch held, nothing else written".)
            win.tuning_switch.settle = 0        # after the menu event above

            # C5c-31./32. Renamed while waiting: still it, under its new name;
            # renamed after a change of it: still not told
            ff = unlike("FF", 41, 42, 43, 44, 45)
            r, got, ctx = pend("C5c R", {"FF": ff})
            ok = ctx is not None
            new = reserve("C5c R New")
            may_write(r)
            write_own(new, lambda: win._rename_preset(r, "C5c R", "C5c R New"))
            gone(r)
            moved_ctx = win._pending_preset
            got = click()
            result, cls = told_once(got)
            check(ok and moved_ctx is not None and moved_ctx.path == new
                  and moved_ctx.name == "C5c R New" and moved_ctx.placed is ctx.placed
                  and once(got, ("FF", ff)) and cls == (APPLIED, False)
                  and win.active_preset == new
                  and of(got, "notify") == [("Preset “C5c R New” matches the values read from the driver.", None)],
                  f"c5c-31: renamed: {moved_ctx} {cls} {got}")
            ff = unlike("FF", 41, 42, 43, 44, 45)
            r2, got, ctx = pend("C5c S", {"FF": ff})
            by_hand("FF", unlike("FF", 41, 42, 43, 44, 45))
            waiting = list(win.pending.items())
            new2 = reserve("C5c S New")
            may_write(r2)
            write_own(new2, lambda: win._rename_preset(r2, "C5c S", "C5c S New"))
            gone(r2)
            got = click()
            check(win.active_preset == new2 and not of(got, "finish")
                  and once(got, *waiting)
                  and win._pending_preset is None and win.preset_state == "unconfirmed",
                  f"c5c-32: renamed after a change: {got}")

            # C5c-33./48. Other values imported into it, or saved with other
            # values shown (the tile only): not what waits any more
            ff = unlike("FF", 41, 42, 43, 44, 45)
            i, got, ctx = pend("C5c I", {"FF": ff})
            ok = ctx is not None
            write_own(i, lambda: win._write_imported(
                i, "C5c I", {"FF": ff, "SHO": unlike("SHO", 40, 50, 60, 70)}))
            dropped = win._pending_preset is None and win.preset_state == "saved"
            got = click()
            check(ok and dropped and not of(got, "finish") and once(got, ("FF", ff)),
                  f"c5c-33: other values imported: {got}")
            ff = unlike("FF", 41, 42, 43, 44, 45)
            sv, got, ctx = pend("C5c Sv", {"FF": ff})
            ok = ctx is not None
            win.rows["SHO"].set(unlike("SHO", 40, 50, 60, 70))     # shown, not queued
            write_own(sv, lambda: save_into(win, sv, "C5c Sv"))
            dropped = win._pending_preset is None and win.preset_state == "saved"
            got = click()
            check(ok and dropped and not of(got, "finish") and once(got, ("FF", ff)),
                  f"c5c-48: saved with other values: {dropped} {got}")

            # C5c-34. Deleted while waiting (into the test's bin)
            ff = unlike("FF", 41, 42, 43, 44, 45)
            d, got, ctx = pend("C5c D", {"FF": ff})
            ok = ctx is not None
            may_write(d)
            win._delete_presets([d])
            gone(d)
            got = click()
            check(ok and win.active_preset is None and win._pending_preset is None
                  and not of(got, "finish") and once(got, ("FF", ff)),
                  f"c5c-34: deleted: {got}")

            # C5c-35./49. Another language: still waiting as placed, told
            # then; one dropped before stays dropped
            ff = unlike("FF", 41, 42, 43, 44, 45)
            p, got, ctx = pend("C5c P", {"FF": ff})
            win.relocalize()
            take()
            same = win._pending_preset is ctx and win.preset_state == "pending"
            got = click()
            result, cls = told_once(got)
            check(same and once(got, ("FF", ff)) and cls == (APPLIED, False)
                  and win.preset_state == "applied",
                  f"c5c-35: language: {same} {cls} {got}")
            ff = unlike("FF", 41, 42, 43, 44, 45)
            p, got, ctx = pend("C5c P", {"FF": ff, "SHO": unlike("SHO", 40, 50, 60, 70)})
            win.rows["SHO"].set(win.device_values["SHO"], silent=False)   # dropped
            win.relocalize()
            take()
            waiting = list(win.pending.items())
            still = win._pending_preset is None and waiting == [("FF", ff)]
            got = click()
            check(still and not of(got, "finish") and once(got, *waiting),
                  f"c5c-49: dropped before the language: {still} {got}")

            # C5c-36. Write access now (write access read again and
            # everything read again, as the window did after "Set Up"
            # before; there is no such button any more): no more
            ff = unlike("FF", 41, 42, 43, 44, 45)
            p, got, ctx = pend("C5c P", {"FF": ff})
            win.writable = bool(win.device_path) and device.can_write(win.device_path)
            win._refresh_device_state()
            win._start_inputs()
            got = take()
            check(ctx is not None and win.writable and win._pending_preset is None
                  and not win.pending and not of(got, "write")
                  and [e[0] for e in of(got, "read")] == list(win.rows),
                  f"c5c-36: write access meanwhile: {win._pending_preset} {got}")

            # C5c-37. Written another way (as switching slots does it first):
            # nothing of it told, not in the slot
            ff = unlike("FF", 41, 42, 43, 44, 45)
            p, got, ctx = pend("C5c P", {"FF": ff})
            take()
            win._flush_pending()
            got = take()
            check(ctx is not None and not of(got, "finish") and once(got, ("FF", ff))
                  and win._pending_preset is None and win.preset_state == "unconfirmed"
                  and win._preset_unwritten,
                  f"c5c-37: written another way: {got}")

            # C5c-38./50. Chosen for a game, or from the tray, waiting: Apply
            # by hand later tells it as applied, not for the game or the tray
            # again; no desktop note then
            ff = unlike("FF", 41, 42, 43, 44, 45)
            g = preset("C5c G", {"FF": ff})
            win.writable = False
            take()
            win._apply_preset(g, game="C5c Game", bound=win._capture_values())
            complete_preset_readback()
            got = take()
            ok = (win._pending_preset is not None and of(got, "notify") == [
                ("C5c Game started: preset “C5c G” loaded — click Apply to write it",
                 None)])
            got = click()
            result, cls = told_once(got)
            check(ok and cls == (APPLIED, False) and once(got, ("FF", ff))
                  and of(got, "notify") == [("Preset “C5c G” matches the values read from the driver.", None)]
                  and not of(got, "desktop") and not of(got, "display"),
                  f"c5c-38: for a game, applied by hand: {got}")
            ff = unlike("FF", 41, 42, 43, 44, 45)
            tr = preset("C5c T", {"FF": ff})
            win.writable = False
            take()
            win._in_background = True       # chosen in the tray, window closed
            try:
                win._apply_preset(tr, bound=win._capture_values())
                complete_preset_readback()
            finally:
                win._in_background = kept["background"]
            got = take()
            ok = (win._pending_preset is not None and of(got, "desktop") == [
                ("tray-preset", "Understeer", "Preset “C5c T” loaded, but not "
                 "written: open Understeer and click Apply.")])
            got = click()
            result, cls = told_once(got)
            check(ok and cls == (APPLIED, False) and once(got, ("FF", ff))
                  and of(got, "notify") == [("Preset “C5c T” matches the values read from the driver.", None)]
                  and not of(got, "desktop"),
                  f"c5c-50: from the tray, applied by hand: {got}")
            check(not display_writes, f"c5c-42: no display written: {display_writes}")
        finally:
            try:
                faults()
                vars(real_mode).pop("poll", None)
                win.tuning_mode = real_mode
                presets_module.PresetApply = kept["model"]
                win._in_background = kept["background"]
                device.SYSFS_GLOB = fake_glob
                if win.device_path != str(dev):
                    win._detect_device()                # through the checked stand-ins
                win._cancel_pending()
                win.writable = kept["device"][1]
                win.rows["SEN"].set_upper(*kept["upper"])
                odd = not_fake()
                check(not odd and kept["files"] is not None,
                      f"pending context: not put back, no fake files: {odd}")
                if not odd:
                    for k, data in kept["files"].items():
                        if fake_file(path(k)):          # each checked again
                            (dev / k).write_bytes(data)
                        else:
                            check(False, f"pending context: not put back: {k}")
                win.device_values = dict(kept["device_values"])
                put_tile_states(win, kept["states"])
                for k, row in win.rows.items():
                    if row.get() != kept["shown"][k]:
                        row.set(kept["shown"][k])
                    row.set_baseline(kept["baselines"][k])
                for p_, ownership in owned.items():
                    if ownership == "made" and plain_there(p_):
                        p_.unlink()             # made by this step, nothing else
                    elif os.path.lexists(p_):
                        check(False, f"pending context: not removed, not known as "
                                     f"its own: {p_} ({ownership})")
                win._set_active_preset(*kept["active"])
                win._preset_unwritten = kept["unwritten"]
                win._pending_preset = kept["waiting"]
                win._preset_slot, win._slot_presets = kept["slot"][0], dict(kept["slot"][1])
                win._confirmed_here = kept["confirmed"][0]
                win._slot_confirmed = dict(kept["confirmed"][1])
                win._slot_unsure = kept["unsure"]
                win._display_shown = kept["display"][1]     # nothing was written
                if kept["plug_tick"] is None:
                    vars(win).pop("_plug_tick", None)
                else:
                    win._plug_tick = kept["plug_tick"]
            finally:
                for name in reversed(put):
                    delattr(win, name)
                window_module.write_tuning = real_write
                window_module.display.write = real_display
                presets_module.PresetApply = kept["model"]
                vars(real_mode).pop("poll", None)
                win.tuning_mode = real_mode
        check(window_module.write_tuning is real_write
              and window_module.display.write is real_display
              and presets_module.PresetApply is kept["model"]
              and win.tuning_mode is real_mode and "poll" not in vars(real_mode)
              and all(getattr(getattr(win, n), "__func__", None) is getattr(TunerWindow, n)
                      for n in names),
              "pending context: every stand-in taken away again")
        after = state()
        check(after == kept and not win.pending and not win._live_timer,
              "pending context: left as found: " + ", ".join(
                  k for k in kept if after[k] != kept[k]))
    yield "pending preset context", pending_context
    def slot_return():
        """E9-b: a preset applied as confirmed in a slot (APPLIED, also with
        limits; right away or by Apply later) counts as applied again on
        coming back to that slot, from the values read there just then, if
        they are still those confirmed then and nothing seen meanwhile could
        make that untrue; else it is there again, as before, not confirmed.
        Coming back reads only what reading the slot reads anyway, writes
        nothing, tells nothing and shows nothing on the display (P1). The
        slot switches are those of the fake wheelbase: its SLOT file, then
        the window reads its values again; a switch chosen in the window
        is one write under the guard, held until the wheelbase reports it
        (wb_report()) and the window follows it (_follow_switch()). The
        recorders show what was handed to write_tuning() and read back."""
        from understeer.apply_result import APPLIED
        from understeer.ui import presets as presets_module
        TunerWindow = window_module.TunerWindow
        names = ("_read_state", "_notify", "_desktop_notify", "_show_preset_name",
                 "_finish_preset")
        root = os.path.realpath(scratch)
        sysfs = os.path.join(root, "sysfs")
        fake_glob = device.SYSFS_GLOB
        none_glob = str(scratch / "sysfs" / "none" / "*")
        expected = os.path.join(sysfs, "ftec_tuning", dev.name)
        presets_dir = os.path.realpath(config.CONFIG_DIR)

        def fake_dir():
            return (win.device_path == str(dev) and not os.path.islink(dev)
                    and os.path.isdir(dev) and os.path.realpath(dev) == expected)

        def fake_file(p):
            """p is a setting file of the fake wheelbase: its own plain file
            (no link, no second name), exactly where it must be."""
            folder, attr = os.path.split(str(p))
            if (folder != str(dev) or attr not in VALUES or not fake_dir()
                    or os.path.islink(p)):
                return False
            try:
                links = os.lstat(p).st_nlink
            except OSError:
                return False
            return (os.path.isfile(p) and links == 1
                    and os.path.realpath(p) == os.path.join(expected, attr))

        def not_fake():
            return [a for a in VALUES if not fake_file(os.path.join(str(dev), a))]

        problems = [what for what, ok in (
            ("the fake wheelbase", fake_dir()),
            ("its files", not not_fake()),
            ("its folder looked in", fake_glob == str(scratch / "sysfs" / "ftec_tuning" / "*")),
            ("nothing pending", not win.pending and not win._live_timer),
            ("no preset waiting", win._pending_preset is None),
            ("the slot known", not win._slot_unsure),
            ("display option off", not config.get_setting("preset_on_display")),
            ("window shown", not win._in_background),
            ("write access", win.writable),
            ("the presets in the test's folder", presets_dir.startswith(root + os.sep)),
            ("no game running with a preset", not any(
                g["auto"] and g["game"] in win._game_watch.running
                for g in win.games_page.games)),
            ("no stand-ins in place", window_module.write_tuning is device.write_tuning
             and not drv.fail and not win.tuning_guard.busy
             and presets_module.PresetApply.__name__ == "PresetApply"
             and "poll" not in vars(win.tuning_mode)
             and all(getattr(getattr(win, n), "__func__", None) is getattr(TunerWindow, n)
                     for n in names)),
        ) if not ok]
        check(not problems, f"slot return: not run, not as expected: {problems}")
        if problems:
            return

        def state():
            """What this step changes, each as a copy of its own."""
            mode = win.tuning_mode
            return dict(
                device=(win.device_path, win.writable, win.rumble_path,
                        win.angle_max, win.angle_auto, dict(win.wheel),
                        win.capabilities),
                mode=(mode, mode.advanced, "poll" in vars(mode),
                      win.tuning_guard.busy),
                slot_names=(win.model, dict(win.slot_names),
                            dict(win.standard_slot_names)),
                ticks=(getattr(win, "_plug_tick", None), getattr(win, "_caps_tick", None)),
                device_values=dict(win.device_values),
                files=None if not_fake() else
                {a: (dev / a).read_bytes() for a in VALUES},
                shown={a: r.get() for a, r in win.rows.items()},
                baselines={a: r.baseline for a, r in win.rows.items()},
                supported={a: r.row.get_sensitive() for a, r in win.rows.items()},
                states=tile_states(win),
                active=(win.active_preset, dict(win.active_values),
                        win.preset_state, dict(win.preset_adjusted)),
                unwritten=win._preset_unwritten, waiting=win._pending_preset,
                pending=dict(win.pending),
                slot=(win._preset_slot, dict(win._slot_presets)),
                confirmed=(win._confirmed_here, dict(win._slot_confirmed)),
                unsure=win._slot_unsure,
                upper=(int(win.rows["SEN"].adj.get_upper()), win.rows["SEN"].has_auto),
                glob=device.SYSFS_GLOB,
                display=(config.get_setting("preset_on_display"), win._display_shown),
                display_ui=(win.preset_display_row.get_active(),
                            win.display_entry.get_text(), win._display_text_sent),
                games=([dict(g) for g in win.games_page.games],
                       set(win._game_watch.running)),
                background=win._in_background, model=presets_module.PresetApply)
        kept = state()
        real_write, real_read = window_module.write_tuning, win._read_state
        real_notify, real_show = win._notify, win._show_preset_name
        real_display, real_finish = window_module.display.write, win._finish_preset
        real_mode = win.tuning_mode
        events, put, display_writes = [], [], []
        failing, unread, otherwise, absent = [], set(), {}, set()
        held_back = []          # a write failed: the guard holds values back

        def let_go():
            """The guard's hold after a failed write let go, as a report of
            another slot and back does it (read by check_tuning()); nothing
            of the window is told or changed, nothing written."""
            if not held_back:
                return
            held_back.clear()
            slot = (dev / "SLOT").read_text()
            wb_report(SLOT=2 if slot.strip() != "2" else 3)
            try:
                expected, why = device.expect_tuning(win.tuning_guard, str(dev),
                                                     win.slot_count)
                if why is None:
                    _permit, why = device.check_tuning(
                        win.tuning_guard, expected, device.OP_VALUES, {"FF"})
            finally:
                (dev / "SLOT").write_text(slot)
            win._load_from_device()
            if why is not None:
                raise AssertionError(f"value writes still held back: {why}")

        def faults(f=(), u=(), o=None, m=()):
            """f: the ids (or their paths) whose write the driver rejects;
            u: not read (EIO), o: read as other values, m: read as files
            that aren't there (ENOENT)."""
            let_go()
            failing[:] = [os.path.basename(x) for x in f]
            unread.clear()
            unread.update(u)
            otherwise.clear()
            otherwise.update(o or {})
            absent.clear()
            absent.update(m)

        def read(attr_id):
            if attr_id in absent:
                # Read as not there (ENOENT): the file left alone, not
                # removed from the fake wheelbase
                got = (device.VALUE_MISSING, None, errno.ENOENT)
            elif attr_id in unread:
                got = UNREAD_EIO
            elif attr_id in otherwise:
                # Read back as another value, taken as valid as it is (a
                # stand-in of the driver: not looked at by plausible())
                got = (device.VALUE_READY, otherwise[attr_id], None)
            elif not fake_file(os.path.join(win.device_path or "", attr_id)):
                raise AssertionError(f"read outside the fake wheelbase: {attr_id}")
            else:
                got = real_read(attr_id)
            events.append((read_stage, attr_id))
            return got

        def write(permit, values):
            paths = {os.path.join(win.device_path or "", a): v
                     for a, v in values.items()}
            outside = [p for p in paths if not fake_file(p)]
            bound = getattr(getattr(permit, "expectation", None), "folder", None)
            if outside or bound != os.path.realpath(dev):   # never handed on
                raise AssertionError(f"write outside the fake wheelbase: "
                                     f"{bound} {outside}")
            if not (isinstance(permit, device.TuningPermit)
                    and permit.guard is win.tuning_guard
                    and permit.op == device.OP_VALUES):
                raise AssertionError(f"not a value permit of the app's guard: "
                                     f"{permit!r}")
            events.append(("write", paths))
            drv.fail.update(dict.fromkeys(failing, errno.EINVAL))
            try:
                result = real_write(permit, values)
            finally:
                drv.fail.clear()
            if result.failed:
                held_back[:] = [True]
            return result

        display_results = []        # what it returns next (E9b-39), else OK

        def display_write(path, text):
            events.append(("display write", text))      # never written
            display_writes.append((path, text))
            return display_results.pop(0) if display_results else window_module.display.OK

        def notify(text, button=None, action=None):
            phase = ("checking notice" if text.startswith(
                "The driver accepted the preset writes. Checking the values.") else "notify")
            events.append((phase, text, button))
            real_notify(text, button, action)

        def desktop(key, title, body):
            phase = ("checking desktop" if body.startswith(
                "The driver accepted the preset writes. Checking the values.") else "desktop")
            events.append((phase, key, title, body))   # not sent

        def show_name(name, confirmed=True):
            events.append(("display", name, confirmed))
            real_show(name, confirmed)

        def finish(*args, **kwargs):
            cls = real_finish(*args, **kwargs)
            events.append(("finish", args[3], cls, kwargs.get("show_name", True)))
            return cls

        # The test presets: reserved targets and their folder are checked
        # again right before each write
        owned = {}

        def plain_there(preset):
            return (os.path.isfile(preset) and not os.path.islink(preset)
                    and not os.path.islink(preset.parent)
                    and os.path.realpath(preset.parent) == presets_dir
                    and os.path.realpath(preset) == os.path.join(presets_dir, preset.name)
                    and os.lstat(preset).st_nlink == 1)

        def reserve(name):
            preset = config.preset_path(name)
            if (preset in owned or os.path.lexists(preset)
                    or os.path.islink(preset.parent)
                    or os.path.realpath(preset.parent) != presets_dir):
                raise AssertionError(f"no new test preset there: {preset}")
            owned[preset] = "reserved"
            return preset

        def may_write(preset):
            state_of = owned.get(preset)
            if not (state_of == "reserved" and not os.path.lexists(preset)
                    and not os.path.islink(preset.parent)
                    and os.path.realpath(preset.parent) == presets_dir
                    or state_of == "made" and plain_there(preset)):
                raise AssertionError(f"test preset not its own: {preset} {state_of}")

        def made(preset):
            if not plain_there(preset):
                raise AssertionError(f"test preset not written as expected: {preset}")
            owned[preset] = "made"

        def gone(preset):
            if os.path.lexists(preset):
                raise AssertionError(f"test preset still there: {preset}")
            owned[preset] = "gone"

        def write_own(preset, call):
            may_write(preset)
            result = call()
            made(preset)
            return result

        def preset(name, values):
            p = config.preset_path(name)
            if owned.get(p) != "made":
                p = reserve(name)
            write_own(p, lambda: config.write_preset(p, name, values))
            return p

        def take():
            """The events since the last call, which are gone then."""
            got = list(events)
            events.clear()
            return got

        def of(got, kind):
            return [e[1:] for e in got if e[0] == kind]

        def path(attr_id):
            return os.path.join(str(dev), attr_id)

        def on_file(attr_id):
            p = path(attr_id)
            if not fake_file(p):
                raise AssertionError(f"not the fake file: {p}")
            return int(open(p).read())

        def set_file(attr_id, value):
            """A value on the fake wheelbase itself, its file checked first."""
            p = path(attr_id)
            if not fake_file(p):
                raise AssertionError(f"not the fake file: {p}")
            with open(p, "w") as f:
                f.write(f"{value}\n")

        def unlike(attr_id, *choices):
            """A value neither shown, known, on file nor the tile's Undo."""
            return next(v for v in choices if v != win.rows[attr_id].get()
                        and v != win.device_values.get(attr_id)
                        and v != on_file(attr_id)
                        and v != win.rows[attr_id].baseline)

        def by_hand(attr_id, value):
            win.rows[attr_id].set(value, silent=False)

        def apply(p, writable=True):
            """p applied right away (writable False: placed, waiting for
            Apply); its events."""
            win.writable = writable
            take()
            win._apply_preset(p, bound=win._capture_values())
            result = complete_preset_readback()
            if result is not None:
                events.append(("verification", result))
            return take()

        def apply_button():
            return next(w for w in walk(win.pending_bar) if isinstance(w, Gtk.Button)
                        and w.get_label() == i18n._("Apply"))

        def click():
            """Apply, the window's own button; then write access again."""
            take()
            apply_button().emit("clicked")
            result = complete_preset_readback()
            if result is not None:
                events.append(("verification", result))
            got = take()
            win.writable = True
            return got

        def to_slot(slot):
            set_file("SLOT", slot)
            win._load_from_device()

        def away_and_back():
            """To the second slot and back to the first; their events."""
            take()
            to_slot(second)
            to_slot(first)
            return take()

        def plug(glob):
            device.SYSFS_GLOB = glob
            win._plug_tick = -1
            return win._check_plugged()

        def tray():
            return {e[0]: e[2] for e in application._tray_presets() if len(e) == 3}

        def label():
            return win.preset_label.get_label()

        def undo_to():
            return {a: r.baseline for a, r in win.rows.items()}

        def undo_read():
            """Undo to what was read: the value shown for a value read as
            valid, no baseline for any other (D2a: baselines only from
            values read as valid)."""
            return {a: r.get() if win.value_states.get(a, ("observed",))[0]
                    == "observed" else None for a, r in win.rows.items()}

        def reloads_only(got, n=2):
            """Full slot reads, with no writes, notices or display requests."""
            return ([e[0] for e in of(got, "read")] == list(win.rows) * n
                    and not of(got, "write") and not of(got, "notify")
                    and not of(got, "desktop") and not of(got, "display write")
                    and not of(got, "display"))

        def confirmed(p, name, got, state="applied", adjusted=None, n=2):
            """Back in the first slot: p applied, as confirmed then; its
            reference and mark as then, checked in the tray; Undo to what
            was read; nothing else done for it."""
            here = win._confirmed_here
            return (win.active_preset == p and win.preset_state == state
                    and here is not None and here.path == p and here.slot_key == key
                    and key not in win._slot_confirmed
                    and win._slot_presets.get(key) == p
                    and win.preset_adjusted == (adjusted or {})
                    and label() == (f"{name} ≈" if state == "limited" else name)
                    and tray().get(f"{name} (driver values match with limits)" if state == "limited"
                                   else f"{name} (driver values match)") is True
                    and not win._preset_unwritten and not win.pending
                    and not win._live_timer and win._pending_preset is None
                    and undo_to() == undo_read()
                    and reloads_only(got, n))

        def not_confirmed(p, name, got, mark="", n=2):
            """Back in the first slot: p there again, not confirmed."""
            return (win.active_preset == p and win.preset_state == "unconfirmed"
                    and win._confirmed_here is None and key not in win._slot_confirmed
                    and win.preset_adjusted == {}
                    and label() == f"{name} ?{mark}"
                    and tray().get(f"{name} (not confirmed)") is False
                    and not win.pending and not win._live_timer
                    and undo_to() == undo_read()
                    and reloads_only(got, n))

        def confirmed_in_first(name, values):
            """name applied right away, as confirmed, and in the first slot,
            shown to be so: away and back, confirmed there again."""
            p = preset(name, values)
            got = apply(p)
            here = win._confirmed_here
            ok = (here is not None and here.path == p and win.preset_state == "applied"
                  and dict(here.read) == dict(values) and here.slot_key == key)
            back = away_and_back()
            check(ok and confirmed(p, name, back),
                  f"slot return: {name} confirmed in the first slot: {here} "
                  f"{win.preset_state} {label()} {got} {back}")
            take()
            return p

        first = on_file("SLOT")
        second = 2 if first != 2 else 3
        key = (win.tuning_mode.advanced, first)
        try:
            window_module.write_tuning = write
            window_module.display.write = display_write
            for name, stand_in in zip(names, (read, notify, desktop, show_name, finish)):
                setattr(win, name, stand_in)
                put.append(name)
            win._slot_presets, win._slot_confirmed = {}, {}     # this step's only (kept above)
            check(win._preset_slot == key, f"slot return: in the first slot: "
                                           f"{win._preset_slot} {key}")

            # E9b-1./28./35. Applied right away, as confirmed; a slot without
            # preset; back: applied again, as read then, nothing else done.
            # 35.: the helper itself (directly): a value not shown as read
            # back keeps nothing for the slot
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            a = preset("C5d A", {"FF": ff, "SHO": sho})
            got = apply(a)
            here = win._confirmed_here
            verified = of(got, "verification")
            result = verified[0][0] if len(verified) == 1 else None
            made_ok = (win.preset_state == "applied" and here is not None
                       and here.path == a and here.slot_key == key
                       and dict(here.read) == {"FF": ff, "SHO": sho}
                       and dict(here.values) == {"FF": ff, "SHO": sho}
                       and here.applied == frozenset({"FF", "SHO"})
                       and here.state == "applied" and dict(here.adjusted) == {}
                       and here.ignored == frozenset() and here.device_path == str(dev)
                       and set(here.limits) <= {"FF", "SHO"}
                       and [list(w.items()) for (w,) in of(got, "write")]
                       == [[(path("FF"), ff), (path("SHO"), sho)]]
                       and [e[0] for e in of(got, "read")] == ["FF", "SHO"])
            helper = (result is not None
                      and win._slot_confirmation(a, {"FF": ff, "SHO": sho}, result,
                                                 {"FF": ff, "SHO": sho}, "applied", here.file_stamp)
                      is not None
                      and win._slot_confirmation(a, {"FF": ff, "SHO": sho}, result,
                                                 {"FF": ff}, "applied", here.file_stamp) is None)
            take()
            to_slot(second)
            away = take()
            empty = (win.active_preset is None and win._slot_confirmed.get(key) is here
                     and win._confirmed_here is None and win._slot_presets.get(key) == a
                     and reloads_only(away, 1))
            to_slot(first)
            back = take()
            check(made_ok and helper and empty and confirmed(a, "C5d A", back, n=1)
                  and win._confirmed_here is here,
                  f"E9b-1: back, applied as confirmed: {made_ok} {helper} {empty} "
                  f"{win.preset_state} {label()} {back}")

            # E9b-2. Applied by Apply later, as confirmed: the same
            ff = unlike("FF", 41, 42, 43, 44, 45)
            p = preset("C5d P", {"FF": ff})
            got = apply(p, writable=False)
            waiting = win.preset_state == "pending" and win._confirmed_here is None
            got = click()
            told = of(got, "finish")
            verification = of(got, "verification")
            ok = (len(told) == 1 and told[0][1] is not None
                  and told[0][1].outcome == presets_module.CHECKING and told[0][2] is True
                  and len(verification) == 1
                  and presets_module.classify(verification[0][0]).outcome == APPLIED
                  and win._confirmed_here is not None and win._confirmed_here.path == p
                  and not of(got, "display"))
            back = away_and_back()
            check(waiting and ok and confirmed(p, "C5d P", back),
                  f"E9b-2: applied by Apply, back: {waiting} {ok} {label()} {back}")

            # E9b-3./4. With limits: the preset 1200, the tile cut to 1080,
            # the wheelbase first at 900 (its file, read again as usual).
            # Back with the same limits: limited, its reference again; then
            # the tile's limit not as then: not confirmed, no reference
            take()
            set_file("SEN", 900)
            win._load_from_device()
            reload_got = take()
            win.rows["SEN"].set_upper(1080, True)
            ready = (sharing.clean_values({"SEN": 1200}) == {"SEN": 1200}
                     and int(win.rows["SEN"].adj.get_upper()) == 1080
                     and win.device_values.get("SEN") == 900
                     and win.rows["SEN"].get() == 900 and not win.pending
                     and reloads_only(reload_got, 1))
            ff = unlike("FF", 41, 42, 43, 44, 45)
            cut = preset("C5d Cut", {"SEN": 1200, "FF": ff})
            got = apply(cut)
            here = win._confirmed_here
            ok = (win.preset_state == "limited"
                  and win.preset_adjusted == {"SEN": (1200, 1080)}
                  and here is not None and here.state == "limited"
                  and dict(here.adjusted) == {"SEN": (1200, 1080)}
                  and dict(here.read) == {"SEN": 1080, "FF": ff}
                  and here.limits["SEN"][1] == 1080
                  and [list(w.items()) for (w,) in of(got, "write")]
                  == [[(path("SEN"), 1080), (path("FF"), ff)]])
            back = away_and_back()
            check(ready and ok and confirmed(cut, "C5d Cut", back, "limited",
                                             {"SEN": (1200, 1080)}),
                  f"E9b-3: limited, back: {ready} {ok} {win.preset_state} "
                  f"{win.preset_adjusted} {label()} {back}")
            take()
            to_slot(second)
            win.rows["SEN"].set_upper(*kept["upper"])       # the tile as before
            to_slot(first)
            got = take()
            check(kept["upper"][0] != 1080 and on_file("SEN") == 1080
                  and win.rows["SEN"].get() == 1080
                  and not_confirmed(cut, "C5d Cut", got, " •"),
                  f"E9b-4: other limits: {win.preset_state} {win.preset_adjusted} "
                  f"{label()} {got}")

            # E9b-5. Read again otherwise there (the slot's value changed)
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
            to_slot(second)
            set_file("SHO", unlike("SHO", 40, 50, 60, 70))
            to_slot(first)
            got = take()
            check(not_confirmed(a, "C5d A", got, " •"),
                  f"E9b-5: read otherwise: {win.preset_state} {label()} {got}")

            # E9b-6./7. Not read back (not supported then): not confirmed;
            # read again as then later: still not (looked at once)
            set_file("SHO", sho)
            a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
            to_slot(second)
            faults(u=["SHO"])
            try:
                to_slot(first)
            finally:
                faults()
            got = take()
            gone_ok = (win.active_preset == a and win.preset_state == "unconfirmed"
                       and win._confirmed_here is None
                       and win.device_values.get("SHO") is None
                       and not win.rows["SHO"].row.get_sensitive()
                       and [e[0] for e in of(got, "read")] == list(win.rows) * 2)
            win._load_from_device()                 # read as then again
            got = away_and_back()
            check(gone_ok and win.rows["SHO"].row.get_sensitive()
                  and not_confirmed(a, "C5d A", got),
                  f"E9b-6/7: not read back, then read again: {gone_ok} {label()} {got}")

            # E9b-8. In its slot, applied but read back otherwise: not
            # confirmed then; read again as stored later: still not
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            h = preset("C5d H", {"FF": ff, "SHO": sho})
            faults(o={"SHO": next(v for v in (40, 50, 60, 70, 90) if v != sho)})
            try:
                got = apply(h)
            finally:
                faults()
            ok = (win.active_preset == h and win.preset_state == "unconfirmed"
                  and win._confirmed_here is None and not win._preset_unwritten)
            got = away_and_back()
            check(ok and on_file("FF") == ff and on_file("SHO") == sho
                  and win._slot_presets.get(key) == h and not_confirmed(h, "C5d H", got),
                  f"E9b-8: in the slot, never confirmed: {ok} {label()} {got}")

            # E9b-9. Saved there (the settings shown): in the slot, not confirmed
            s = reserve("C5d S")
            write_own(s, lambda: save_into(win, s, "C5d S"))
            ok = win.preset_state == "saved" and win._confirmed_here is None
            got = away_and_back()
            check(ok and win._slot_presets.get(key) == s and not_confirmed(s, "C5d S", got),
                  f"E9b-9: saved: {ok} {label()} {got}")

            # E9b-9b. Saved as applied (E6-B, E6-B1): F holds every setting,
            # one of them not supported here (SHO, not read), and is applied
            # as confirmed, with limits, in the first slot (checked there).
            # Saved unchanged: it stays so, SHO in its file. Saved into from
            # the second slot, the same values: there it is only saved,
            # nothing of the first slot's confirmation goes over to it, and
            # the first slot keeps that for coming back. Saved with a
            # change, then as applied again: confirmed no more, nothing
            # confirmed again, also not back in the slot. Saving reads,
            # writes, applies, tells and shows nothing.
            def quiet(got):
                return not any(of(got, kind) for kind in (
                    "read", "write", "finish", "notify", "display", "display write"))

            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            incomplete_status = "Some tuning values or the slot could not be read reliably"
            original_slot = on_file("SLOT")
            mark = drv.mark()
            set_file("SLOT", "0")    # numeric 0 is invalid, distinct from "auto"
            try:
                win._load_from_device()
                incomplete_slot = (win.device_values["SLOT"] is None
                                   and win.status_label.get_label() == incomplete_status)
                win._update_pending_bar()
                check(incomplete_slot and win.status_label.get_label() == incomplete_status
                      and since(mark) == [] and not win.pending and not win._live_timer,
                      f"E9b-9b: invalid slot on refresh: {win.status_label.get_label()}")
            finally:
                set_file("SLOT", original_slot)
                win._load_from_device()
            check(win.status_label.get_label() == "In sync with the driver"
                  and since(mark) == [],
                  f"E9b-9b: full refresh: {win.status_label.get_label()}")
            # E9b-9c (D2a, (2)): SHO not read (EIO) on a full read: its tile
            # can't be used, no baseline, the status incomplete; a preset
            # holding it is applied without it, not confirmed (E1): neither
            # applied with limits nor confirmed for the slot; SHO not written
            faults(u=["SHO"])
            try:
                win._load_from_device()             # SHO not read now
                incomplete_value = win.status_label.get_label() == incomplete_status
                win._update_pending_bar()
                check(incomplete_value and win.status_label.get_label() == incomplete_status
                      and win.device_values["SHO"] is None and since(mark) == []
                      and win.value_states["SHO"] == ("unobserved", "read error")
                      and not win.rows["SHO"].row.get_sensitive()
                      and win.rows["SHO"].baseline is None
                      and not win.pending and not win._live_timer,
                      f"E9b-9c: unread value on refresh: {win.status_label.get_label()}")
                take()
                ff_c = unlike("FF", 41, 42, 43, 44, 45)
                c = preset("C5d U9c", {"FF": ff_c, "SHO": sho})
                got = apply(c)
                fin = of(got, "finish")
                ok = (win.active_preset == c and win.preset_state == "unconfirmed"
                      and win._confirmed_here is None and key not in win._slot_confirmed
                      and of(got, "write") == [({path("FF"): ff_c},)]
                      and len(fin) == 1 and fin[0][0].unobserved == ("SHO",)
                      and fin[0][1].outcome == "unconfirmed"
                      and fin[0][1].limited is False
                      and on_file("FF") == ff_c and since(mark)[-1:]
                      == [(dev.name, "FF", str(ff_c))]
                      and "SHO" not in [w[1] for w in since(mark)]
                      and of(got, "notify")[-1][0] == (
                          "Preset “C5d U9c” is not confirmed by the driver's "
                          "readback. Details: not read from the driver, not "
                          "written: SHO."))
                check(ok, f"E9b-9c: not read, applied without it: {ok} "
                          f"{win.preset_state} {got}")
            finally:
                faults()
            may_write(c)
            win._delete_presets([c])
            gone(c)
            # E9b-9b (D2a, (1)): SHO's file read as not there (ENOENT) on a
            # full read, the folder the same before and after, the slot
            # ready: not provided by the driver here. Its tile can't be
            # used, no baseline; nothing else is unsure, so in sync
            mark = drv.mark()
            faults(m=["SHO"])
            try:
                win._load_from_device()             # SHO not provided now
                win._update_pending_bar()
                check(win.status_label.get_label() == "In sync with the driver"
                      and win.device_values["SHO"] is None and since(mark) == []
                      and win.value_states["SHO"] == ("not provided", None)
                      and not win.rows["SHO"].row.get_sensitive()
                      and win.rows["SHO"].baseline is None
                      and not win.pending and not win._live_timer,
                      f"E9b-9b: not provided on refresh: {win.status_label.get_label()}")
                take()
                full = dict(win._collect_values(), FF=ff, SHO=sho)
                f = preset("C5d F", full)
                got = apply(f)
                here = win._confirmed_here
                ok = (not win.rows["SHO"].row.get_sensitive()
                      and win.preset_state == "limited" and win.active_values == full
                      and here is not None and here.path == f and here.slot_key == key
                      and here.state == "limited" and "SHO" not in here.applied
                      and here.ignored == frozenset() and dict(here.values) == full)
                write_own(f, lambda: save_into(win, f, "C5d F"))
                saved = take()
                ok_saved = (quiet(saved) and win.preset_state == "limited"
                            and win._confirmed_here is here and win.active_values == full
                            and config.read_preset(f)[1] == full
                            and tray().get("C5d F (driver values match with limits)") is True)
                check(ok and ok_saved, f"E9b-9b: saved as applied: {ok} {ok_saved} "
                                       f"{win.preset_state} {got} {saved}")
                to_slot(second)
                away = take()
                there = win._slot_confirmed.get(key)
                write_own(f, lambda: save_into(win, f, "C5d F"))
                into = take()
                ok = (there is here and reloads_only(away, 1) and quiet(into)
                      and win.active_preset == f and win.preset_state == "saved"
                      and win._confirmed_here is None
                      and win._slot_confirmed.get(key) is here
                      and (win.tuning_mode.advanced, second) not in win._slot_confirmed
                      and config.read_preset(f)[1] == full
                      and tray().get("C5d F") is False)
                to_slot(first)
                back = take()
                check(ok and confirmed(f, "C5d F", back, "limited", n=1),
                      f"E9b-9b: kept for its slot, saved into from another: {ok} "
                      f"{win.preset_state} {label()} {away} {into} {back}")
                win.rows["FF"].set(unlike("FF", 41, 42, 43, 44, 45))     # shown only
                write_own(f, lambda: save_into(win, f, "C5d F"))
                changed = (win.preset_state == "saved" and win._confirmed_here is None
                           and config.read_preset(f)[1].get("SHO") == sho)
                win.rows["FF"].set(ff)
                write_own(f, lambda: save_into(win, f, "C5d F"))
                again = (win.preset_state == "saved" and win._confirmed_here is None
                         and key not in win._slot_confirmed
                         and config.read_preset(f)[1] == full)
                saved = take()
                got = away_and_back()
                check(changed and again and quiet(saved) and not_confirmed(f, "C5d F", got),
                      f"E9b-9b: saved changed, then as applied: {changed} {again} "
                      f"{win.preset_state} {label()} {saved} {got}")
            finally:
                faults()
            may_write(f)
            win._delete_presets([f])                # out of both slots, into the bin
            gone(f)
            win._load_from_device()                 # SHO read again
            take()

            # E9b-10./11. Another preset waiting for Apply, never written:
            # thrown away by switching slots, or by Discard; the slot keeps A,
            # not confirmed any more
            for case in ("10 switched away", "11 discarded"):
                ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
                a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
                p = preset("C5d P", {"FF": unlike("FF", 41, 42, 43, 44, 45)})
                got = apply(p, writable=False)
                ok = win.preset_state == "pending" and win._confirmed_here is None
                if case.startswith("11"):
                    win._undo_all()
                    ok = ok and not win.pending
                got = away_and_back()
                win.writable = True
                check(ok and win._slot_presets.get(key) == a
                      and not_confirmed(a, "C5d A", got),
                      f"E9b-{case}: {ok} {win._slot_presets} {label()} {got}")

            # E9b-12.-14. A confirmed in its slot, then B (none of A's
            # settings) waiting, Apply: failed, partly (its last write
            # fails), not read back. B shown, not confirmed (C5-3); the slot
            # keeps A (R3), not confirmed any more; no tick for A. (15.,
            # results not certain: gone with write_tuning(), whose results
            # name each id)
            for case in ("12 failed", "13 partly", "14 not read back"):
                n = case.split()[0]
                ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
                a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
                b_values = {"FOR": unlike("FOR", 70, 80, 90, 110)}
                if n == "13":
                    b_values["DPR"] = unlike("DPR", 10, 20, 30, 40)
                b = preset("C5d B", b_values)
                got = apply(b, writable=False)
                ok = win.preset_state == "pending" and win._confirmed_here is None
                faults(**{"12": dict(f=[path("FOR")]), "13": dict(f=[path("DPR")]),
                          "14": dict(u=["FOR"])}[n])
                try:
                    got = click()
                finally:
                    faults()
                told = of(got, "finish")
                ok = (ok and len(told) == 1 and (told[0][1] is None
                                                 or told[0][1].outcome != APPLIED)
                      and win.active_preset == b and win.preset_state == "unconfirmed"
                      and win._preset_unwritten and win._confirmed_here is None)
                got = away_and_back()
                check(ok and win._slot_presets.get(key) == a
                      and tray().get("C5d A") is not True
                      and not_confirmed(a, "C5d A", got),
                      f"E9b-{case}: {ok} {told} {win._slot_presets} {label()} {got}")

            # E9b-16./17. A setting of it written by hand; or changed and
            # taken back before Apply (nothing written): not confirmed
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
            by_hand("FF", unlike("FF", 41, 42, 43, 44, 45))
            win.flush_live()
            ok = win._confirmed_here is None and on_file("FF") != ff
            got = away_and_back()
            check(ok and not_confirmed(a, "C5d A", got, " •"),
                  f"E9b-16: written by hand: {ok} {label()} {got}")
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
            win.writable = False
            try:
                by_hand("FF", unlike("FF", 41, 42, 43, 44, 45))
                by_hand("FF", win.device_values["FF"])      # taken back
                ok = win._confirmed_here is None and not win.pending
            finally:
                win.writable = True
            got = away_and_back()
            check(ok and on_file("FF") == ff and not_confirmed(a, "C5d A", got),
                  f"E9b-17: changed and taken back: {ok} {label()} {got}")

            # E9b-18. Changed on the fake wheelbase itself, seen by the
            # window's own watch, and back: not confirmed
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
            other_sho = unlike("SHO", 40, 50, 60, 70)
            set_file("SHO", other_sho)
            win._check_device()
            watch = take()
            seen = (win.rows["SHO"].get() == other_sho and win._confirmed_here is None
                    and not of(watch, "write"))
            set_file("SHO", sho)
            win._check_device()
            back_seen = win.rows["SHO"].get() == sho and win._confirmed_here is None
            got = away_and_back()
            check(seen and back_seen and not_confirmed(a, "C5d A", got),
                  f"E9b-18: on the wheelbase: {seen} {back_seen} {label()} {got}")

            # E9b-19. Another setting written by hand: still confirmed. (20.,
            # written with results not certain: gone, see 15.)
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
            take()
            by_hand("FOR", unlike("FOR", 70, 80, 90, 110))
            win.flush_live()
            written = of(take(), "write")
            ok = (win._confirmed_here is not None and len(written) == 1
                  and list(written[0][0]) == [path("FOR")])
            got = away_and_back()
            check(ok and confirmed(a, "C5d A", got),
                  f"E9b-19: another setting: {ok} {written} {label()} {got}")

            # E9b-21./22. Its file changed meanwhile (other values; another
            # entry left out): not confirmed
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
            to_slot(second)
            changed = {"FF": ff, "SHO": unlike("SHO", 40, 50, 60, 70)}
            write_own(a, lambda: config.write_preset(a, "C5d A", changed))
            to_slot(first)
            got = take()
            check(win.active_values == changed
                  and not_confirmed(a, "C5d A", got, " •"),
                  f"E9b-21: other values in its file: {win.active_values} {label()} {got}")
            a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
            to_slot(second)
            write_own(a, lambda: config.write_preset(
                a, "C5d A", {"FF": ff, "SHO": sho, "XYZ": 1}))
            parts = win._read_preset_parts(a)
            to_slot(first)
            got = take()
            check(parts[1:] == ({"FF": ff, "SHO": sho}, ("XYZ",))
                  and not_confirmed(a, "C5d A", got),
                  f"E9b-22: another entry left out: {parts} {label()} {got}")
            write_own(a, lambda: config.write_preset(a, "C5d A", {"FF": ff, "SHO": sho}))

            # E9b-23./24. Overwritten here with other values while in another
            # slot: not confirmed for its slot any more, also once its
            # values are back
            a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
            to_slot(second)
            away = take()
            kept_there = win._slot_confirmed.get(key) is not None
            write_own(a, lambda: win._write_imported(
                a, "C5d A", {"FF": ff, "SHO": unlike("SHO", 40, 50, 60, 70)}))
            dropped = key not in win._slot_confirmed and win.active_preset is None
            write_own(a, lambda: win._write_imported(a, "C5d A", {"FF": ff, "SHO": sho}))
            take()
            to_slot(first)
            got = take()
            check(reloads_only(away, 1) and kept_there and dropped
                  and not_confirmed(a, "C5d A", got, n=1),
                  f"E9b-23/24: overwritten, then back: {kept_there} {dropped} "
                  f"{label()} {away} {got}")

            # E9b-25. Renamed, away and here: still confirmed, under its new name
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            r = confirmed_in_first("C5d R", {"FF": ff, "SHO": sho})
            to_slot(second)
            away = take()
            new = reserve("C5d R New")
            may_write(r)
            write_own(new, lambda: win._rename_preset(r, "C5d R", "C5d R New"))
            gone(r)
            moved = (win._slot_confirmed.get(key) is not None
                     and win._slot_confirmed[key].path == new)
            take()
            to_slot(first)
            got = take()
            ok = reloads_only(away, 1) and moved and confirmed(new, "C5d R New", got, n=1)
            again = reserve("C5d R2")
            may_write(new)
            write_own(again, lambda: win._rename_preset(new, "C5d R New", "C5d R2"))
            gone(new)
            ok = (ok and win._confirmed_here is not None
                  and win._confirmed_here.path == again)
            got = away_and_back()
            check(ok and confirmed(again, "C5d R2", got),
                  f"E9b-25: renamed: {moved} {ok} {label()} {away} {got}")

            # E9b-25b. (U-001) Renamed after another program changed its
            # file: only a field besides its values, still confirmed under
            # its new name; an entry left out added, or another value, not
            # confirmed any more, here or for its slot, nor applied; not
            # again once back. The preset of the other slot stays as it is.
            # Nothing read, written or shown on the wheelbase for renaming.
            def u2_edit(p, change):
                data = json.loads(p.read_text(encoding="utf-8"))
                change(data)
                write_own(p, lambda: p.write_text(json.dumps(data, indent=2),
                                                  encoding="utf-8"))

            def u2_rename(p, old_name, new_name):
                new_p = reserve(new_name)
                may_write(p)
                write_own(new_p, lambda: win._rename_preset(p, old_name, new_name))
                gone(p)
                return new_p

            def u2_untouched(got):
                return (not of(got, "write") and not of(got, "read")
                        and not of(got, "display") and not of(got, "display write"))

            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            r = confirmed_in_first("C5d M", {"FF": ff, "SHO": sho})
            u2_edit(r, lambda d: d.update(note="a field of another version"))
            take()
            new = u2_rename(r, "C5d M", "C5d M2")
            got = take()
            ok = (win._confirmed_here is not None and win._confirmed_here.path == new
                  and win.preset_state == "applied" and tray().get("C5d M2 (driver values match)") is True
                  and u2_untouched(got))
            got = away_and_back()
            check(ok and confirmed(new, "C5d M2", got),
                  f"E9b-25b: another field only: {ok} {label()} {got}")
            for u2_name, u2_case, u2_change in (
                    ("C5d X", "an entry left out", lambda d: d["values"].update(XYZ=7)),
                    ("C5d V", "another value", lambda d: d["values"].update(
                        FF=unlike("FF", 41, 42, 43, 44, 45)))):
                ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
                r = confirmed_in_first(u2_name, {"FF": ff, "SHO": sho})
                u2_edit(r, u2_change)
                take()
                new = u2_rename(r, u2_name, u2_name + " 2")
                got = take()
                ok = (win.active_preset == new and win._confirmed_here is None
                      and key not in win._slot_confirmed and win.preset_adjusted == {}
                      and win.preset_state == "saved"
                      and tray().get(u2_name + " 2") is False and u2_untouched(got))
                got = away_and_back()
                check(ok and not_confirmed(new, u2_name + " 2", got,
                                           mark="" if u2_name == "C5d X" else " •"),
                      f"E9b-25c: {u2_case}, renamed: not confirmed {ok} {label()} "
                      f"{win.preset_state} {got}")
            # Confirmed for the first slot while in the second: its file
            # changed (an entry left out added), renamed there: that
            # confirmation goes, the preset of the second slot stays
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            r = confirmed_in_first("C5d H", {"FF": ff, "SHO": sho})
            to_slot(second)
            take()
            u2_there = (win.active_preset, win.preset_state, dict(win.preset_adjusted),
                        win._confirmed_here)
            u2_kept = win._slot_confirmed.get(key) is not None
            u2_edit(r, lambda d: d["values"].update(XYZ=7))
            new = u2_rename(r, "C5d H", "C5d H2")
            got = take()
            check(u2_kept and key not in win._slot_confirmed
                  and (win.active_preset, win.preset_state, dict(win.preset_adjusted),
                       win._confirmed_here) == u2_there
                  and win._slot_presets.get(key) == new and u2_untouched(got),
                  f"E9b-25d: confirmed for another slot, file changed, renamed: "
                  f"{u2_kept} {win._slot_confirmed} {got}")
            to_slot(first)
            got = take()
            check(not_confirmed(new, "C5d H2", got, n=1),
                  f"E9b-25d: back: not confirmed again {label()} {got}")

            # E9b-26. Deleted (into the test's bin) while in another slot
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            d = confirmed_in_first("C5d D", {"FF": ff, "SHO": sho})
            to_slot(second)
            may_write(d)
            win._delete_presets([d])
            gone(d)
            ok = key not in win._slot_confirmed and d not in win._slot_presets.values()
            take()
            to_slot(first)
            got = take()
            check(ok and win.active_preset is None and win._confirmed_here is None
                  and reloads_only(got, 1),
                  f"E9b-26: deleted: {ok} {win.active_preset} {got}")

            # E9b-27. Taken out of its slot by hand
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
            win._remove_preset_from_slot()
            ok = (win.active_preset is None and win._confirmed_here is None
                  and key not in win._slot_presets)
            got = away_and_back()
            check(ok and win.active_preset is None and win._confirmed_here is None
                  and key not in win._slot_confirmed and reloads_only(got),
                  f"E9b-27: removed from the slot: {ok} {win.active_preset} {got}")

            # E9b-29./30. The wheelbase gone (from another slot), and back
            # under the same path; then gone and back from its own slot
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
            to_slot(second)
            kept_there = win._slot_confirmed.get(key) is not None
            device.SYSFS_GLOB = none_glob
            win._detect_device()
            gone_ok = (win.device_path is None and win._slot_confirmed == {}
                       and win._confirmed_here is None)
            plug(fake_glob)
            back_ok = (win.device_path == str(dev) and win._slot_confirmed == {}
                       and win._confirmed_here is None)
            take()
            to_slot(first)
            got = take()
            check(kept_there and gone_ok and back_ok and win.active_preset is None
                  and win._slot_confirmed == {} and reloads_only(got, 1),
                  f"E9b-29: gone from another slot: {kept_there} {gone_ok} {back_ok} "
                  f"{win.active_preset} {got}")
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
            device.SYSFS_GLOB = none_glob
            win._detect_device()
            plug(fake_glob)
            ok = (win.device_path == str(dev) and win.active_preset == a
                  and win.preset_state == "unconfirmed" and win._confirmed_here is None
                  and win._slot_confirmed == {})
            got = away_and_back()
            check(ok and win.active_preset is None and win._slot_confirmed == {}
                  and reloads_only(got),
                  f"E9b-30: connected again: {ok} {win.active_preset} {got}")

            # E9b-31. The tuning menu seen to change (the window's own poll
            # of it, the event a stand-in): none confirmed any more
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
            to_slot(second)
            kept_there = win._slot_confirmed.get(key) is not None
            events_left = [real_mode.CHANGED]
            real_mode.poll = lambda: events_left.pop() if events_left else None
            take()
            try:
                changed = win._check_tuning_mode()
            finally:
                del real_mode.poll
            seen = take()
            ok = (changed and win._slot_confirmed == {} and win._confirmed_here is None
                  and not of(seen, "write"))
            take()
            to_slot(first)
            got = take()
            check(kept_there and ok and win.active_preset == a
                  and win.preset_state == "unconfirmed" and win._confirmed_here is None
                  and reloads_only(got, 1),
                  f"E9b-31: tuning menu changed: {kept_there} {ok} {label()} {got}")

            # E9b-32. Another language: still confirmed, here and back
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
            here = win._confirmed_here
            win.relocalize()
            take()
            ok = (win._confirmed_here is here and win.preset_state == "applied"
                  and win.active_preset == a)
            got = away_and_back()
            check(ok and confirmed(a, "C5d A", got),
                  f"E9b-32: language: {ok} {label()} {got}")

            # E9b-33. Either deviation or a missing value invalidates the
            # slot proof. A later matching observation cannot revive it.
            for case in ("otherwise", "not read"):
                ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
                a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
                if case == "otherwise":
                    set_file("SHO", unlike("SHO", 40, 50, 60, 70))
                    win._load_from_device()
                    set_file("SHO", sho)
                else:
                    faults(u=["SHO"])
                    try:
                        win._load_from_device()
                    finally:
                        faults()
                ok = (win._confirmed_here is None and win.active_preset == a
                      and win.preset_state == "unconfirmed")
                win._load_from_device()                 # read as then again
                ok = ok and win._confirmed_here is None
                if case == "not read":
                    ok = (ok and win._preset_slot == key and win.active_preset == a
                          and win.value_states.get("SHO") == ("observed", None)
                          and win.device_values.get("SHO") == sho
                          and win.preset_state == "unconfirmed")
                got = away_and_back()
                check(ok and not_confirmed(a, "C5d A", got),
                      f"E9b-33 ({case}): same slot read again: {ok} {label()} {got}")

            # E9b-34. Applied while a slot switch is held (written, the new
            # slot not read back yet): refused, nothing written, shown or
            # kept; the slot shown stays the one read (no optimistic SLOT);
            # once reported and followed, nothing of it is applied later.
            # A preset of its own: C5d A, left by E9b-33, is the active one
            # and in the first slot; this one is neither, nor confirmed
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            a = preset("C5d Held", {"FF": ff, "SHO": sho})
            before = (win.active_preset, win.preset_state)
            slots_before = dict(win._slot_presets)
            ready = (before[0] is not None and before[0] != a
                     and a not in slots_before.values()
                     and all(i.path != a for i in win._slot_confirmed.values()))
            slot_menu = list(win._slot_list)
            take()
            mark = drv.mark()
            win.slot_dropdown.set_selected(slot_menu.index(second))
            held = (win.tuning_guard.busy and win.device_values["SLOT"] == first
                    and drv.writes[mark:] == [(dev.name, "SLOT", str(second))]
                    and on_file("SLOT") == first
                    and slot_menu[win.slot_dropdown.get_selected()] == first)
            got = apply(a)
            refused = (not of(got, "write") and not of(got, "finish")
                       and not of(got, "display")
                       and not of(got, "notify") and win.tuning_status.get_visible()
                       and not win.apply_preset_action.get_enabled()
                       and (win.active_preset, win.preset_state) == before
                       and dict(win._slot_presets) == slots_before
                       and drv.writes[mark:] == [(dev.name, "SLOT", str(second))])
            wb_report(SLOT=second)
            win._follow_switch()
            followed = (not win.tuning_guard.busy and win.device_values["SLOT"] == second
                        and not of(take(), "write"))
            to_slot(first)
            got = take()
            check(ready and held and refused and followed
                  and win._slot_presets.get(key) != a
                  and a not in win._slot_presets.values()
                  and all(i.path != a for i in win._slot_confirmed.values())
                  and win.active_preset != a and win.active_preset == before[0]
                  and not of(got, "write")
                  and drv.writes[mark:] == [(dev.name, "SLOT", str(second))],
                  f"E9b-34: while a switch is held: {ready} {held} {refused} "
                  f"{followed} {label()} {got}")

            # E9b-36. A confirmed in its slot, then B (none of A's settings)
            # applied right away, its facts not fitting (the model a
            # stand-in): what was written stays, B isn't told; A stays, not
            # confirmed any more (by _finish_preset() itself, nothing of A
            # touched before); the slot keeps A, B nothing; Undo as before
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
            fo = unlike("FOR", 70, 80, 90, 110)
            b = preset("C5d B", {"FOR": fo})
            base = undo_to()
            ready = (presets_module.PresetApply is kept["model"]
                     and kept["model"].__name__ == "PresetApply"
                     and win._confirmed_here is not None and win._confirmed_here.path == a
                     and on_file("FOR") != fo)

            def no_model(**_facts):
                raise ValueError("facts that don't fit (test)")

            presets_module.PresetApply = no_model
            try:
                got = apply(b)
            finally:
                presets_module.PresetApply = kept["model"]
            ok = (ready and presets_module.PresetApply is kept["model"]
                  and [list(w.items()) for (w,) in of(got, "write")]
                  == [[(path("FOR"), fo)]]
                  and [e[0] for e in of(got, "read")] == ["FOR"]
                  and of(got, "finish") == [(None, None, True)]
                  and of(got, "notify") == [(
                      "Preset “C5d B”: what became of it could not be told for "
                      "certain.", i18n._("Report…"))]
                  and not of(got, "desktop") and not of(got, "display")
                  and not of(got, "display write") and on_file("FOR") == fo
                  and win.active_preset == a and win.preset_state == "unconfirmed"
                  and win._confirmed_here is None
                  and win._slot_presets.get(key) == a and key not in win._slot_confirmed
                  and all(i.path != b for i in win._slot_confirmed.values())
                  and undo_to() == base and not win.pending and not win._live_timer
                  and win._pending_preset is None)
            got = away_and_back()
            check(ok and win._slot_presets.get(key) == a
                  and tray().get("C5d A") is not True
                  and not_confirmed(a, "C5d A", got),
                  f"E9b-36: B can't be told: {ready} {ok} {win._slot_presets} "
                  f"{label()} {got}")

            # E9b-37. Switching the slot in the slot menu (the window's own
            # handler), the write failed (the driver changed nothing it
            # shows, but it may have asked the wheelbase all the same): held,
            # the switch told failed, no preset kept or told as confirmed in
            # any slot, the presets of the slots kept, nothing read again; B
            # applied then: refused (nothing written, never later); the slot
            # read as not readable: still held, not known; the wheelbase
            # reports the slot after all: let go, read anew, known again,
            # nothing confirmed before back, also where the values fit; then
            # confirmed again, as before
            key2 = (win.tuning_mode.advanced, second)
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            a = confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})
            fo = unlike("FOR", 70, 80, 90, 110)
            to_slot(second)
            c = preset("C5d C", {"FOR": fo})
            got = apply(c)
            c_ok = (win._confirmed_here is not None and win._confirmed_here.path == c
                    and win._confirmed_here.slot_key == key2)
            take()
            to_slot(first)
            take()
            slot_menu = list(win._slot_list)
            ready = (c_ok and win._confirmed_here is not None
                     and win._confirmed_here.path == a
                     and win._slot_confirmed.get(key2) is not None
                     and win._slot_confirmed[key2].path == c
                     and win._slot_presets.get(key) == a
                     and win._slot_presets.get(key2) == c
                     and not win._slot_unsure and not win.pending and not win._live_timer
                     and on_file("SLOT") == first == win.device_values["SLOT"]
                     and second in slot_menu and 0 < second <= window_module.SLOTS
                     and slot_menu[win.slot_dropdown.get_selected()] == first)
            slot_presets = dict(win._slot_presets)

            take()
            mark = drv.mark()
            drv.fail["SLOT"] = errno.EIO
            try:
                win.slot_dropdown.set_selected(slot_menu.index(second))
            finally:
                drv.fail.clear()
            got = take()
            failed_ok = (ready and [e[0] for e in got] == ["notify"]
                         and drv.writes[mark:] == [(dev.name, "SLOT", str(second))]
                         and of(got, "notify") == [(V5A_SLOT_HELD,
                                                    i18n._("Report…"))]
                         and win.tuning_guard.busy
                         and on_file("SLOT") == first
                         and win.device_values["SLOT"] == first
                         and win._preset_slot == key
                         and slot_menu[win.slot_dropdown.get_selected()] == first
                         and win._slot_unsure and win._confirmed_here is None
                         and win._slot_confirmed == {}
                         and win._slot_presets == slot_presets
                         and win.active_preset == a and not win.pending
                         and not win._live_timer)
            b_sho = unlike("SHO", 40, 50, 60, 70)
            b = preset("C5d B", {"SHO": b_sho})
            got = apply(b)
            b_ok = (failed_ok and not of(got, "write") and not of(got, "read")
                    and not of(got, "finish") and not of(got, "display")
                    and win.active_preset == a and win.tuning_guard.busy
                    and drv.writes[mark:] == [(dev.name, "SLOT", str(second))])
            # From here until it is let go, each release() the window asks
            # the guard for is noted: the guard's own, called as it is
            held_guard = win.tuning_guard
            held_change = held_guard.change
            real_release = held_guard.release
            release_calls = []          # (the switch held, folder, why)

            def noted_release(change, folder=None, *, sample=None):
                why = real_release(change, folder=folder, sample=sample)
                release_calls.append((change is held_change, folder, why))
                return why
            held_guard.release = noted_release
            try:
                # The slot not readable: still held, not known, nothing read
                set_file("SLOT", "unreadable")
                take()
                undo_held = undo_to()
                win._follow_switch()
                got = take()
                unread_ok = (win.tuning_guard.busy and win._slot_unsure
                             and win._confirmed_here is None and win._slot_confirmed == {}
                             and not of(got, "read") and not of(got, "write")
                             and not of(got, "display write"))
                # E9b-37a (R-c). The same state not read as valid, read again:
                # not read anew, release() not asked, nothing written, the
                # switch held as it was; another state read later is
                # followed all the same (E9b-37b)
                r_tried = win.tuning_switch.tried
                held_values = (dict(win.device_values), win._slot_unsure,
                               win._preset_slot, win.active_preset, win.preset_state,
                               {a: r.get() for a, r in win.rows.items()})
                win._follow_switch()
                got = take()
                check(unread_ok and release_calls == [] and held_guard.busy
                      and held_guard.change is held_change
                      and win.tuning_switch.tried == r_tried
                      and held_values == (dict(win.device_values), win._slot_unsure,
                                          win._preset_slot, win.active_preset,
                                          win.preset_state,
                                          {a: r.get() for a, r in win.rows.items()})
                      and undo_to() == undo_held
                      and not of(got, "read") and not of(got, "write")
                      and not of(got, "notify") and not of(got, "display write")
                      and drv.writes[mark:] == [(dev.name, "SLOT", str(second))],
                      f"E9b-37a: the same state not valid, read again: {unread_ok} "
                      f"{release_calls} {held_guard.busy} {got}")
                # E9b-37b (R-b). Back to the state the switch started from
                # (its slot, the tuning menu as it was): read anew as usual,
                # but no new state: release() refused, still held, nothing
                # written
                set_file("SLOT", first)
                win._follow_switch()
                got = take()
                check(release_calls == [(True, str(dev), device.REFUSED_UNCHANGED)]
                      and held_guard.busy and held_guard.change is held_change
                      and win.device_values["SLOT"] == first
                      and reloads_only(got, 1)
                      and drv.writes[mark:] == [(dev.name, "SLOT", str(second))],
                      f"E9b-37b: back as it started: {release_calls} "
                      f"{held_guard.busy} {got}")
                # E9b-37c (R-a). The tuning menu not read as valid: not read
                # anew (no new Undo base), release() not asked, still held,
                # not known, nothing written
                menu_text = (dev / "advanced_mode").read_text()
                undo_held = undo_to()
                wb_report(advanced_mode="unreadable")
                win._follow_switch()
                got = take()
                check(len(release_calls) == 1 and held_guard.busy
                      and held_guard.change is held_change and win._slot_unsure
                      and win.tuning_mode.current is None
                      and not win.mode_switch.get_sensitive()
                      and undo_to() == undo_held
                      and not of(got, "read") and not of(got, "write")
                      and not of(got, "notify") and not of(got, "display write")
                      and drv.writes[mark:] == [(dev.name, "SLOT", str(second))],
                      f"E9b-37c: the tuning menu not valid: {release_calls} "
                      f"{held_guard.busy} {win._slot_unsure} {got}")
                # The tuning menu as it was again, and the wheelbase reports
                # the second slot (it switched after all): read anew, then
                # let go; known, nothing confirmed before back, C's value
                # still on file
                wb_report(advanced_mode=menu_text.strip())
                menu_back = (dev / "advanced_mode").read_text() == menu_text
                wb_report(SLOT=second)
                win._follow_switch()
                got = take()
                known_ok = (not win.tuning_guard.busy and not win._slot_unsure
                            and win.device_values["SLOT"] == second
                            and win._preset_slot == key2 and on_file("FOR") == fo
                            and win.active_preset == c and win.preset_state == "unconfirmed"
                            and win._confirmed_here is None and win._slot_confirmed == {}
                            and label() == "C5d C ?"
                            and tray().get("C5d C (not confirmed)") is False
                            and reloads_only(got, 1)
                            and drv.writes[mark:] == [(dev.name, "SLOT", str(second))])
            finally:
                vars(held_guard).pop("release", None)
            check(menu_back and "release" not in vars(held_guard)
                  and release_calls == [(True, str(dev), device.REFUSED_UNCHANGED),
                                        (True, str(dev), None)],
                  f"E9b-37: let go once a new state was read: {menu_back} "
                  f"{release_calls}")
            to_slot(first)
            got = take()
            first_ok = (not win._slot_unsure and win._confirmed_here is None
                        and win._slot_confirmed == {}
                        and win.preset_state == "unconfirmed"
                        and True not in tray().values() and reloads_only(got, 1))
            check(ready and failed_ok and b_ok and unread_ok and known_ok and first_ok,
                  f"E9b-37: the slot write failed: {ready} {failed_ok} {b_ok} "
                  f"{unread_ok} {known_ok} {first_ok} {win._slot_presets} {label()} {got}")
            ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
            confirmed_in_first("C5d A", {"FF": ff, "SHO": sho})    # checked there

            # E9b-38. The same preset Q in both slots: in the second written,
            # not confirmed (FF read back otherwise); in the first applied
            # with limits (SEN: 1200 in its file, the tile cut to 1080, the
            # wheelbase at 900 before), confirmed. To the second: Q there,
            # not confirmed, as stored, without the reference of the first;
            # back: confirmed, limited, its reference again. Then Q not
            # confirmed in the first (its reference there), its file
            # changed: to the second, as stored now, no reference either
            def fresh_limits():
                set_file("SEN", 900)
                set_file("FF", unlike("FF", 41, 42, 43, 44, 45))
                win._load_from_device()
                win.rows["SEN"].set_upper(1080, True)
                take()
                return (win.rows["SEN"].get() == 900
                        and int(win.rows["SEN"].adj.get_upper()) == 1080
                        and sharing.clean_values({"SEN": 1200}) == {"SEN": 1200})

            to_slot(second)
            ready = fresh_limits()
            ff = unlike("FF", 41, 42, 43, 44, 45)
            other_ff = next(v for v in (41, 42, 43, 44, 45, 46) if v != ff)
            q = preset("C5d Q", {"SEN": 1200, "FF": ff})
            faults(o={"FF": other_ff})
            try:
                got = apply(q)
            finally:
                faults()
            ready = (ready and win.active_preset == q and win.preset_state == "unconfirmed"
                     and win._confirmed_here is None
                     and win.preset_adjusted.get("SEN") == (1200, 1080)
                     and on_file("SEN") == 1080 and on_file("FF") == ff)
            to_slot(first)
            assigned = win._slot_presets.get(key2) == q
            limits_ok = fresh_limits()
            ready = ready and assigned and limits_ok
            got = apply(q)
            here = win._confirmed_here
            ready = (ready and win.preset_state == "limited"
                     and win.preset_adjusted == {"SEN": (1200, 1080)}
                     and here is not None and here.path == q and here.slot_key == key
                     and here.state == "limited"
                     and dict(here.adjusted) == {"SEN": (1200, 1080)}
                     and [list(w.items()) for (w,) in of(got, "write")]
                     == [[(path("SEN"), 1080), (path("FF"), ff)]])
            take()
            to_slot(second)
            there = take()
            there_ok = (win.active_preset == q and win.preset_state == "unconfirmed"
                        and win.preset_adjusted == {}
                        and win.active_values == {"SEN": 1200, "FF": ff}
                        and win._confirmed_here is None
                        and win._slot_confirmed.get(key) is here
                        and key2 not in win._slot_confirmed
                        and label() == "C5d Q ? •"
                        and tray().get("C5d Q (not confirmed)") is False
                        and undo_to() == {a_: r.get() for a_, r in win.rows.items()}
                        and reloads_only(there, 1))
            to_slot(first)
            back = take()
            check(ready and there_ok and win._confirmed_here is here
                  and confirmed(q, "C5d Q", there + back, "limited", {"SEN": (1200, 1080)}),
                  f"E9b-38: the same preset in two slots: {ready} {there_ok} "
                  f"{win.preset_state} {win.preset_adjusted} {label()} {there} {back}")
            ready = fresh_limits()
            other_ff = next(v for v in (41, 42, 43, 44, 45, 46) if v != ff)
            faults(o={"FF": other_ff})
            try:
                apply(q)
            finally:
                faults()
            ready = (ready and win.active_preset == q and win.preset_state == "unconfirmed"
                     and win._confirmed_here is None
                     and win.preset_adjusted.get("SEN") == (1200, 1080))
            new_ff = next(v for v in (41, 42, 43, 44, 45, 46) if v != ff)
            write_own(q, lambda: config.write_preset(q, "C5d Q", {"SEN": 1200, "FF": new_ff}))
            take()
            to_slot(second)
            got = take()
            check(ready and win.active_preset == q and win.preset_state == "unconfirmed"
                  and win.preset_adjusted == {}
                  and win.active_values == {"SEN": 1200, "FF": new_ff}
                  and win._confirmed_here is None
                  and key not in win._slot_confirmed and key2 not in win._slot_confirmed
                  and label() == "C5d Q ? •"
                  and tray().get("C5d Q (not confirmed)") is False
                  and reloads_only(got, 1),
                  f"E9b-38: not confirmed before, file changed: {ready} "
                  f"{win.preset_state} {win.preset_adjusted} {win.active_values} "
                  f"{label()} {got}")
            win.rows["SEN"].set_upper(*kept["upper"])       # the tile as before
            check(not display_writes, f"slot return: no display written: {display_writes}")

            # E9b-39: an explicit application can run its one display
            # follow-up after readback. Returning to any slot stays read-only.
            disp = window_module.display
            fake_display = os.path.join(root, "sysfs", "hid-device", "display")
            display_path = win._display_path()

            def fake_display_file(p):
                try:
                    links = os.lstat(p).st_nlink
                except (OSError, TypeError):
                    return False
                return (p == display_path and not os.path.islink(p)
                        and os.path.isfile(p) and links == 1
                        and os.path.realpath(p) == fake_display
                        and not os.path.islink(hid)
                        and os.path.realpath(hid) == os.path.dirname(fake_display))

            spare = [s for s in slot_menu if s not in (first, second)
                     and 0 < s <= window_module.SLOTS]
            texts_of = {"Alpha D2": "Alp", "Alpine D2": "Alp", "Bravo D2": "Bra",
                     "Charlie D2": "Cha", "Delta D2": "Del", "C5d Q": "C5d",
                     "kmxv": None, "kmxw": None}
            ready = (fake_display_file(display_path)
                     and win.capabilities.can_write(capabilities.DISPLAY)
                     and len(spare) >= 2 and not display_results
                     and all(disp.name_text(n) == t for n, t in texts_of.items())
                     and not config.get_setting("preset_on_display")
                     and not win._slot_unsure and not win.pending and not win._live_timer
                     and win._pending_preset is None and win._slot_presets.get(key2) == q
                     and win.device_values["SLOT"] == second)
            third, fourth = spare[:2] if len(spare) >= 2 else (None, None)
            check(ready, f"E9b-39: not run, not as expected: {display_path} {spare}")
            if ready:
                caps = win.capabilities
                display_writes.clear()

                def by_hand():
                    """888 written by hand (Show, as clicked)."""
                    win.display_entry.set_text("888")
                    take()
                    win._show_display_text()
                    got = take()
                    return (of(got, "display write") == [("888",)]
                            and of(got, "notify") == [(i18n._("Sent to the display: "
                                                              "{text}").format(text="888"),
                                                       None)]
                            and win._display_shown == "888")

                def arrive(slot, name, confirmed=False):
                    """Each slot transition does only the full reads."""
                    take()
                    to_slot(slot)
                    got = take()
                    info = win._confirmed_here
                    return (reloads_only(got, 1)
                            and (not confirmed or info is not None
                                 and win._active_name() == name)), got

                try:
                    to_slot(first)              # Q there, not confirmed
                    win.preset_display_row.set_active(True)
                    on = config.get_setting("preset_on_display") is True

                    # a/j. A verified application sends its name.
                    # Open another slot and return after a manual display write.
                    ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
                    a = preset("Alpha D2", {"FF": ff, "SHO": sho})
                    hand = by_hand()
                    got = apply(a)
                    applied = (win.preset_state == "applied"
                               and win._confirmed_here is not None
                               and win._confirmed_here.path == a
                               and of(got, "display") == [("Alpha D2", True)]
                               and of(got, "display write") == [("Alp",)]
                               and win._display_shown == "Alp")
                    hand2 = by_hand()
                    there, got_there = arrive(second, "C5d Q")
                    kept_888 = win._display_shown == "888"
                    back, got = arrive(first, "Alpha D2", True)
                    check(on and hand and hand2 and applied and there and kept_888 and back
                          and win.active_preset == a and win.preset_state == "applied"
                          and win._confirmed_here.path == a
                          and win._display_shown == "888"
                          and tray().get("Alpha D2 (driver values match)") is True,
                          f"E9b-39a/j: confirmed back, its name: {on} {hand} {hand2} {applied} "
                          f"{there} {kept_888} {back} {got_there} {got}")

                    # b. Another return preserves the display text.
                    there, _got = arrive(second, "C5d Q")
                    back, got = arrive(first, "Alpha D2", True)
                    check(there and back and win._display_shown == "888",
                          f"E9b-39b: shown already: {there} {back} {got}")

                    # e. K': a slot with a preset not confirmed (a name it
                    # can show), then one without preset: nothing written;
                    # K: a preset not confirmed in a slot, a name it can't
                    # show (written, FOR confirmed, DPR read back otherwise),
                    # then one without preset: nothing written either
                    k1, _g1 = arrive(second, "C5d Q")
                    k2, _g2 = arrive(fourth, None)
                    k3, _g3 = arrive(first, "Alpha D2", True)
                    kept_k = win._display_shown == "888"
                    to_slot(third)
                    v = preset("kmxv", {"FOR": unlike("FOR", 70, 80, 90, 110),
                                        "DPR": unlike("DPR", 10, 20, 30, 40)})
                    other_dpr = next(x for x in (10, 20, 30, 40, 50)
                                     if x != win._read_preset_parts(v)[1]["DPR"])
                    faults(o={"DPR": other_dpr})
                    try:
                        got = apply(v)
                    finally:
                        faults()
                    v_ok = (win.active_preset == v and win.preset_state == "unconfirmed"
                            and not of(got, "display") and not of(got, "display write"))
                    k4, _g4 = arrive(first, "Alpha D2", True)
                    k5, _g5 = arrive(third, "kmxv")
                    k6, _g6 = arrive(fourth, None)
                    check(k1 and k2 and k3 and kept_k and v_ok and k4 and k5 and k6
                          and win._display_shown == "888",
                          f"E9b-39e: K and K': nothing written: {k1} {k2} {k3} {kept_k} "
                          f"{v_ok} {k4} {k5} {k6} {win._display_shown!r}")
                    k7, _g7 = arrive(first, "Alpha D2", True)

                    # c. Pending never sends a name. The explicit Apply can
                    # send it once after the later readback.
                    b = preset("Bravo D2", {"SHO": unlike("SHO", 40, 50, 60, 70)})
                    got = apply(b, writable=False)
                    waiting = win.preset_state == "pending"
                    got = click()
                    clicked = (waiting and win.preset_state == "applied"
                               and win._confirmed_here is not None
                               and win._confirmed_here.path == b
                               and of(got, "display") == [("Bravo D2", True)]
                               and of(got, "display write") == [("Bra",)]
                               and win._display_shown == "Bra")
                    there, _got = arrive(second, "C5d Q")
                    back, got = arrive(first, "Bravo D2", True)
                    check(k7 and clicked and there and back and win._display_shown == "Bra",
                          f"E9b-39c: Apply later, then back: {k7} {clicked} {there} "
                          f"{back} {got}")

                    # d. With limits (SEN 1200, the tile cut to 1080, the
                    # wheelbase at 900 before): preserve the verified limited
                    # state and leave the manual display text alone.
                    set_file("SEN", 900)
                    set_file("FF", unlike("FF", 41, 42, 43, 44, 45))
                    win._load_from_device()
                    win.rows["SEN"].set_upper(1080, True)
                    ff = unlike("FF", 41, 42, 43, 44, 45)
                    c = preset("Charlie D2", {"SEN": 1200, "FF": ff})
                    got = apply(c)
                    limited = (win.preset_state == "limited"
                               and win.preset_adjusted == {"SEN": (1200, 1080)}
                               and win._confirmed_here is not None
                               and win._confirmed_here.state == "limited"
                               and of(got, "display write") == [("Cha",)])
                    there, _got = arrive(second, "C5d Q")
                    hand = by_hand()
                    back, got = arrive(first, "Charlie D2", True)
                    check(limited and there and hand and back
                          and win.preset_state == "limited"
                          and win.preset_adjusted == {"SEN": (1200, 1080)}
                          and label() == "Charlie D2 ≈" and win._display_shown == "888",
                          f"E9b-39d: limited, back: {limited} {there} {hand} {back} "
                          f"{win.preset_adjusted} {label()} {got}")

                    # g. Fail the display write during an explicit application.
                    # A passive return cannot retry it.
                    hand = by_hand()
                    display_results[:] = [disp.DENIED]
                    got = apply(c)
                    failed = (of(got, "display write") == [("Cha",)]
                              and not display_results and win._display_shown is None
                              and win.preset_state == "limited"
                              and win._confirmed_here is not None
                              and win._confirmed_here.path == c
                              and win.capabilities is caps)
                    there, _got = arrive(second, "C5d Q")
                    back, got2 = arrive(first, "Charlie D2", True)
                    check(hand and failed and there and back
                          and win._display_shown is None,
                          f"E9b-39g: display write failed once: {hand} {failed} "
                          f"{there} {back} {got} {got2}")
                    win.rows["SEN"].set_upper(*kept["upper"])       # the tile as before

                    # h. Explicitly apply a name the display cannot show,
                    # then preserve the manual display text on slot changes.
                    w = preset("kmxw", {"FF": unlike("FF", 41, 42, 43, 44, 45)})
                    got = apply(w)
                    cleared = (win.preset_state == "applied"
                               and of(got, "display write") == [(disp.CLEAR_TEXT,)]
                               and disp.CLEAR_TEXT == "   ")
                    there, _got = arrive(second, "C5d Q")
                    hand = by_hand()
                    back, got = arrive(first, "kmxw", True)
                    clear_ok = win._display_shown == "888"
                    there2, _got = arrive(second, "C5d Q")
                    back2, _got = arrive(first, "kmxw", True)
                    empty, _got = arrive(fourth, None)
                    back3, _got = arrive(first, "kmxw", True)
                    check(cleared and there and hand and back and clear_ok and there2
                          and back2 and empty and back3
                          and win._display_shown == "888",
                          f"E9b-39h: a name it can't show: {cleared} {there} {hand} "
                          f"{back} {clear_ok} {there2} {back2} {empty} {back3} {got}")

                    # f. The slot not known for certain (its write failed,
                    # S1): held, no preset confirmed back, nothing written
                    # for it; the display still works by hand (C18); a preset
                    # applied then is refused, its name not shown; the slot
                    # not read: the display not asked; reported: let go
                    hand = by_hand()
                    take()
                    mark = drv.mark()
                    drv.fail["SLOT"] = errno.EIO
                    try:
                        win.slot_dropdown.set_selected(slot_menu.index(second))
                    finally:
                        drv.fail.clear()
                    got = take()
                    unsure = (win.tuning_guard.busy and win._slot_unsure
                              and win._slot_confirmed == {}
                              and win._confirmed_here is None
                              and not of(got, "display") and not of(got, "display write")
                              and drv.writes[mark:] == [(dev.name, "SLOT", str(second))]
                              and on_file("SLOT") == first)
                    hand_held = by_hand()
                    d = preset("Delta D2", {"FOR": unlike("FOR", 70, 80, 90, 110)})
                    got = apply(d)
                    refused = (win.active_preset != d and not of(got, "write")
                               and not of(got, "finish") and not of(got, "display")
                               and not of(got, "display write")
                               and win._display_shown == "888")
                    set_file("SLOT", "unreadable")
                    take()
                    win._follow_switch()
                    got = take()
                    slot_unread = (win.tuning_guard.busy and win._slot_unsure
                                   and not of(got, "read") and not of(got, "display")
                                   and not of(got, "display write"))
                    wb_report(SLOT=second)
                    win._follow_switch()
                    take()
                    released = (not win.tuning_guard.busy and not win._slot_unsure
                                and win.device_values["SLOT"] == second)
                    back, got = arrive(first, "kmxw")
                    check(hand and unsure and hand_held and refused and slot_unread
                          and released and back and not win._slot_unsure
                          and win._confirmed_here is None
                          and win._display_shown == "888"
                          and drv.writes[mark:] == [(dev.name, "SLOT", str(second))],
                          f"E9b-39f: the slot not known: {hand} {unsure} {hand_held} "
                          f"{refused} {slot_unread} {released} {back} {got}")

                    # i. Two confirmed names with the same display text.
                    # The second application need not send identical text.
                    ff, sho = unlike("FF", 41, 42, 43, 44, 45), unlike("SHO", 40, 50, 60, 70)
                    a = preset("Alpha D2", {"FF": ff, "SHO": sho})
                    got = apply(a)
                    first_alp = of(got, "display write") == [("Alp",)]
                    to_slot(second)
                    alpine = preset("Alpine D2", {"FOR": unlike("FOR", 70, 80, 90, 110)})
                    got = apply(alpine)
                    same = (win.preset_state == "applied"
                            and of(got, "display") == [("Alpine D2", True)]
                            and not of(got, "display write"))
                    back, _got = arrive(first, "Alpha D2", True)
                    is_a = win.active_preset == a
                    there, _got = arrive(second, "Alpine D2", True)
                    check(first_alp and same and back and is_a and there
                          and win.active_preset == alpine and win.preset_state == "applied"
                          and win._display_shown == "Alp",
                          f"E9b-39i: the same text: {first_alp} {same} {back} {is_a} "
                          f"{there} {win.active_preset}")
                    check(all(p_ == display_path for p_, _t in display_writes),
                          f"E9b-39: the fake display only: {display_writes}")
                finally:
                    display_results.clear()
                    win.preset_display_row.set_active(False)
                    win.rows["SEN"].set_upper(*kept["upper"])
        finally:
            try:
                display_results.clear()
                if win.preset_display_row.get_active() != kept["display_ui"][0]:
                    win.preset_display_row.set_active(kept["display_ui"][0])
                win.display_entry.set_text(kept["display_ui"][1])
                win._display_text_sent = kept["display_ui"][2]
                faults()
                vars(real_mode).pop("poll", None)
                win.tuning_mode = real_mode
                presets_module.PresetApply = kept["model"]
                device.SYSFS_GLOB = fake_glob
                if win.device_path != str(dev):
                    win._detect_device()                # through the checked stand-ins
                win._cancel_pending()
                win.writable = kept["device"][1]
                win.rows["SEN"].set_upper(*kept["upper"])
                odd = not_fake()
                check(not odd and kept["files"] is not None,
                      f"slot return: not put back, no fake files: {odd}")
                if not odd:
                    for k, data in kept["files"].items():
                        if fake_file(path(k)):          # each checked again
                            (dev / k).write_bytes(data)
                        else:
                            check(False, f"slot return: not put back: {k}")
                win.device_values = dict(kept["device_values"])
                put_tile_states(win, kept["states"])
                for k, row in win.rows.items():
                    if row.get() != kept["shown"][k]:
                        row.set(kept["shown"][k])
                    row.set_baseline(kept["baselines"][k])
                for p_, ownership in owned.items():
                    if ownership == "made" and plain_there(p_):
                        p_.unlink()             # made by this step, nothing else
                    elif os.path.lexists(p_):
                        check(False, f"slot return: not removed, not known as "
                                     f"its own: {p_} ({ownership})")
                win._set_active_preset(*kept["active"])
                win._preset_unwritten = kept["unwritten"]
                win._pending_preset = kept["waiting"]
                win._preset_slot, win._slot_presets = kept["slot"][0], dict(kept["slot"][1])
                win._confirmed_here = kept["confirmed"][0]
                win._slot_confirmed = dict(kept["confirmed"][1])
                win._slot_unsure = kept["unsure"]
                win._display_shown = kept["display"][1]     # the stand-in only was written
                for attr, tick in zip(("_plug_tick", "_caps_tick"), kept["ticks"]):
                    if tick is None:
                        vars(win).pop(attr, None)
                    else:
                        setattr(win, attr, tick)
            finally:
                for name in reversed(put):
                    delattr(win, name)
                window_module.write_tuning = real_write
                window_module.display.write = real_display
                presets_module.PresetApply = kept["model"]
                vars(real_mode).pop("poll", None)
                win.tuning_mode = real_mode
        check(window_module.write_tuning is real_write
              and window_module.display.write is real_display
              and presets_module.PresetApply is kept["model"]
              and win.tuning_mode is real_mode and "poll" not in vars(real_mode)
              and all(getattr(getattr(win, n), "__func__", None) is getattr(TunerWindow, n)
                      for n in names),
              "slot return: every stand-in taken away again")
        after = state()
        check(after == kept and not win.pending and not win._live_timer,
              "slot return: left as found: " + ", ".join(
                  k for k in kept if after[k] != kept[k]))
    yield "slot return", slot_return

    def value_states():
        """D2a: what is known of each tuning value, read strictly, and what
        follows from it, through the window's own code. S-F9 (static
        derivation (F9), synthetic folder, no hardware observation): a fake
        CSL DD of its own, in a root of its own, with exactly the files of
        hid-fanatecff 0.3.0, no DRI: DRI not provided by the driver (1).
        Then the first fake wheelbase (S-D1, every attribute): a value
        written and not read back (D1) and what reading it again makes of
        it (cases 2-8), F10, Undo All, saving, a preset no longer known as
        applied (O-3) and no slot confirmation with a value not read. The
        driver's answers a case needs (an errno, an invalid text) are given
        by a stand-in of the window's _read_state(); every other read is
        the window's own, of the fake files. Writes go through the app's
        guard to the fake files only, and none but those the cases make
        (a spy)."""
        TunerWindow = window_module.TunerWindow
        names = ("_read_state", "_notify", "_load_from_device")
        root = os.path.realpath(scratch)
        sysfs = os.path.join(root, "sysfs")
        fake_glob = device.SYSFS_GLOB
        f9_root = scratch / "sysfs" / "f9"
        f9 = f9_root / "ftec_tuning" / dev.name     # a CSL DD, as dev
        f9_glob = str(f9.parent / "*")
        none_glob = str(scratch / "sysfs" / "none" / "*")   # no wheelbase there
        real_of = {str(dev): os.path.join(sysfs, "ftec_tuning", dev.name),
                   str(f9): os.path.join(FAKE_TUNING[2], dev.name)}
        # hid-fanatecff 0.3.0 for a CSL DD: every setting but DRI
        f9_files = ("advanced_mode", "CENTER", "RESET", "SLOT", "SEN", "FF",
                    "FEI", "FOR", "SPR", "DPR", "ACP", "brF", "BLI", "SHO",
                    "NDP", "NFR", "NIN", "INT", "FFS", "FUL")
        presets_dir = os.path.realpath(config.CONFIG_DIR)
        in_sync = i18n._("In sync with the driver")
        unreliable = i18n._("Some tuning values or the slot could not be "
                            "read reliably")
        unshowable = i18n._("Some values of the wheelbase can't be shown here")

        def fake_dir(folder):
            folder = str(folder)
            return (folder in real_of and not os.path.islink(folder)
                    and os.path.isdir(folder)
                    and os.path.realpath(folder) == real_of[folder])

        def fake_file(p, missing=False):
            """p is a setting file of a fake wheelbase: its own plain file
            (no link, no second name) where it must be; missing: or no
            file at all in such a folder (DRI of S-F9)."""
            folder, attr = os.path.split(str(p))
            if attr not in (*VALUES, "advanced_mode") or not fake_dir(folder):
                return False
            if not os.path.lexists(p):
                return missing
            return (not os.path.islink(p) and os.path.isfile(p)
                    and os.lstat(p).st_nlink == 1
                    and os.path.realpath(p) == os.path.join(real_of[folder], attr))

        problems = [what for what, ok in (
            ("the fake wheelbase", win.device_path == str(dev) and fake_dir(dev)),
            ("its files", all(fake_file(dev / a) for a in (*VALUES, "advanced_mode"))),
            ("its folder looked in", fake_glob == str(scratch / "sysfs" / "ftec_tuning" / "*")),
            ("nothing pending", not win.pending and not win._live_timer
             and win._values_expected is None and win._pending_preset is None),
            ("no live preset confirmation", not win._confirmed_here and not win._slot_confirmed
             and win.preset_state not in ("applied", "limited", "pending")),
            ("the original mode binding", win.tuning_mode.current is not None
             and win.tuning_mode.identity == window_module.tuning_identity(str(dev))
             and not held() and not win._slot_unsure),
            ("display option off", not config.get_setting("preset_on_display")),
            ("window shown", not win._in_background),
            ("no game running with a preset", not any(
                g["auto"] and g["game"] in win._game_watch.running
                for g in win.games_page.games)),
            ("no S-F9 wheelbase yet", not os.path.lexists(f9_root)),
            ("the presets in the test's folder", presets_dir.startswith(root + os.sep)),
            ("no stand-ins in place", window_module.write_tuning is device.write_tuning
             and not drv.fail and window_module.tuning_identity is device.tuning_identity
             and all(getattr(getattr(win, n), "__func__", None) is getattr(TunerWindow, n)
                     for n in names)),
        ) if not ok]
        check(not problems, f"value states: not run, not as expected: {problems}")
        if problems:
            return

        def state():
            return dict(
                device_path=win.device_path, writable=win.writable,
                rumble_path=win.rumble_path, angle_max=win.angle_max,
                angle_auto=win.angle_auto, wheel=dict(win.wheel),
                capabilities=win.capabilities, capabilities_identity=win._mode_caps_identity,
                mode_path=win.tuning_mode.path, mode_identity=win.tuning_mode.identity,
                mode_current=win.tuning_mode.current, mode_last=win.tuning_mode.advanced,
                mode_needs_read=win._mode_needs_read, read_bound=win._still_bound(),
                device_values=dict(win.device_values),
                files={a: (dev / a).read_bytes() for a in (*VALUES, "advanced_mode")}
                if all(fake_file(dev / a) for a in (*VALUES, "advanced_mode")) else None,
                shown={a: r.get() for a, r in win.rows.items()},
                baselines={a: r.baseline for a, r in win.rows.items()},
                supported={a: r.row.get_sensitive() for a, r in win.rows.items()},
                # Not the raw context of the last full read, the fourth
                # part: it holds the guard's absolute counters, which can't
                # be put back; read_bound tells whether it still holds
                states=tile_states(win)[:3],
                active=(win.active_preset, dict(win.active_values),
                        win.preset_state, dict(win.preset_adjusted)),
                unwritten=win._preset_unwritten,
                confirmed=(win._confirmed_here, dict(win._slot_confirmed)),
                unsure=win._slot_unsure, waiting=win._pending_preset,
                slot=(win._preset_slot, dict(win._slot_presets)),
                upper=(int(win.rows["SEN"].adj.get_upper()), win.rows["SEN"].has_auto),
                glob=device.SYSFS_GLOB, plug_tick=getattr(win, "_plug_tick", None),
                caps_tick=getattr(win, "_caps_tick", None),
                display=(config.get_setting("preset_on_display"), win._display_shown))
        kept = state()
        real_write, real_read = window_module.write_tuning, win._read_state
        real_notify, real_display = win._notify, window_module.display.write
        real_identity = window_module.tuning_identity
        real_load = win._load_from_device
        reads, writes, shows, told, put = [], [], [], [], []
        binding_message = i18n._("Unapplied changes were discarded because their device "
                                 "association is no longer valid.")
        read_failure_message = i18n._("Unapplied changes were discarded because the tuning "
                                      "menu mode could not be read.")
        full_reads = []
        inject = {}         # id -> (state, value, errno) the driver gives now

        def load():
            full_reads.append(win.device_path)
            real_load()

        def read(attr_id):
            p = os.path.join(win.device_path or "", attr_id)
            if win.device_path is None or not fake_file(p, missing=True):
                raise AssertionError(f"read outside the fake wheelbases: {p}")
            reads.append(attr_id)
            return inject[attr_id] if attr_id in inject else real_read(attr_id)

        def write(permit, values):
            folder = win.device_path or ""
            paths = {os.path.join(folder, a): v for a, v in values.items()}
            outside = [p for p in paths if not fake_file(p)]
            bound = getattr(getattr(permit, "expectation", None), "folder", None)
            if outside or bound != os.path.realpath(folder):   # never handed on
                raise AssertionError(f"write outside the fake wheelbases: "
                                     f"{bound} {outside}")
            if not (isinstance(permit, device.TuningPermit)
                    and permit.guard is win.tuning_guard
                    and permit.op == device.OP_VALUES):
                raise AssertionError(f"not a value permit of the app's guard: "
                                     f"{permit!r}")
            writes.append(paths)
            return real_write(permit, values)

        def display_write(path, text):
            shows.append(text)          # never written
            return window_module.display.OK

        def notify(text, button=None, action=None):
            told.append(text)
            real_notify(text, button, action)

        owned = {}

        def plain_there(preset):
            return (os.path.isfile(preset) and not os.path.islink(preset)
                    and not os.path.islink(preset.parent)
                    and os.path.realpath(preset.parent) == presets_dir
                    and os.path.realpath(preset) == os.path.join(presets_dir, preset.name)
                    and os.lstat(preset).st_nlink == 1)

        def reserve(name):
            preset = config.preset_path(name)
            if (preset in owned or os.path.lexists(preset)
                    or os.path.islink(preset.parent)
                    or os.path.realpath(preset.parent) != presets_dir):
                raise AssertionError(f"no new test preset there: {preset}")
            owned[preset] = "reserved"
            return preset

        def write_own(preset, call):
            state_of = owned.get(preset)
            if not (state_of == "reserved" and not os.path.lexists(preset)
                    or state_of == "made" and plain_there(preset)):
                raise AssertionError(f"test preset not its own: {preset} {state_of}")
            result = call()
            if not plain_there(preset):
                raise AssertionError(f"test preset not written as expected: {preset}")
            owned[preset] = "made"
            return result

        def preset(name, values):
            path = reserve(name)
            write_own(path, lambda: config.write_preset(path, name, values))
            return path

        def io():
            """(reads, writes, display writes) since the last call."""
            result = (list(reads), list(writes), list(shows))
            reads.clear(), writes.clear(), shows.clear()
            return result

        def plug(glob):
            device.SYSFS_GLOB = glob
            win._plug_tick = -1
            return win._check_plugged()

        def follow():
            """One look at the wheelbase, as the window's timer takes it."""
            win._check_device()

        def reload():
            win.lookup_action("reload").activate(None)

        def st(attr_id):
            return win.value_states.get(attr_id)

        def usable(attr_id):
            return win.rows[attr_id].row.get_sensitive()

        def told_as(attr_id):
            return win.rows[attr_id].id_label.get_label()

        def status():
            return win.status_label.get_label()

        def other_than(attr_id, *choices):
            return next(v for v in choices if v != win.rows[attr_id].get()
                        and v != win.device_values.get(attr_id))

        def apply(path):
            win._apply_preset(path, bound=win._capture_values())
            complete_preset_readback()

        def identity_seen_as(other_after):
            """tuning_identity() of the window: the folder's own for the
            first other_after looks, then that of another folder in its
            place (a stand-in: nothing on the disk changes)."""
            calls = []

            def identity(path):
                calls.append(path)
                ident = real_identity(path)
                if len(calls) > other_after and ident is not None:
                    return (ident[0] + "-replaced",) + tuple(ident[1:])
                return ident
            window_module.tuning_identity = identity
            return calls

        first = int((dev / "SLOT").read_text())
        second = 2 if first != 2 else 3
        try:
            win._slot_presets, win._slot_confirmed = {}, {}     # this step's only
            window_module.write_tuning = write
            window_module.display.write = display_write
            for name, stand_in in zip(names, (read, notify, load), strict=True):
                setattr(win, name, stand_in)
                put.append(name)
            win.writable = True
            if not kept["read_bound"]:
                # The preceding fixture restores its tiles and files, but may
                # have moved the shared guard's observation in the meantime.
                mark, opened = drv.mark(), len(drv.opened)
                reload()
                if not (win._still_bound() and not win._slot_unsure
                        and win.device_values == kept["device_values"]
                        and win.tuning_mode.current is kept["mode_current"]
                        and win._confirmed_here is None and not win._slot_confirmed
                        and not since(mark) and len(drv.opened) == opened
                        and io()[1] == []):
                    raise AssertionError("value states: original device not freshly read")
                kept["read_bound"] = True

            # --- S-F9: static derivation (F9), synthetic folder, no
            # hardware observation. Made new, in a root of its own
            for folder in (f9_root, f9_root / "ftec_tuning", f9, f9_root / "hid"):
                folder.mkdir()          # an error if it is there already
                rel = os.path.relpath(str(folder), str(scratch / "sysfs"))
                if os.path.islink(folder) or os.path.realpath(folder) != \
                        os.path.join(sysfs, rel):
                    raise AssertionError(f"S-F9 wheelbase not where made: {folder}")
            for k in f9_files:
                if k in FORBIDDEN:
                    # made under another name, then given its own: CENTER
                    # is never opened in this process, RESET never to write
                    staged = f9_root / f"staged-{k}"
                    with open(staged, "x") as f:
                        f.write("0\n")
                    if os.path.lexists(f9 / k):
                        raise AssertionError(f"S-F9: {k} there already")
                    os.rename(staged, f9 / k)
                    continue
                with open(f9 / k, "x") as f:
                    f.write(f"{dict(VALUES, SLOT=first, advanced_mode=1)[k]}\n")
            with open(f9_root / "hid" / "rim_id", "x") as f:
                f.write("10\n")
            (f9 / "device").symlink_to(f9_root / "hid")
            check(sorted(os.listdir(f9)) == sorted(f9_files + ("device",))
                  and all(fake_file(f9 / k) for k in f9_files if k in VALUES),
                  f"S-F9: the files of 0.3.0, no DRI: {sorted(os.listdir(f9))}")
            # The first wheelbase gone first, noticed as the window does
            # (the folder of a wheelbase still there is never left by
            # _check_plugged()), then the S-F9 one found: as in "device context"
            device.SYSFS_GLOB = none_glob
            win._detect_device()
            if win.device_path is not None:
                raise AssertionError(f"S-F9: the first wheelbase not gone: {win.device_path}")
            io()
            plug(f9_glob)
            got = io()
            if win.device_path != str(f9):
                raise AssertionError(f"S-F9: not the S-F9 wheelbase: {win.device_path}")
            check(win.device_path == str(f9)
                  and st("DRI") == ("not provided", None) and not usable("DRI")
                  and told_as("DRI") == "Not provided by the driver  ·  DRI"
                  and win.device_values.get("DRI") is None
                  and win.rows["DRI"].baseline is None
                  and all(st(a) == ("observed", None) and usable(a)
                          for a in win.rows if a != "DRI")
                  and status() == in_sync and got[1] == [] and "DRI" in got[0],
                  f"S-F9: DRI not provided: {win.device_path} {st('DRI')} "
                  f"{told_as('DRI')!r} {status()!r} {got[1]}")
            # A preset holding DRI: applied with limits, DRI never written
            ff = other_than("FF", 41, 42, 43, 44)
            p = preset("D2a F9", {"FF": ff, "DRI": 1})
            told.clear()
            apply(p)
            got = io()
            check(got[1] == [{str(f9 / "FF"): ff}]
                  and win.active_preset == p and win.preset_state == "limited"
                  and told[-1:] == ["Preset “D2a F9” matches the values read from the driver, with limits. Details: "
                                    "not provided by the driver: DRI."]
                  and (f9 / "FF").read_text().strip() == str(ff)
                  and not os.path.lexists(f9 / "DRI") and not usable("DRI"),
                  f"S-F9: preset with DRI: {got[1]} {win.preset_state} {told[-1:]}")
            # Undo All: FF back to its baseline, DRI not written
            win.writable = False
            win.rows["FF"].set(other_than("FF", 51, 52, 53), silent=False)
            waiting = dict(win.pending)
            win.writable = True
            win._undo_all()
            got = io()
            check(set(waiting) == {"FF"} and got[1] == [{str(f9 / "FF"): ff}]
                  and not win.pending and not os.path.lexists(f9 / "DRI"),
                  f"S-F9: Undo All without DRI: {waiting} {got[1]}")
            # Saved: no DRI collected; the preset's own DRI entry kept
            write_own(p, lambda: save_into(win, p, "D2a F9"))
            stored = config.read_preset(p)[1]
            q = reserve("D2a F9 New")
            write_own(q, lambda: save_into(win, q, "D2a F9 New"))
            fresh_values = config.read_preset(q)[1]
            check("DRI" not in win._collect_values() and stored.get("DRI") == 1
                  and stored.get("FF") == ff and "DRI" not in fresh_values
                  and fresh_values.get("FF") == ff and io()[1] == [],
                  f"S-F9: saved without DRI, its entry kept: {stored} {fresh_values}")
            # Not (1): the slot not ready (E4), every value not read then
            wb_report(f9, SLOT=-1)
            win._load_from_device()
            got = io()
            check(win.device_values.get("SLOT") is None
                  and all(st(a) == ("unobserved", "driver not ready") and not usable(a)
                          for a in win.rows)
                  and told_as("DRI") == "Could not be read from the driver  ·  DRI"
                  and win.rows["DRI"].id_label.get_tooltip_text()
                  == "The driver has not reported its settings yet"
                  and status() == unreliable and got[1] == [],
                  f"S-F9: slot not ready: {st('DRI')} {st('FF')} {status()!r}")
            wb_report(f9, SLOT=first)
            win._load_from_device()
            check(st("DRI") == ("not provided", None) and status() == in_sync,
                  f"S-F9: read again: {st('DRI')} {status()!r}")
            # Not (1): the device changes while its values are being read.
            for recover in (reload, follow):
                raced = []

                def read_during_replacement(attr_id):
                    result = read(attr_id)
                    if attr_id == "DRI":
                        raced.append(result[0])
                        identity_seen_as(0)
                    return result

                io()
                mark, opened, full = drv.mark(), len(drv.opened), len(full_reads)
                win._read_state = read_during_replacement
                try:
                    win._load_from_device()
                finally:
                    win._read_state = read
                    window_module.tuning_identity = real_identity
                check(raced == [device.VALUE_MISSING] and len(full_reads) == full + 1
                      and st("DRI") == ("unobserved", "missing-unconfirmed")
                      and st("FF") == ("unobserved", "context-unconfirmed")
                      and not usable("DRI") and not usable("FF")
                      and win.device_values.get("FF") is None
                      and win.device_values.get("SLOT") is None
                      and all(row.baseline is None for row in win.rows.values())
                      and win.tuning_mode.identity is None and win._read_context is None
                      and win._mode_needs_read and win._slot_unsure
                      and not win._tuning_context_ready() and not win._mode_action_ready()
                      and not win._slot_list and not win.slot_dropdown.get_sensitive()
                      and win._confirmed_here is None and not win._slot_confirmed
                      and io()[1] == [] and not since(mark) and len(drv.opened) == opened,
                      f"S-F9 {recover.__name__}: another folder while read: "
                      f"{raced} {st('DRI')} {st('FF')}")
                check(status() == i18n._("The tuning menu mode could not be read reliably."),
                      f"S-F9: mode status takes precedence: {status()!r}")

                if recover is reload:
                    wb_report(f9, advanced_mode="00")
                    try:
                        reload()
                        got = io()
                        check(got == ([], [], []) and win.tuning_mode.current is None
                              and win._mode_needs_read and win._slot_unsure
                              and not win._tuning_context_ready() and not win.pending
                              and not since(mark) and len(drv.opened) == opened,
                              "S-F9: invalid mode still blocks reload of slot and values")
                    finally:
                        wb_report(f9, advanced_mode=1)

                full = len(full_reads)
                recover()
                got = io()
                check(len(full_reads) == full + 1 and got[0].count("DRI") == 1
                      and st("DRI") == ("not provided", None) and status() == in_sync
                      and win.tuning_mode.current is True
                      and win.tuning_mode.identity == real_identity(str(f9))
                      and win.device_values.get("SLOT") == first and win._still_bound()
                      and not win.pending and win._values_expected is None
                      and win._confirmed_here is None and got[1] == []
                      and not since(mark) and len(drv.opened) == opened,
                      f"S-F9 {recover.__name__}: read again: {st('DRI')} {status()!r}")
                baseline = win.rows["FF"].baseline
                follow()
                check(len(full_reads) == full + 1 and win.rows["FF"].baseline == baseline
                      and io()[1] == [] and not since(mark) and len(drv.opened) == opened,
                      "S-F9: first stable follow is incremental after recovery")
            # The first wheelbase again, in place of it: the S-F9 one gone
            # first, noticed as the window does, then the first one found
            device.SYSFS_GLOB = none_glob
            win._detect_device()
            if win.device_path is not None:
                raise AssertionError(f"S-F9: the S-F9 wheelbase not gone: {win.device_path}")
            io()
            plug(fake_glob)
            got = io()
            if win.device_path != str(dev):
                raise AssertionError(f"S-F9: not the first wheelbase again: {win.device_path}")
            check(win.device_path == str(dev) and got[1] == []
                  and all(st(a) == ("observed", None) and usable(a) for a in win.rows)
                  and status() == in_sync,
                  f"value states: the first wheelbase again: {win.device_path} "
                  f"{status()!r} {got[1]}")

            # --- S-D1 (the first fake wheelbase, a synthetic superset)
            # Case 2 (D1): written, not read back for a passing read error
            # (EIO): usable, told so; read again with EIO in the same state:
            # still so (O-1, case 3); read as valid: read again (case 7)
            fei, base = other_than("FEI", 10, 20, 40, 50), win.rows["FEI"].baseline
            inject["FEI"] = UNREAD_EIO
            win._apply_values({"FEI": fei})
            got = io()
            d1 = (got[1] == [{str(dev / "FEI"): fei}]
                  and st("FEI") == ("unobserved", "not read back") and usable("FEI")
                  and told_as("FEI") == "Not read back from the driver  ·  FEI"
                  and win.device_values["FEI"] is None
                  and status() == "Written, not read back: FEI")
            follow()
            got = io()
            kept_d1 = (st("FEI") == ("unobserved", "not read back") and usable("FEI")
                       and "FEI" in got[0] and got[1] == [] and status() == unreliable)
            del inject["FEI"]
            follow()
            got = io()
            check(d1 and kept_d1 and st("FEI") == ("observed", None) and usable("FEI")
                  and win.device_values["FEI"] == fei and win.rows["FEI"].baseline == base
                  and status() == in_sync and got[1] == [],
                  f"D1: not read back, kept, read again: {d1} {kept_d1} {st('FEI')} "
                  f"{status()!r} {got[1]}")
            # Read back with any other error, or invalid: no D1 (O-1)
            for given, cause in (((device.VALUE_UNREADABLE, None, errno.EACCES),
                                  "no permission"),
                                 ((device.VALUE_UNREADABLE, None, errno.ENODEV),
                                  "read error"),
                                 ((device.VALUE_MISSING, None, errno.ENOENT),
                                  "missing-unconfirmed"),
                                 ((device.VALUE_INVALID, None, None), "invalid value")):
                fei = other_than("FEI", 10, 20, 40, 50)
                inject["FEI"] = given
                win._apply_values({"FEI": fei})
                got = io()
                locked = (got[1] == [{str(dev / "FEI"): fei}]
                          and st("FEI") == ("unobserved", cause) and not usable("FEI"))
                del inject["FEI"]
                win._load_from_device()
                check(locked and st("FEI") == ("observed", None) and io()[1] == [],
                      f"D1 not for {cause}: {locked} {st('FEI')}")
            # Case 2b: a value not written that can't be read back: locked
            inject["FEI"] = UNREAD_EIO
            read_back = win._read_back("FEI", False)
            check(read_back is None and st("FEI") == ("unobserved", "read error")
                  and not usable("FEI") and io()[1] == [],
                  f"2b: not written, not read back: {st('FEI')}")
            del inject["FEI"]
            win._load_from_device()
            # Cases 3-6: D1 read again with another error, or an invalid
            # value: locked, the cause told; read as valid again: usable
            for given, cause in (((device.VALUE_UNREADABLE, None, errno.EACCES),
                                  "no permission"),
                                 ((device.VALUE_UNREADABLE, None, errno.ENODEV),
                                  "read error"),
                                 ((device.VALUE_MISSING, None, errno.ENOENT),
                                  "missing-unconfirmed"),
                                 ((device.VALUE_INVALID, None, None), "invalid value")):
                fei = other_than("FEI", 10, 20, 40, 50)
                inject["FEI"] = UNREAD_EIO
                win._apply_values({"FEI": fei})
                d1 = st("FEI") == ("unobserved", "not read back") and usable("FEI")
                io()
                inject["FEI"] = given
                follow()
                got = io()
                locked = (st("FEI") == ("unobserved", cause) and not usable("FEI")
                          and told_as("FEI") == "Could not be read from the driver  ·  FEI"
                          and got[1] == [] and status() == unreliable)
                tip = win.rows["FEI"].id_label.get_tooltip_text()
                del inject["FEI"]
                follow()
                got = io()
                check(d1 and locked and (tip == "The driver reported an invalid "
                                         "tuning value." if cause == "invalid value"
                                         else tip is None)
                      and st("FEI") == ("observed", None) and usable("FEI")
                      and win.device_values["FEI"] == fei and got[1] == [],
                      f"D1, then {cause}: {d1} {locked} {tip!r} {st('FEI')}")
            # Case 3 (3) -> (2) and O-3: a value of the preset applied can't
            # be read any more: not known as applied; read again (case 7):
            # still not, its baseline as it was, nothing written
            win._load_from_device()
            ff = other_than("FF", 41, 42, 43, 44)
            a = preset("D2a A", {"FF": ff})
            apply(a)
            applied, base = win.preset_state, win.rows["FF"].baseline
            io()
            inject["FF"] = UNREAD_EIO
            follow()
            got = io()
            lost = (st("FF") == ("unobserved", "read error") and not usable("FF")
                    and win.preset_state == "unconfirmed" and got[1] == [])
            del inject["FF"]
            follow()
            got = io()
            check(applied == "applied" and base == ff and lost
                  and st("FF") == ("observed", None) and usable("FF")
                  and win.preset_state == "unconfirmed"
                  and win.rows["FF"].baseline is None and got[1] == [],
                  f"O-3: {applied} {lost} {win.preset_state} {st('FF')}")
            # Case 7: an unbound value probe must not stand in for a read
            # in the same state. Test the value binding after the mode poll.
            inject["FEI"] = UNREAD_EIO
            win._load_from_device()
            del inject["FEI"]
            not_read = (st("FEI") == ("unobserved", "read error")
                        and win.rows["FEI"].baseline is None)
            still_bound = win._still_bound
            unbound = []

            def probe_without_binding():
                calls = identity_seen_as(0)
                try:
                    return still_bound()
                finally:
                    unbound.extend(calls)
                    window_module.tuning_identity = real_identity

            mark, opened, full = drv.mark(), len(drv.opened), len(full_reads)
            io()
            win._still_bound = probe_without_binding
            try:
                follow()
            finally:
                del win._still_bound
            elsewhere = (st("FEI") == ("observed", None) and usable("FEI")
                         and win.rows["FEI"].baseline == win.device_values["FEI"])
            expected_fei = int((dev / "FEI").read_text())
            follow()
            got = io()
            check(not_read and unbound and elsewhere and st("FEI") == ("observed", None)
                  and win.device_values["FEI"] == expected_fei and usable("FEI")
                  and win.rows["FEI"].baseline == expected_fei and got[1] == []
                  and len(full_reads) == full + 1 and not since(mark) and len(drv.opened) == opened,
                  f"case 7: {not_read} {elsewhere} {st('FEI')} "
                  f"{win.rows['FEI'].baseline}")

            # A stable replacement at the same path invalidates the batch,
            # even if its mode and slot match.
            parked = f9_root / "original-tuning"
            original_identity = real_identity(str(dev))
            replacement_fei = other_than("FEI", 10, 20, 40, 50)
            original_mode = win.tuning_mode.current
            for replacement_mode in (int(original_mode), "00"):
                if not fake_dir(dev) or not fake_dir(f9) or os.path.lexists(parked):
                    raise AssertionError("case 7: not the two owned fake tuning folders")
                wb_report(f9, FEI=replacement_fei, SLOT=first, advanced_mode=replacement_mode)
                writable = win.writable
                win.writable = False
                try:
                    queued = other_than("FF", 41, 42, 43)
                    win.rows["FF"].set(queued, silent=False)
                    check(win.pending == {"FF": queued} and win._values_expected is not None
                          and win._values_expected.identity == original_identity,
                          "case 7: a local batch is bound to the original tuning folder")
                finally:
                    win.writable = writable
                mark, opened, full = drv.mark(), len(drv.opened), len(full_reads)
                io()
                message_start = len(told)
                dev.rename(parked)
                try:
                    f9.rename(dev)
                    try:
                        replacement_identity = real_identity(str(dev))
                        follow()
                        check(not win.pending and not win._live_timer
                              and win._values_expected is None and win._pending_preset is None
                              and told[message_start:].count(binding_message) == 1
                              and read_failure_message not in told[message_start:],
                              "case 7: binding loss discards the batch with exactly one reason")
                        if replacement_mode == "00":
                            follow()
                            check(win.tuning_mode.identity == replacement_identity
                                  and win.tuning_mode.current is None
                                  and win.tuning_mode.advanced is None
                                  and win._mode_needs_read and win._slot_unsure
                                  and win._read_context is None and not win._slot_list
                                  and not win.slot_dropdown.get_sensitive()
                                  and not win.mode_switch.get_sensitive()
                                  and not win.apply_btn.get_sensitive()
                                  and not win._switch_held()
                                  and not win.pending and win._values_expected is None
                                  and all(row.baseline is None for row in win.rows.values())
                                  and status() == i18n._(
                                      "The tuning menu mode could not be read reliably.")
                                  and len(full_reads) == full and not since(mark)
                                  and len(drv.opened) == opened and io()[1] == [],
                                  "case 7: unreadable replacement stays blocked without writes")
                            wb_report(dev, advanced_mode=int(original_mode))
                            follow()
                        follow()
                        check(replacement_identity is not None
                              and replacement_identity != original_identity
                              and win.tuning_mode.identity == replacement_identity
                              and win._mode_caps_identity == replacement_identity and win._still_bound()
                              and st("FEI") == ("observed", None)
                              and win.device_values.get("FEI") == replacement_fei
                              and win.rows["FEI"].baseline == replacement_fei
                              and win._confirmed_here is None and not win._slot_confirmed
                              and len(full_reads) == full + 1 and not since(mark)
                              and len(drv.opened) == opened and io()[1] == []
                              and win.tuning_mode.current is original_mode
                              and not win.pending and win._values_expected is None
                              and not win._switch_held()
                              and told[message_start:].count(binding_message) == 1
                              and read_failure_message not in told[message_start:],
                              "case 7: stable replacement supplies its own observed value and baseline")
                    finally:
                        dev.rename(f9)
                finally:
                    parked.rename(dev)
                message_start = len(told)
                follow()
                check(win.tuning_mode.identity == original_identity
                      and win._mode_caps_identity == original_identity and win._still_bound()
                      and win.device_values.get("FEI") == expected_fei
                      and len(full_reads) == full + 2 and not since(mark)
                      and len(drv.opened) == opened and io()[1] == []
                      and not win.pending and win._values_expected is None
                      and binding_message not in told[message_start:]
                      and read_failure_message not in told[message_start:],
                      "case 7: original wheelbase is observed anew without writes")
            # Case 8 (E4): the slot not ready when read again: every value
            # not read; nothing written
            win._load_from_device()
            io()
            wb_report(SLOT=-1)
            follow()
            got = io()
            check(all(st(a) == ("unobserved", "driver not ready") and not usable(a)
                      for a in win.rows) and status() == unreliable and got[1] == [],
                  f"case 8: {st('FF')} {status()!r} {got[1]}")
            wb_report(SLOT=first)
            win._load_from_device()
            # Undo All: a tile that can't be used is left out
            fei_base = win.rows["FEI"].baseline
            win.rows["FEI"].set(other_than("FEI", 10, 20, 40, 50))  # shown only
            inject["FEI"] = UNREAD_EIO
            follow()
            io()
            win._undo_all()
            got = io()
            check(st("FEI") == ("unobserved", "read error") and fei_base is not None
                  and win.rows["FEI"].baseline == fei_base and got[1] == []
                  and not win.pending,
                  f"Undo All without a locked tile: {st('FEI')} {got[1]}")
            del inject["FEI"]
            win._load_from_device()
            # Saving: a value read that its tile can't show (a stand-in)
            # isn't saved, has no baseline, isn't in sync; set by hand, it is
            inject["SEN"] = (device.VALUE_READY, 1075, None)
            win._load_from_device()
            del inject["SEN"]
            stand_in = (st("SEN") == ("observed", None) and usable("SEN")
                        and win.device_values["SEN"] == 1075
                        and win.rows["SEN"].get() != 1075
                        and win.rows["SEN"].baseline is None
                        and "SEN" not in win._collect_values()
                        and status() == unshowable)
            s = reserve("D2a Shown")
            write_own(s, lambda: save_into(win, s, "D2a Shown"))
            check(stand_in and "SEN" not in config.read_preset(s)[1]
                  and io()[1] == [],
                  f"not saved as read: {stand_in} {win.rows['SEN'].get()} {status()!r}")
            win._load_from_device()
            # F10: relocalize in the same state keeps baselines and changes
            # waiting for Apply of usable tiles; one locked after reading
            # anew loses both; the wheelbase in another slot, or seen as
            # another folder: nothing comes back
            for how in ("same", "locked", "slot", "folder", "mode"):
                win._load_from_device()
                previous_mode = win.tuning_mode.current
                previous_confirmation = None
                previous_identity = win.tuning_mode.identity
                if how == "folder":
                    sho = other_than("SHO", 60, 70, 80)
                    reference = preset("D2a F10", {"SHO": sho})
                    setup_mark = drv.mark()
                    io()
                    apply(reference)
                    setup = io()
                    previous_confirmation = win._confirmed_here
                    confirmed = (previous_confirmation is not None
                                 and previous_confirmation.path == reference
                                 and previous_confirmation.slot_key
                                 == (win.tuning_mode.current, first)
                                 and win._still_confirmed(previous_confirmation, win.active_values)
                                 and win.device_values.get("SHO") == sho
                                 and setup[1] == [{str(dev / "SHO"): sho}]
                                 and since(setup_mark) == [(dev.name, "SHO", str(sho))])
                    check(confirmed, f"F10 folder: expected one setup write and an "
                          f"independent confirmation: {previous_confirmation} {setup[1]}")
                    if not confirmed:
                        continue
                mark, opened = drv.mark(), len(drv.opened)
                win.rows["FF"].set_baseline(57)         # told apart from a read
                win.writable = False
                ff = other_than("FF", 61, 62, 63)
                fei = other_than("FEI", 10, 20, 40, 50)
                win.rows["FF"].set(ff, silent=False)
                win.rows["FEI"].set(fei, silent=False)
                waiting = dict(win.pending)
                io()
                calls = []
                refresh = win._refresh_device_state

                def refresh_after_replacement():
                    # Only the new observation after relocalize captured its
                    # starting context sees the replacement.
                    observations = identity_seen_as(0)
                    try:
                        refresh()
                    finally:
                        calls.extend(observations)

                if how == "locked":
                    inject["FEI"] = UNREAD_EIO
                elif how == "slot":
                    wb_report(SLOT=second)
                elif how == "folder":
                    if win._confirmed_here is not previous_confirmation:
                        raise AssertionError("F10 folder: unrelated edits lost the confirmation")
                    win._refresh_device_state = refresh_after_replacement
                elif how == "mode":
                    wb_report(dev, advanced_mode="00")
                message_start = len(told)
                try:
                    win.relocalize()
                finally:
                    if how == "folder":
                        del win._refresh_device_state
                    window_module.tuning_identity = real_identity
                    inject.pop("FEI", None)
                got = io()
                ok = waiting == {"FF": ff, "FEI": fei} and got[1] == []
                if how == "same":
                    ok = (ok and win.pending == waiting
                          and win.rows["FF"].baseline == 57)
                elif how == "locked":
                    ok = (ok and win.pending == {"FF": ff}
                          and win.rows["FF"].baseline == 57
                          and st("FEI") == ("unobserved", "read error")
                          and win.rows["FEI"].baseline is None)
                elif how == "mode":
                    ok = (ok and win.tuning_mode.identity == previous_identity
                          and win.tuning_mode.current is None
                          and win.tuning_mode.advanced is previous_mode
                          and not win.pending and win._values_expected is None
                          and all(row.baseline is None for row in win.rows.values()))
                else:
                    ok = (ok and not win.pending
                          and win.rows["FF"].baseline == win.device_values["FF"])
                discard_messages = [text for text in told[message_start:]
                                    if text in (binding_message, read_failure_message)]
                expected_messages = {"folder": [binding_message], "mode": [read_failure_message]}
                check(discard_messages == expected_messages.get(how, []),
                      f"F10 {how}: localized discard messages: {discard_messages}")
                if how == "folder":
                    ok = (ok and str(dev) in calls and win.tuning_mode.identity is not None
                          and win.tuning_mode.identity != previous_identity
                          and not win._live_timer and win._values_expected is None
                          and win._pending_preset is None and win._confirmed_here is None
                          and not win._slot_confirmed)
                win._cancel_pending()
                win.writable = True
                if how == "slot":
                    wb_report(SLOT=first)
                elif how == "mode":
                    wb_report(dev, advanced_mode=int(previous_mode))
                reload()
                if how == "folder":
                    ok = (ok and win.tuning_mode.identity == real_identity(str(dev))
                          and win._mode_caps_identity == win.tuning_mode.identity
                          and win._still_bound() and not win.pending
                          and not win._live_timer and win._values_expected is None
                          and win._pending_preset is None and win._confirmed_here is None
                          and not win._slot_confirmed)
                restored = io()
                check(ok and restored[1] == [] and not since(mark) and len(drv.opened) == opened,
                      f"F10 {how}: {waiting} {win.pending} {win.rows['FF'].baseline} "
                      f"{st('FEI')} {got[1]} {restored[1]}")
            # No slot confirmation with a value not read: confirmed in its
            # slot, back with it not read: not confirmed there any more
            ff = other_than("FF", 41, 42, 43, 44)
            c = preset("D2a C", {"FF": ff})
            io()
            mark = drv.mark()
            apply(c)
            got = io()
            confirmed = win._confirmed_here
            positive = (confirmed is not None and confirmed.path == c
                        and confirmed.slot_key == (win.tuning_mode.current, first)
                        and win._still_confirmed(confirmed, win.active_values)
                        and win.preset_state == "applied" and win.device_values.get("FF") == ff
                        and st("FF") == ("observed", None)
                        and got[1] == [{str(dev / "FF"): ff}]
                        and since(mark) == [(dev.name, "FF", str(ff))])
            check(positive, f"E9-b: expected one FF write and a confirmed preset before "
                  f"slot return: {confirmed} {win.preset_state} {got[1]}")
            if positive:
                mark, opened = drv.mark(), len(drv.opened)
                wb_report(SLOT=second)
                win._load_from_device()
                left_confirmed = win._slot_confirmed.get(confirmed.slot_key) == confirmed
                check(left_confirmed, "E9-b: leaving the slot retains its confirmation")
                if left_confirmed:
                    wb_report(SLOT=first)
                    inject["FF"] = UNREAD_EIO
                    try:
                        win._load_from_device()
                    finally:
                        del inject["FF"]
                    got = io()
                    check(win.device_values.get("SLOT") == first
                          and win._confirmed_here is None and win.preset_state != "applied"
                          and st("FF") == ("unobserved", "read error")
                          and got[1] == [] and not since(mark) and len(drv.opened) == opened,
                          f"no slot confirmation with a value not read: "
                          f"{win.preset_state} {st('FF')} {got[1]}")
                    win._load_from_device()
            check(not shows, f"value states: no display written: {shows}")
        finally:
            try:
                inject.clear()
                window_module.tuning_identity = real_identity
                window_module.write_tuning = real_write
                window_module.display.write = real_display
                device.SYSFS_GLOB = fake_glob
                for name in reversed(put):
                    delattr(win, name)
                put.clear()
                if kept["files"] is not None and all(fake_file(dev / a) for a in kept["files"]):
                    for k, data in kept["files"].items():
                        (dev / k).write_bytes(data)
                else:
                    check(False, "value states: not put back, no fake files")
                if win.device_path != str(dev):
                    win._detect_device()
                reload()
                # Checked first, before anything is put back: a read binding
                # that the product reload didn't make must not be hidden
                bound = win._read_context
                check(win._still_bound() and bound is not None
                      and bound == win._value_read_context(),
                      "value states: product reload binds the read context again")
                win.writable = kept["writable"]
                win.rows["SEN"].set_upper(*kept["upper"])
                check(win.device_values == kept["device_values"],
                      "value states: product reload restores the original observed values")
                # The context the product reload just made and checked, not
                # the one from before the step: its counters are gone
                put_tile_states(win, (*kept["states"], bound))
                for k, row in win.rows.items():
                    if row.get() != kept["shown"][k]:
                        row.set(kept["shown"][k])
                    row.set_baseline(kept["baselines"][k])
                for path, ownership in owned.items():
                    if ownership == "made" and plain_there(path):
                        path.unlink()           # made by this step, nothing else
                    elif os.path.lexists(path):
                        check(False, f"value states: not removed, not known as "
                                     f"its own: {path} ({ownership})")
                win._set_active_preset(*kept["active"])
                win._preset_unwritten = kept["unwritten"]
                win._preset_slot, win._slot_presets = kept["slot"][0], dict(kept["slot"][1])
                win._display_shown = kept["display"][1]
                for tick in ("plug_tick", "caps_tick"):
                    if kept[tick] is None:
                        vars(win).pop("_" + tick, None)
                    else:
                        setattr(win, "_" + tick, kept[tick])
            finally:
                for name in reversed(put):
                    delattr(win, name)
        check(window_module.write_tuning is real_write
              and window_module.display.write is real_display
              and window_module.tuning_identity is real_identity
              and all(getattr(getattr(win, n), "__func__", None) is getattr(TunerWindow, n)
                      for n in names),
              "value states: every stand-in taken away again")
        after = state()
        check(after == kept and not win.pending and not win._live_timer
              and win._values_expected is None and win._pending_preset is None,
              "value states: left as found: " + ", ".join(
                  k for k in kept if after[k] != kept[k]))
        check(win._still_bound() and after["read_bound"] and not win.pending
              and not win._live_timer and win._values_expected is None
              and win._pending_preset is None,
              "value states: read binding valid and nothing waiting after the cleanup")
    yield "value states", value_states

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
            # The roles with the state they were read in, as the window holds them
            win.axis_roles, _hidden, win.axes_loaded = config.read_axis_roles()
            win.relocalize()
            win._announce_update()
            check(win.slot_names == {1: "Race"} and win.slot_count == 5,
                  f"usable slot names kept, 5 slots: {win.slot_names} {win.slot_count}")
            check(win.games_page.key_row.get_text() == "", "a key that is no text is none")
            check(old_page.replaced and old_page.retired
                  and not win.games_page.replaced and not win.games_page.retired,
                  "the Games page before the rebuild no longer saves")
        finally:
            for f, content in kept.items():
                if content is None:
                    f.unlink(missing_ok=True)
                else:
                    f.write_bytes(content)
            theme.apply()
            # The roles with the state they were read in, as the window holds them
            win.axis_roles, _hidden, win.axes_loaded = config.read_axis_roles()
            win.relocalize()
    yield "damaged settings", damaged_settings

    # -- JSON-3b.2c: settings files that can't be saved ------------------------
    # An unusable file is never written; a change needing it is refused
    # before anything of it happens; a dialog once per file and state (none
    # for automatic writes), a message each time; held data read from a
    # file that couldn't be used (or was missing) is read again, not saved.
    def j3c_keep():
        """The four settings files as they are, to put back."""
        return {f: f.read_bytes() if f.exists() else None
                for f in (config.APP_SETTINGS_FILE, config.GAMES_FILE,
                          config.AXES_FILE, config.SLOT_NAMES_FILE)}

    def j3c_put_back(kept):
        close_dialogs(win)
        for f, content in kept.items():
            if content is None:
                f.unlink(missing_ok=True)
            else:
                f.write_bytes(content)
        win.games_page.reload()
        win.games_page.refresh()
        win.axis_roles, win.roles_before_hidden, win.axes_loaded = \
            config.read_axis_roles()
        win._rebuild_axes_list()

    def j3c_heading():
        d = win.get_visible_dialog()
        return d.get_heading() if isinstance(d, Adw.AlertDialog) else None

    def j3c_toast():
        return win._toast_text.get_label() if win._toast is not None else None

    def j3c_covers():
        folder = config.CUSTOM_COVER_DIR
        return sorted((p.name, p.read_bytes()) for p in folder.iterdir()) \
            if folder.is_dir() else []

    def j3c_bin_files():
        folder = config.CONFIG_DIR / "trash"
        return ({path.name: (path.read_bytes(), config.import_target(path))
                 for path in folder.iterdir()} if folder.is_dir() else {})

    def games_refused():
        """games.json can't be used: nothing changes, also not in the bin or
        of the pictures; told by a dialog once and a message each time."""
        kept = j3c_keep()
        page = win.games_page
        picture = scratch / "j3c.png"
        picture.write_bytes(tiny_png())
        copied = None               # the copy of the picture made here
        covers_at_start = set(name for name, _data in j3c_covers())
        bin_at_start = j3c_bin_files()
        try:
            close_dialogs(win)
            config.GAMES_FILE.parent.mkdir(parents=True, exist_ok=True)
            config.GAMES_FILE.write_text("[]")
            page.reload()
            page._add("j3c:1", "J3C One")
            game = [g for g in page.games if g["game"] == "j3c:1"][0]
            check(page.set_cover(game, str(picture)) and page.loaded == config.OK,
                  "j3c: a game with a picture, saved")
            copied = config.game_cover_path(game)
            games_before = [dict(g) for g in page.games]
            broken = b'[{"game": "j3c:1"'
            config.GAMES_FILE.write_bytes(broken)
            bin_before, covers_before = trash.items("game"), j3c_covers()
            page._remove_games([game])
            check(config.GAMES_FILE.read_bytes() == broken
                  and trash.items("game") == bin_before
                  and j3c_covers() == covers_before and page.games == games_before,
                  "j3c: deleting a game stops before the bin and the pictures")
            check(j3c_heading() == "Settings Not Saved"
                  and j3c_toast() == "Not saved: games.json couldn't be written.",
                  f"j3c: told once by a dialog: {j3c_heading()} {j3c_toast()}")
            close_dialogs(win)
            win._notify("Other")
            page._remove_cover(game)
            page.set_cover(game, str(picture))
            page._set_auto(game, False)
            page._add("j3c:2", "J3C Two")
            check(config.GAMES_FILE.read_bytes() == broken
                  and j3c_covers() == covers_before and page.games == games_before
                  and j3c_heading() is None
                  and j3c_toast() == "Not saved: games.json couldn't be written.",
                  f"j3c: refused again, a message, no second dialog: {j3c_heading()}")
            # Read while it couldn't be used, repaired meanwhile: read again,
            # the change not made
            page.reload()
            check(page.games == [] and page.loaded == config.UNUSABLE,
                  "j3c: read as unusable")
            repaired = b'[{"game": "j3c:r", "name": "J3C Repaired"}]'
            config.GAMES_FILE.write_bytes(repaired)
            page._add("j3c:3", "J3C Three")
            check(config.GAMES_FILE.read_bytes() == repaired
                  and [g["game"] for g in page.games] == ["j3c:r"]
                  and page.loaded == config.OK
                  and j3c_toast() == "Not saved: games.json changed meanwhile and "
                                     "was read again. Please make the change again.",
                  f"j3c: read again after a repair: {page.games} {j3c_toast()}")
            page._add("j3c:3", "J3C Three")
            check([g["game"] for g in config.load_games()] == ["j3c:r", "j3c:3"],
                  "j3c: made again, saved")
            # Missing when read, there now
            config.GAMES_FILE.unlink()
            page.reload()
            made = b'[{"game": "j3c:m", "name": "J3C Made"}]'
            config.GAMES_FILE.write_bytes(made)
            page._add("j3c:4", "J3C Four")
            check(config.GAMES_FILE.read_bytes() == made
                  and [g["game"] for g in page.games] == ["j3c:m"],
                  "j3c: missing when read, made meanwhile: not written over")
            close_dialogs(win)
            # Checked before, failing when written: the games as before
            page._add("j3c:5", "J3C Five")
            five = [g for g in page.games if g["game"] == "j3c:5"][0]
            saved = config.GAMES_FILE.read_bytes()
            real_write = config.write_file

            def disk_full(path, data):
                if pathlib.Path(path) == config.GAMES_FILE:
                    raise OSError(28, "No space left on device")
                return real_write(path, data)
            config.write_file = disk_full
            try:
                page._set_auto(five, False)
            finally:
                config.write_file = real_write
            check(config.GAMES_FILE.read_bytes() == saved
                  and [g["auto"] for g in page.games if g["game"] == "j3c:5"] == [True]
                  and j3c_toast() == "Not saved: games.json couldn't be written.",
                  f"j3c: a failed write: the game as before {page.games}")

            def on_full_disk(action):
                """action() while games.json can't be written."""
                config.write_file = disk_full
                try:
                    return action()
                finally:
                    config.write_file = real_write

            def new_bin_files(before):
                return {name: pair for name, pair in j3c_bin_files().items()
                        if name not in before}

            def by_id(game_id):
                return next(g for g in page.games if g["game"] == game_id)

            check(page.set_cover(five, str(picture)) and page._listed(five),
                  "j3c: five with a picture, saved")
            five_cover = config.game_cover_path(five)
            five_original = five_cover.read_bytes(), config.import_target(five_cover)
            page._add("j3c:5b", "J3C Five B")
            five_b = by_id("j3c:5b")
            saved = config.GAMES_FILE.read_bytes()
            bin_before, covers_before = j3c_bin_files(), j3c_covers()
            marker = object()
            five_b["extra"] = marker
            expect_error("Could not delete game: can't be written: Object of type object "
                         "is not JSON serializable")
            page._remove_games([five])
            check(config.GAMES_FILE.read_bytes() == saved and j3c_bin_files() == bin_before
                  and j3c_covers() == covers_before and page._listed(five)
                  and five_b.get("extra") is marker,
                  "j3c: invalid remaining list stops deletion before any publication")
            five_b.pop("extra")
            close_dialogs(win)

            page._add("j3c:prefix", "J3C Prepared")
            prefix = by_id("j3c:prefix")
            rest = [dict(g) for g in page.games if g is not prefix]
            before_prefix = j3c_bin_files()
            prepare = trash.prepare_game

            def prepare_prefix(game, reserved):
                if game is five_b:
                    raise trash.Error("synthetic preparation refusal")
                return prepare(game, reserved)

            expect_error("Could not delete game: synthetic preparation refusal")
            trash.prepare_game = prepare_prefix
            try:
                page._remove_games([prefix, five_b])
            finally:
                trash.prepare_game = prepare
            entries = new_bin_files(before_prefix)
            check(page.games == rest == config.load_games()
                  and config.GAMES_FILE.read_bytes() == config.prepare_games(rest)
                  and len(entries) == 1
                  and json.loads(next(iter(entries.values()))[0])["game"] == prefix
                  and all(j3c_bin_files().get(k) == v for k, v in before_prefix.items())
                  and (five_cover.read_bytes(), config.import_target(five_cover)) == five_original,
                  "j3c: only the precisely prepared prefix is removed")
            close_dialogs(win)

            saved = config.GAMES_FILE.read_bytes()
            bin_before = j3c_bin_files()
            on_full_disk(lambda: page._remove_games([five]))
            copies = new_bin_files(bin_before)
            check(config.GAMES_FILE.read_bytes() == saved and page.games == config.load_games()
                  and len(copies) == 2 and j3c_covers() == covers_before
                  and all(j3c_bin_files().get(k) == v for k, v in bin_before.items())
                  and [pair[0] for name, pair in copies.items() if ".cover." in name]
                  == [five_original[0]]
                  and (five_cover.read_bytes(), config.import_target(five_cover)) == five_original
                  and j3c_toast().startswith("Deletion not confirmed in games.json."),
                  "j3c: a settings refusal keeps the original and the published pair")
            close_dialogs(win)

            five, five_b = by_id("j3c:5"), by_id("j3c:5b")
            changed = [dict(g) for g in page.games]
            replacement = next(g for g in changed if g["game"] == "j3c:5")
            replacement.update(name="J3C Changed", preset="Changed.json", auto=False,
                               steamgriddb=7005)
            changed_bytes = config.prepare_games(changed)

            def save_other_data(path, data):
                if pathlib.Path(path) == config.GAMES_FILE:
                    real_write(path, changed_bytes)
                    return disk_full(path, data)
                return real_write(path, data)

            bin_before = j3c_bin_files()
            config.write_file = save_other_data
            try:
                page._remove_games([five, five_b])
            finally:
                config.write_file = real_write
            copies = new_bin_files(bin_before)
            original_games = [json.loads(pair[0])["game"] for n, pair in copies.items()
                              if n.endswith(".json")]
            check(config.GAMES_FILE.read_bytes() == changed_bytes
                  and page.games == config.load_games() == changed
                  and {g["game"]: g for g in original_games} == {
                      five["game"]: five, five_b["game"]: five_b}
                  and len(copies) == 3 and j3c_covers() == covers_before
                  and (five_cover.read_bytes(), config.import_target(five_cover)) == five_original
                  and all(j3c_bin_files().get(k) == v for k, v in bin_before.items())
                  and j3c_toast().startswith("Deletion not confirmed in games.json."),
                  "j3c: same ID with different saved data leaves the original trash pair")
            close_dialogs(win)

            five, five_b = by_id("j3c:5"), by_id("j3c:5b")
            before_unreadable = [dict(g) for g in page.games]
            bin_before = j3c_bin_files()

            def change_then_fail(path, data):
                if pathlib.Path(path) == config.GAMES_FILE:
                    for name in new_bin_files(bin_before):
                        if ".cover." in name:
                            (config.CONFIG_DIR / "trash" / name).write_bytes(b"changed meanwhile")
                    real_write(path, broken)
                    return disk_full(path, data)
                return real_write(path, data)

            config.write_file = change_then_fail
            try:
                page._remove_games([five, five_b])
            finally:
                config.write_file = real_write
            copies = new_bin_files(bin_before)
            check(config.GAMES_FILE.read_bytes() == broken and page.loaded == config.UNUSABLE
                  and page.games == before_unreadable and len(copies) == 3
                  and [pair[0] for n, pair in copies.items() if ".cover." in n]
                  == [b"changed meanwhile"]
                  and (five_cover.read_bytes(), config.import_target(five_cover)) == five_original
                  and all(j3c_bin_files().get(k) == v for k, v in bin_before.items())
                  and j3c_toast().startswith("Deletion not confirmed in games.json."),
                  "j3c: unreadable storage and changed trash cover stop all cleanup")
            close_dialogs(win)
            real_write(config.GAMES_FILE, saved)
            page.reload()
            five, five_b = by_id("j3c:5"), by_id("j3c:5b")
            # Put back from the bin: the bin keeps it until it is saved here
            five_bytes = five_cover.read_bytes()
            bin_before = trash.items("game")
            page._remove_games([five])
            new_items = [i["id"] for i in trash.items("game") if i not in bin_before]
            check(len(new_items) == 1 and not page._listed(five)
                  and not five_cover.exists(),
                  "j3c: five deleted, its picture in the bin")
            item = new_items[0] if new_items else "none"

            def bin_files():
                return {name: pair for name, pair in j3c_bin_files().items()
                        if name.startswith(item + ".")}

            held_bin, saved = bin_files(), config.GAMES_FILE.read_bytes()
            covers_before = j3c_covers()
            bin_before = j3c_bin_files()
            five_b["extra"] = marker
            expect_error("Could not restore game: can't be written: Object of type object "
                         "is not JSON serializable")
            check(page.restore(item) is False and j3c_bin_files() == bin_before
                  and j3c_covers() == covers_before and config.GAMES_FILE.read_bytes() == saved
                  and five_b.get("extra") is marker,
                  "j3c: invalid restore list stops before the cover publication")
            five_b.pop("extra")
            close_dialogs(win)

            done = on_full_disk(lambda: page.restore(item))
            new_covers = dict(j3c_covers()).keys() - dict(covers_before).keys()
            check(done is False and bin_files() == held_bin and len(held_bin) == 2
                  and j3c_bin_files() == bin_before and len(new_covers) == 1
                  and [dict(j3c_covers())[name] for name in new_covers] == [five_bytes]
                  and config.GAMES_FILE.read_bytes() == saved
                  and page.games == config.load_games()
                  and all(g["game"] != "j3c:5" for g in page.games)
                  and j3c_toast().startswith("Restore not confirmed in games.json.")
                  and all(name in j3c_toast() for name in new_covers),
                  "j3c: failed restore keeps the source and confirmed cover copy")
            close_dialogs(win)

            redirected = {}

            def save_with_another_cover_reference(path, data):
                if pathlib.Path(path) == config.GAMES_FILE:
                    changed = json.loads(data)
                    cover = next(g["cover"] for g in changed if g["game"] == "j3c:5")
                    other = next(g for g in changed if g["game"] == "j3c:5b")
                    other["cover"] = cover
                    remaining = [g for g in changed if g["game"] != "j3c:5"]
                    file = config.CUSTOM_COVER_DIR / cover
                    redirected.update(file=file, identity=config.import_target(file),
                                      data=config.prepare_games(remaining))
                    real_write(path, redirected["data"])
                    return disk_full(path, data)
                return real_write(path, data)

            config.write_file = save_with_another_cover_reference
            try:
                done = page.restore(item)
            finally:
                config.write_file = real_write
            file = redirected["file"]
            check(done is False and j3c_bin_files() == bin_before
                  and file.read_bytes() == five_bytes and config.import_target(file) == redirected["identity"]
                  and config.GAMES_FILE.read_bytes() == redirected["data"]
                  and page.games == config.load_games()
                  and by_id("j3c:5b").get("cover") == file.name
                  and all(g["game"] != "j3c:5" for g in page.games)
                  and file.name in j3c_toast(),
                  "j3c: a cover referenced by the actual saved list is kept after failure")
            close_dialogs(win)
            real_write(config.GAMES_FILE, saved)
            page.reload()
            def stored(game_id):
                return [g for g in config.load_games() if g["game"] == game_id]
            check(page.restore(item) and bin_files() == {}
                  and [g.get("cover") for g in stored("j3c:5")]
                  == [g.get("cover") for g in page.games if g["game"] == "j3c:5"]
                  and config.game_cover_path(stored("j3c:5")[0]).read_bytes()
                  == five_bytes,
                  "j3c: put back and written: with its picture, out of the bin")
            # Written, but the item can't be taken out: back, told
            back = [g for g in page.games if g["game"] == "j3c:5"][0]
            bin_before = trash.items("game")
            page._remove_games([back])
            new_items = [i["id"] for i in trash.items("game") if i not in bin_before]
            real_drop_item = trash.drop_item
            trash.drop_item = lambda _found: trash.Removal.KEPT
            try:
                done = bool(new_items) and page.restore(new_items[0])
            finally:
                trash.drop_item = real_drop_item
            check(done is True and len(stored("j3c:5")) == 1
                  and new_items[0] in [i["id"] for i in trash.items("game")]
                  and settle(lambda: j3c_toast() == "“J3C Five” is back, and in "
                                                    "the trash as well", 2),
                  f"j3c: back, not out of the bin: told {j3c_toast()}")
            # Without a picture
            bin_before = trash.items("game")
            five_b = by_id("j3c:5b")
            page._remove_games([five_b])
            new_items = [i["id"] for i in trash.items("game") if i not in bin_before]
            check(len(new_items) == 1 and page.restore(new_items[0])
                  and "cover" not in stored("j3c:5b")[0]
                  and new_items[0] not in [i["id"] for i in trash.items("game")],
                  "j3c: put back without a picture")
            # BETA5-4b.3b: a game that can't be stored is refused before
            # anything is made: it stays, the bin and the pictures as they were
            odd = {"game": "j3c:odd", "name": "J3C Odd" + chr(0xD800),
                   "preset": None, "auto": True}
            page.games.append(odd)
            saved, bin_before = config.GAMES_FILE.read_bytes(), trash.items("game")
            covers_before = j3c_covers()
            expect_error("Could not delete game: the game's data is incomplete "
                         "or can't be stored")
            page._remove_games([odd])
            check(page._listed(odd) and config.GAMES_FILE.read_bytes() == saved
                  and trash.items("game") == bin_before
                  and j3c_covers() == covers_before
                  and j3c_heading() == "Could not delete game",
                  f"j3c: a game that can't be stored: refused, nothing made {j3c_heading()}")
            close_dialogs(win)
            page.games.remove(odd)
            # A picture that is a link is never read, copied or removed
            link = config.CUSTOM_COVER_DIR / "j3c-link.png"
            page._add("j3c:link", "J3C Link")
            linked = [g for g in page.games if g["game"] == "j3c:link"][0]
            linked["cover"] = link.name
            link.symlink_to(picture)
            held = picture.read_bytes()
            saved, bin_before = config.GAMES_FILE.read_bytes(), trash.items("game")
            covers_before = j3c_covers()
            expect_error("Could not delete game: the picture j3c-link.png is a "
                         "link or no regular file; the game was kept")
            page._remove_games([linked])
            check(page._listed(linked) and link.is_symlink() and link.readlink() == picture
                  and picture.read_bytes() == held
                  and config.GAMES_FILE.read_bytes() == saved
                  and trash.items("game") == bin_before
                  and j3c_covers() == covers_before
                  and j3c_heading() == "Could not delete game",
                  f"j3c: a picture that is a link: refused, nothing touched {j3c_heading()}")
            close_dialogs(win)
            link.unlink()
            linked.pop("cover")
            # Both deletions were written. A dependent trash copy changed after saving.
            page._add("j3c:pic", "J3C Pic")
            page._add("j3c:picb", "J3C Pic B")
            pic, dependent = by_id("j3c:pic"), by_id("j3c:picb")
            page.set_cover(pic, str(picture))
            dependent["cover"] = pic["cover"]
            page._save()
            pic_cover = config.CUSTOM_COVER_DIR / pic["cover"]
            pic_held = pic_cover.read_bytes(), config.import_target(pic_cover)
            before_shared = j3c_bin_files()
            real_save = config.save_prepared_games

            def save_then_tamper(*args, **kwargs):
                written = real_save(*args, **kwargs)
                for name, pair in new_bin_files(before_shared).items():
                    if name.endswith(".json"):
                        entry = json.loads(pair[0])
                        if entry["game"]["game"] == dependent["game"]:
                            damaged = config.CONFIG_DIR / "trash" / entry["cover"]
                            damaged.write_bytes(b"changed after the save")
                            error = OSError(errno.ESTALE, "the observed file changed", str(damaged))
                            expect_error("Deletion Not Confirmed: The games are no longer listed. "
                                         "Their original pictures were left in place where "
                                         f"available, and no Undo was offered: {error}")
                return written

            win._notify("Other")
            config.save_prepared_games = save_then_tamper
            try:
                page._remove_games([pic, dependent])
            finally:
                config.save_prepared_games = real_save
            shared_copies = new_bin_files(before_shared)
            check(page.games == config.load_games()
                  and all(g["game"] not in ("j3c:pic", "j3c:picb") for g in page.games)
                  and len(shared_copies) == 4
                  and sorted(pair[0] for n, pair in shared_copies.items() if ".cover." in n)
                  == sorted([pic_held[0], b"changed after the save"])
                  and (pic_cover.read_bytes(), config.import_target(pic_cover)) == pic_held
                  and all(j3c_bin_files().get(k) == v for k, v in before_shared.items())
                  and j3c_toast() == "Other"
                  and j3c_heading() == "Deletion Not Confirmed",
                  "j3c: one uncertain dependent copy keeps the shared original and disables Undo")
            close_dialogs(win)

            def delete_with_undo(game):
                """The messages _remove_games() gave instead of showing them."""
                told, real_notify = [], win._notify
                win._notify = lambda *a, **k: told.append(a)
                try:
                    page._remove_games([game])
                finally:
                    win._notify = real_notify
                return told
            # Undo is bound to the very entry made: that one is put back; another
            # one there by then (same text, another file) is refused
            page._add("j3c:undo", "J3C Undo")
            um = [g for g in page.games if g["game"] == "j3c:undo"][0]
            page.set_cover(um, str(picture))
            told = delete_with_undo(um)
            check(len(told) == 1 and tuple(told[0][:2]) == ("“J3C Undo” deleted", "Undo")
                  and not page._listed(um),
                  f"j3c: deleted: Undo offered {[t[0] for t in told]}")
            told[0][2]()
            came_back = [g for g in page.games if g["game"] == "j3c:undo"]
            check(len(came_back) == 1 and config.game_cover_path(came_back[0]) is not None
                  and config.game_cover_path(came_back[0]).read_bytes() == picture.read_bytes()
                  and all(i["name"] != "J3C Undo" for i in trash.items("game")),
                  "j3c: Undo of the very entry made: put back with its picture")

            done_before = config.GAMES_FILE.read_bytes(), j3c_bin_files(), j3c_covers()
            restore = page.restore

            def should_not_restore(_item):
                raise AssertionError("an Undo action can only be used once")

            page.restore = should_not_restore
            try:
                told[0][2]()
            finally:
                page.restore = restore
            check((config.GAMES_FILE.read_bytes(), j3c_bin_files(), j3c_covers()) == done_before,
                  "j3c: a second invocation of Undo does nothing")

            told = delete_with_undo(came_back[0])
            [undo_id] = [i["id"] for i in trash.items("game") if i["name"] == "J3C Undo"]
            undo_entry = config.CONFIG_DIR / "trash" / f"{undo_id}.json"

            row = next(i for i in trash.items("game") if i["id"] == undo_id)
            config.write_file(undo_entry, undo_entry.read_bytes())    # another file
            held_entry = undo_entry.read_bytes(), config.file_seen(undo_entry)
            saved, covers_before = config.GAMES_FILE.read_bytes(), j3c_covers()
            changed_selection = "Could not restore game: the observed trash entry or its picture changed"
            expect_error(changed_selection)
            told[0][2]()
            check(all(g["game"] != "j3c:undo" for g in page.games)
                  and config.GAMES_FILE.read_bytes() == saved
                  and (undo_entry.read_bytes(), config.file_seen(undo_entry)) == held_entry
                  and j3c_covers() == covers_before
                  and j3c_heading() == "Could not restore game",
                  f"j3c: Undo of another entry: refused, nothing changed {j3c_heading()}")
            close_dialogs(win)
            held = j3c_bin_files()
            expect_error(changed_selection)
            win._restore_from_trash(row)
            check(j3c_bin_files() == held and j3c_covers() == covers_before
                  and config.GAMES_FILE.read_bytes() == saved
                  and all(g["game"] != "j3c:undo" for g in page.games),
                  "j3c: a replaced entry cannot be restored from its stale dialog row")
            close_dialogs(win)

            for change in ("replaced", "removed", "mtime restored"):
                game_id = f"j3c:{change}"
                page._add(game_id, f"J3C {change}")
                candidate = by_id(game_id)
                page.set_cover(candidate, str(picture))
                before = j3c_bin_files()
                told = delete_with_undo(candidate)
                new = new_bin_files(before)
                cover_name = next(name for name in new if ".cover." in name)
                cover = config.CONFIG_DIR / "trash" / cover_name
                prior = cover.stat()
                if change == "replaced":
                    config.write_file(cover, cover.read_bytes())
                    assert cover.stat().st_ino != prior.st_ino
                elif change == "removed":
                    cover.unlink()
                else:
                    raw = cover.read_bytes()
                    cover.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
                    os.utime(cover, ns=(prior.st_atime_ns, prior.st_mtime_ns))
                    now = cover.stat()
                    assert (now.st_ino, now.st_size, now.st_mtime_ns) == (
                        prior.st_ino, prior.st_size, prior.st_mtime_ns)
                unchanged = config.GAMES_FILE.read_bytes(), j3c_bin_files(), j3c_covers()
                expect_error(changed_selection)
                told[0][2]()
                check(all(g["game"] != game_id for g in page.games)
                      and (config.GAMES_FILE.read_bytes(), j3c_bin_files(), j3c_covers())
                      == unchanged,
                      f"j3c: Undo refuses its {change} cover and preserves all files")
                close_dialogs(win)

            # A picture already gone from the bin: back without one, told
            page._add("j3c:gone", "J3C Gone")
            gone = [g for g in page.games if g["game"] == "j3c:gone"][0]
            page.set_cover(gone, str(picture))
            bin_before = trash.items("game")
            page._remove_games([gone])
            [gone_id] = [i["id"] for i in trash.items("game") if i not in bin_before]
            for p in (config.CONFIG_DIR / "trash").glob(f"{gone_id}.cover*"):
                p.unlink()
            check(page.restore(gone_id) and [g.get("cover") for g in stored("j3c:gone")] == [None]
                  and gone_id not in [i["id"] for i in trash.items("game")]
                  and settle(lambda: j3c_toast() == "“J3C Gone” is back without its "
                                                    "picture: it was missing in the trash", 2),
                  f"j3c: back without the picture it lacked: told {j3c_toast()}")
            # A picture another game still uses stays; the bin holds its copy
            page._add("j3c:sa", "J3C Share A")
            page._add("j3c:sb", "J3C Share B")
            share_a = [g for g in page.games if g["game"] == "j3c:sa"][0]
            share_b = [g for g in page.games if g["game"] == "j3c:sb"][0]
            page.set_cover(share_a, str(picture))
            share_b["cover"] = share_a["cover"]
            page._save()
            shared_name = share_a["cover"]
            shared = config.CUSTOM_COVER_DIR / shared_name
            before = j3c_bin_files()
            told = delete_with_undo(share_a)
            copies = [pair[0] for n, pair in new_bin_files(before).items() if ".cover." in n]
            check(len(told) == 1 and told[0][1] == "Undo"
                  and told[0][0] == ("“J3C Share A” deleted Pictures still used by other games "
                                     f"were kept: {shared_name}.")
                  and shared.is_file() and shared.read_bytes() == picture.read_bytes()
                  and [g["game"] for g in page.games if g.get("cover") == shared_name]
                  == ["j3c:sb"] and copies == [picture.read_bytes()],
                  f"j3c: a picture still used stays, its copy in the bin {[t[0] for t in told]}")
            # Missing when read, still missing, writing fails: not read again
            config.GAMES_FILE.unlink()
            page.reload()
            on_full_disk(lambda: page._add("j3c:6", "J3C Six"))
            check(not config.GAMES_FILE.exists() and page.games == []
                  and page.loaded == config.MISSING
                  and j3c_toast() == "Not saved: games.json couldn't be written.",
                  f"j3c: still missing, a failed write: not read again {j3c_toast()}")
            # Read as it is, unusable since: held so; repaired: read again
            config.GAMES_FILE.write_text('[{"game": "j3c:7", "name": "J3C Seven"}]')
            page.reload()
            seven = page.games[0]
            config.GAMES_FILE.write_bytes(broken)
            page._set_auto(seven, False)
            check(page.loaded == config.UNUSABLE and seven["auto"] is True
                  and config.GAMES_FILE.read_bytes() == broken,
                  f"j3c: found unusable, held so: {page.loaded}")
            mended = b'[{"game": "j3c:8", "name": "J3C Eight"}]'
            config.GAMES_FILE.write_bytes(mended)
            page._set_auto(seven, False)
            check(config.GAMES_FILE.read_bytes() == mended
                  and [g["game"] for g in page.games] == ["j3c:8"]
                  and page.loaded == config.OK and not page._listed(seven)
                  and j3c_toast() == "Not saved: games.json changed meanwhile and "
                                     "was read again. Please make the change again.",
                  f"j3c: repaired: read again first {page.games} {j3c_toast()}")
            close_dialogs(win)
            # A picture replaced or removed, not written: the old one kept,
            # the same suffix or another; written: the old one goes then
            page._add("j3c:9", "J3C Nine")
            nine = [g for g in page.games if g["game"] == "j3c:9"][0]
            first = scratch / "j3c-first.png"
            first.write_bytes(tiny_png(b"j3c first"))
            check(page.set_cover(nine, str(first)), "j3c: nine with a picture")
            nine_held, saved = dict(nine), config.GAMES_FILE.read_bytes()
            covers_before = j3c_covers()
            same = scratch / "j3c-same.png"
            same.write_bytes(tiny_png(b"j3c same suffix"))
            other = scratch / "j3c-other"           # no suffix: ".img"
            other.write_bytes(tiny_png(b"j3c other suffix"))
            for source in (same, other):
                done = on_full_disk(lambda: page.set_cover(nine, str(source)))
                check(done is False and nine == nine_held and page._listed(nine)
                      and j3c_covers() == covers_before
                      and config.GAMES_FILE.read_bytes() == saved
                      and j3c_toast() == "Not saved: games.json couldn't be written.",
                      f"j3c: replacing, not written ({source.name}): the old "
                      f"picture kept {j3c_toast()}")
            on_full_disk(lambda: page._remove_cover(nine))
            check(nine == nine_held and j3c_covers() == covers_before
                  and config.GAMES_FILE.read_bytes() == saved
                  and j3c_toast() == "Not saved: games.json couldn't be written.",
                  f"j3c: removing, not written: the picture kept {j3c_toast()}")
            # A game held from before, the same as a listed one: nothing done
            stale = dict(nine)
            bin_before = trash.items("game")
            win._notify("Other")
            check(page.set_cover(stale, str(same)) is False
                  and page._remove_games([stale]) is None
                  and j3c_covers() == covers_before
                  and trash.items("game") == bin_before
                  and config.GAMES_FILE.read_bytes() == saved
                  and j3c_toast() == "Could not save the picture",
                  f"j3c: a game held from before: nothing changes {j3c_toast()}")
            def nine_stored():
                return [g for g in config.load_games() if g["game"] == "j3c:9"][0]
            old = config.game_cover_path(nine)
            check(page.set_cover(nine, str(same)) and not old.exists()
                  and config.game_cover_path(nine).read_bytes()
                  == tiny_png(b"j3c same suffix")
                  and nine_stored().get("cover") == nine["cover"],
                  "j3c: replaced and written: the old picture gone")
            new = config.game_cover_path(nine)
            check(page._remove_cover(nine) is None and not new.exists()
                  and "cover" not in nine_stored(),
                  "j3c: removed and written: the picture gone")

            # BETA5-4b.3d.1: what the bin tells after a restore whose cleanup
            # is not complete. restore(), drop_item() and the message are the
            # product's own; only a file system operation is made to fail.
            def restore_with_picture(game_id, name):
                """A game with a picture, deleted into the bin: its item id,
                the bin as it was then, the picture's bytes, the game."""
                page._add(game_id, name)
                added = by_id(game_id)
                check(page.set_cover(added, str(picture)), f"j3c: {name}: a picture")
                cover_bytes = config.game_cover_path(added).read_bytes()
                game_before = dict(added)
                before = trash.items("game")
                page._remove_games([added])
                made = [i["id"] for i in trash.items("game") if i not in before]
                item_id = made[0] if len(made) == 1 else "none"
                files = {n: v for n, v in j3c_bin_files().items()
                         if n.startswith(item_id + ".")}
                check(len(made) == 1 and len(files) == 2 and not page._listed(added)
                      and sum(".cover." in n for n in files) == 1,
                      f"j3c: {name}: deleted, the entry and its picture in the bin")
                return item_id, j3c_bin_files(), cover_bytes, game_before

            def back_with_picture(game_id, game_before, cover_bytes):
                """Whether the game is stored and listed as before, with its
                picture's bytes: its data, memory and file."""
                kept_game = [g for g in config.load_games() if g["game"] == game_id]
                data = {k: v for k, v in game_before.items() if k != "cover"}
                return (len(kept_game) == 1 and kept_game[0].get("cover") is not None
                        and {k: v for k, v in kept_game[0].items() if k != "cover"} == data
                        and page.games == config.load_games()
                        and by_id(game_id).get("cover") == kept_game[0]["cover"]
                        and config.game_cover_path(kept_game[0]).read_bytes() == cover_bytes)

            # A: the picture of the entry is removed, then the entry's own
            # unlink fails (the relative unlink in the bin folder): PARTIAL
            part_id, all_before, part_bytes, part_game = restore_with_picture(
                "j3c:partial", "J3C Partial")
            envelope = [n for n in all_before
                        if n.startswith(part_id + ".") and ".cover." not in n]
            refused = []
            real_unlink = os.unlink

            def refuse_entry(name, *, dir_fd=None):
                if dir_fd is not None and name in envelope:
                    refused.append((name, os.path.samestat(
                        os.fstat(dir_fd), (config.CONFIG_DIR / "trash").stat())))
                    raise OSError(errno.EIO, "synthetic entry unlink failure")
                return real_unlink(name, dir_fd=dir_fd)

            os.unlink = refuse_entry
            try:
                done = page.restore(part_id)
            finally:
                os.unlink = real_unlink
            check(done is True and len(envelope) == 1
                  and refused == [(envelope[0], True)]
                  and back_with_picture("j3c:partial", part_game, part_bytes)
                  and j3c_bin_files() == {n: v for n, v in all_before.items()
                                          if ".cover." not in n or not
                                          n.startswith(part_id + ".")}
                  and settle(lambda: j3c_toast() == "“J3C Partial” is back. The "
                                     "trash picture was removed, but cleanup of "
                                     "the entry could not be confirmed.", 2),
                  f"j3c: restored, the entry not removed: told as partial {j3c_toast()}")
            close_dialogs(win)

            # B: cleanup can't be confirmed: the picture in the bin changed
            # just before drop_item() looked at it (the closest that can be
            # made without replacing it: between the last confirmation of the
            # restore and the cleanup's own check); nothing is removed
            kept_id, all_before, kept_bytes, kept_game = restore_with_picture(
                "j3c:unconfirmed", "J3C Unconfirmed")
            kept_cover = [n for n in all_before
                          if n.startswith(kept_id + ".") and ".cover." in n]
            real_drop = trash.drop_item
            changed_bytes = b"changed before the cleanup"

            def change_then_drop(found):
                found.reference.cover.path.write_bytes(changed_bytes)
                return real_drop(found)

            trash.drop_item = change_then_drop
            try:
                done = page.restore(kept_id)
            finally:
                trash.drop_item = real_drop
            after = j3c_bin_files()
            check(done is True and len(kept_cover) == 1
                  and back_with_picture("j3c:unconfirmed", kept_game, kept_bytes)
                  and after.keys() == all_before.keys()
                  and after[kept_cover[0]][0] == changed_bytes
                  and all(after[n] == v for n, v in all_before.items()
                          if n != kept_cover[0])
                  and settle(lambda: j3c_toast() == "“J3C Unconfirmed” is back. "
                                     "Trash cleanup could not be confirmed.", 2)
                  and "in the trash as well" not in j3c_toast(),
                  f"j3c: restored, cleanup not confirmed: told so {j3c_toast()}")
            close_dialogs(win)
        finally:
            j3c_put_back(kept)
            if copied is not None:
                copied.unlink(missing_ok=True)
            for name, _data in j3c_covers():        # the pictures made here
                if name not in covers_at_start:
                    (config.CUSTOM_COVER_DIR / name).unlink(missing_ok=True)
            for name in j3c_bin_files().keys() - bin_at_start.keys():      # only this fixture's files
                (config.CONFIG_DIR / "trash" / name).unlink()
            win._trash_changed()
    yield "games.json can't be saved", games_refused

    def axes_and_names_refused():
        """axes.json and slot_names.json can't be used: roles and names stay
        as they are, not saved; roles read again once repaired."""
        kept = j3c_keep()
        key = "J3C Pedals:1"
        try:
            close_dialogs(win)
            config.AXES_FILE.parent.mkdir(parents=True, exist_ok=True)
            broken = b'{"J3C Pedals:1": '
            config.AXES_FILE.write_bytes(broken)
            win.axis_roles, win.roles_before_hidden, win.axes_loaded = \
                config.read_axis_roles()
            win._set_axis_role(key, "brake")
            check(config.AXES_FILE.read_bytes() == broken and key not in win.axis_roles
                  and win.axes_loaded == config.UNUSABLE
                  and j3c_heading() == "Settings Not Saved"
                  and j3c_toast() == "Not saved: axes.json couldn't be written.",
                  f"j3c: a role not set: {win.axis_roles} {j3c_heading()}")
            close_dialogs(win)
            config.AXES_FILE.write_text('{"J3C Pedals:2": "throttle"}')
            win._set_axis_role(key, "brake")
            check(win.axis_roles == {"J3C Pedals:2": "throttle"}
                  and win.axes_loaded == config.OK
                  and json.loads(config.AXES_FILE.read_text())
                  == {"J3C Pedals:2": "throttle"},
                  f"j3c: roles read again after a repair: {win.axis_roles}")
            win._set_axis_role(key, "brake")
            check(json.loads(config.AXES_FILE.read_text())
                  == {"J3C Pedals:2": "throttle", key: "brake"},
                  "j3c: set again, saved")
            close_dialogs(win)
            # Slot names
            if win.model is not None:
                names = dict(win.slot_names)
                broken = b'{"x": '
                config.SLOT_NAMES_FILE.write_bytes(broken)
                win._on_slot_name_changed(1, "J3C Slot")
                check(win.slot_names == names
                      and config.SLOT_NAMES_FILE.read_bytes() == broken
                      and win.slot_name_rows[1].has_css_class("error")
                      and j3c_toast() == "Not saved: slot_names.json couldn't be "
                                         "written.",
                      f"j3c: a slot name not taken as saved: {win.slot_names}")
                win.slot_name_rows[1].remove_css_class("error")
            else:
                check(False, "j3c: a wheelbase model for slot names")
        finally:
            j3c_put_back(kept)
    yield "axes.json and slot_names.json can't be saved", axes_and_names_refused

    def app_settings_refused():
        """app.json can't be used: an automatic write is only logged, one the
        user made told, also when it comes after one automatic; in the
        background kept until the window shows; switches show what is
        stored; folders not changed, presets not moved or deleted."""
        kept = j3c_keep()
        folder_a = config.preset_path("J3C A")
        folder_b = config.preset_path("J3C B")
        row = win.games_page.download_row
        win._desktop_notify = lambda *a: None
        try:
            close_dialogs(win)
            config.write_preset(folder_a, "J3C A", {"FF": 10}, "J3C Folder")
            config.write_preset(folder_b, "J3C B", {"FF": 20}, "J3C Folder")
            win._presets_changed()
            presets = {p: p.read_bytes() for p in (folder_a, folder_b)}
            config.APP_SETTINGS_FILE.write_bytes(b'{"layout": ')
            broken = config.APP_SETTINGS_FILE.read_bytes()
            check(config.set_setting("last_version", "0.0.1", automatic=True) is False
                  and j3c_heading() is None, "j3c: automatic: no dialog")
            check(config.set_setting("j3c", True) is False
                  and j3c_heading() == "Settings Not Saved",
                  "j3c: asked for after an automatic one: told")
            close_dialogs(win)
            # Switches show what is stored again (unusable: the default)
            row = win.games_page.download_row
            stored = bool(config.get_setting("download_covers", False))
            row.set_active(stored)
            row.set_active(not stored)
            check(row.get_active() == stored
                  and config.APP_SETTINGS_FILE.read_bytes() == broken,
                  "j3c: a switch that couldn't be saved shows what is stored")
            # Folders
            bin_before = trash.items("preset")
            win._new_folder("J3C Empty")
            check("J3C Empty" not in config.list_folders()
                  and j3c_toast() == "Not saved: app.json couldn't be written. "
                                     "Nothing was changed.",
                  f"j3c: an empty folder not made: {j3c_toast()}")
            win._rename_folder("J3C Folder", "J3C Renamed")
            win._delete_folder("J3C Folder")
            win._delete_presets([folder_a, folder_b], folder="J3C Folder")
            check({p: p.read_bytes() for p in presets} == presets
                  and trash.items("preset") == bin_before
                  and config.APP_SETTINGS_FILE.read_bytes() == broken
                  and j3c_heading() is None,
                  "j3c: renaming or deleting the folder stops before any preset")
            # A preset moved into a new folder: moved, the folder not kept
            win._set_preset_folder(folder_a, "J3C A", "J3C New")
            check(config.preset_folder(folder_a) == "J3C New"
                  and config.APP_SETTINGS_FILE.read_bytes() == broken
                  and j3c_toast() == "“J3C A” moved to “J3C New” · Its folder shows "
                                     "only while a preset is in it: app.json "
                                     "couldn't be written.",
                  f"j3c: moved, its folder not kept: {j3c_toast()}")
            # In the background: kept until the window shows
            config.APP_SETTINGS_FILE.write_bytes(b'{"layout": "full"')
            win.go_to_background(announce=False)
            config.set_setting("j3c", True)
            check(win._settings_waiting == ["app.json"] and j3c_heading() is None,
                  f"j3c: kept while in the background: {win._settings_waiting}")
            win.show_again()
            check(j3c_heading() == "Settings Not Saved" and not win._settings_waiting,
                  "j3c: told once the window shows")
            close_dialogs(win)
            config.set_setting("j3c", True)
            check(j3c_heading() is None, "j3c: the same refusal not told again")
            # Once repaired, written; a later refusal told again
            config.APP_SETTINGS_FILE.write_text("{}")
            check(config.set_setting("j3c", True), "j3c: written once repaired")
            config.APP_SETTINGS_FILE.write_bytes(b"[]")
            config.set_setting("j3c", None)
            check(j3c_heading() == "Settings Not Saved", "j3c: a new refusal told")
        finally:
            del win._desktop_notify
            j3c_put_back(kept)
            # The switch as stored again, without saving it
            look_prefs.show_stored(row, bool(config.get_setting("download_covers",
                                                                False)))
            for path in (folder_a, folder_b):
                path.unlink(missing_ok=True)
            win._presets_changed()
    yield "app.json can't be saved", app_settings_refused
    yield "j3c: the window listens", lambda: check(
        config._refusal_listener is not None, "j3c: a listener is set")

    def not_utf8():
        bad = config.CONFIG_DIR / "Latin.json"
        raw = b'{"name": "N\xfcrburgring", "values": {"FF": 50}}\r\n'
        before = trash.items("preset")
        bad.write_bytes(raw)
        try:
            win._presets_changed()
            win._delete_presets([bad])
            check(not bad.exists(), "a preset file that is no UTF-8 can be deleted")
            added = [i for i in trash.items("preset") if i not in before]
            check(len(added) == 1 and added[0]["name"] == "Latin"
                  and added[0]["reference"].path.suffix == ".preset-trash",
                  "Latin-1 preset in a concrete byte envelope")
            check(callable(win._toast_action), "Undo is offered for the removed source")
            win._on_toast_button(win._toast)
            check(bad.is_file() and bad.read_bytes() == raw and trash.items("preset") == before
                  and j3c_toast() == "Preset restored as “Latin.json”",
                  "Undo restores the exact Latin-1 bytes and names the file")
        finally:
            bad.unlink(missing_ok=True)
            win._presets_changed()
            win._trash_changed()
    yield "delete a file that is no UTF-8", not_utf8

    def folder_partly_deleted():
        """One confirmed removal, one refusal, and one unattempted member."""
        first, second, third = (config.preset_path(name) for name in ("Part A", "Part B", "Part C"))
        for path, value in ((first, 10), (second, 20), (third, 30)):
            config.write_preset(path, path.stem, {"FF": value}, "Partly")
        saved = {path: path.read_bytes() for path in (first, second, third)}
        before = trash.items("preset")
        win._presets_changed()
        real_put, real_restore = trash.put_preset, trash.restore_preset
        attempted, undone = [], []

        def fail_second(path, **kwargs):
            attempted.append(path)
            if path == second:
                return trash.PresetDeletion(path, path.stem, trash.DeleteState.FAILED, True,
                                            error=OSError("Disk full"))
            return real_put(path, **kwargs)

        def restore(reference):
            undone.append(reference)
            return real_restore(reference)

        try:
            trash.put_preset = fail_second
            win._delete_presets([first, second, third], folder="Partly")
            check(config.preset_folder(second) == "Partly"
                  and "Partly" in config.list_folders(),
                  "the folder stays with the preset that could not be deleted")
            check(attempted == [first, second] and not first.exists()
                  and all(path.read_bytes() == saved[path] for path in (second, third)),
                  "the remaining members and their bytes are preserved")
            check(j3c_heading() == "Could not delete preset"
                  and win.get_visible_dialog().get_body() == "Disk full",
                  "the attempted failure is shown")
            check(win._toast_text.get_label() == "“Part A” deleted",
                  f"told what was deleted: {win._toast_text.get_label()!r}")
            added = [i for i in trash.items("preset") if i not in before]
            check(len(added) == 1 and added[0]["name"] == "Part A",
                  "only the removed file has an entry")
            close_dialogs(win)
            undo = win._toast_action
            check(callable(undo), "the successful part has an Undo")
            trash.restore_preset = restore
            win._on_toast_button(win._toast)
            if callable(undo):
                undo()
            check(undone == [i["reference"] for i in added] and first.read_bytes() == saved[first]
                  and trash.items("preset") == before, "Undo consumed the concrete entry once")
        finally:
            trash.put_preset, trash.restore_preset = real_put, real_restore
            close_dialogs(win)
            for path in saved:
                path.unlink(missing_ok=True)
            config.delete_folder("Partly")
            trash.empty()
            win._presets_changed()
            win._trash_changed()
    yield "folder deleted in part", folder_partly_deleted

    def preset_restore_name_collision():
        path = config.preset_path("Trash Collision")
        alternate = config.preset_path("Trash Collision (2)")
        raw = b'{\r\n"name":"Trash Collision", "values":{"FF":11}, "future":99\r\n}\r\n'
        occupied = b'{"name":"Trash Collision","values":{"FF":22}}\n'
        before = trash.items("preset")
        path.write_bytes(raw)
        try:
            win._delete_presets([path])
            check(not path.exists(), "original name vacated")
            path.write_bytes(occupied)
            occupant = config.import_target(path)
            win._on_toast_button(win._toast)
            check(path.read_bytes() == occupied and config.import_target(path) == occupant
                  and alternate.is_file() and alternate.read_bytes() == raw,
                  "both complete byte sequences survive the restore collision")
            check(config.read_preset(alternate)[0] == config.read_preset(path)[0] == "Trash Collision"
                  and j3c_toast() == "Preset restored as “Trash Collision (2).json”"
                  and trash.items("preset") == before,
                  "the embedded names agree and the toast names the alternate file")
        finally:
            path.unlink(missing_ok=True)
            alternate.unlink(missing_ok=True)
            win._presets_changed()
            win._trash_changed()
    yield "preset restore keeps bytes under an alternate name", preset_restore_name_collision

    def preset_delete_keeps_source():
        first = config.preset_path("Trash Kept Source")
        second = config.preset_path("Trash Untouched Source")
        first.write_bytes(b'{"name":"Trash Kept Source","values":{"FF":50}}\n')
        second.write_bytes(b'{"name":"Trash Untouched Source","values":{"FF":40}}')
        files = {path: (path.read_bytes(), config.import_target(path)) for path in (first, second)}
        kept_active = (win.active_preset, win.active_values, win.preset_state, win.preset_adjusted,
                       win._pending_preset, win._confirmed_here, win._preset_unwritten)
        old_slots = win._slot_presets
        key = (False, "1")
        old_games = win.games_page.games
        game = dict(game="smoke:trash-source", name="Trash Test Game", auto=False, preset=first.name)
        cfg_games = config.GAMES_FILE
        disk_games = cfg_games.read_bytes() if cfg_games.exists() else None
        real_unlink, real_id, real_refresh = os.unlink, trash._new_id, win.games_page.refresh
        id_ = "smoke-source-kept"
        entry = config.CONFIG_DIR / "trash" / f"{id_}.preset-trash"
        detail = "Synthetic source unlink refusal"
        body = f"Original kept at “{first}”. Trash copy at “{entry}”. {detail}"
        refreshed = []

        def unlink(name, *, dir_fd=None):
            if name == first.name and dir_fd is not None:
                check(os.path.samestat(os.fstat(dir_fd), first.parent.stat()),
                      "unlink bound to the source directory")
                raise PermissionError(detail)
            return real_unlink(name, dir_fd=dir_fd)

        def refresh():
            refreshed.append(True)
            return real_refresh()

        try:
            close_dialogs(win)
            win.games_page.games = old_games + [game]
            win._set_active_preset(first, {"FF": 50})
            win._slot_presets = {**old_slots, key: first}
            win._drop_message_actions()
            shown = win._show_trash("preset")
            win.games_page.refresh = refresh
            trash._new_id, os.unlink = lambda: id_, unlink
            expect_error(f"Could not delete preset: {body}")
            try:
                win._delete_presets([first, second])
            finally:
                trash._new_id, os.unlink = real_id, real_unlink
            check(j3c_heading() == "Could not delete preset"
                  and win.get_visible_dialog().get_body() == body,
                  "the two observed locations are reported")
            check({path: (path.read_bytes(), config.import_target(path)) for path in files} == files
                  and entry.is_file() and any(i["id"] == id_ for i in shown.items),
                  "both originals and the new visible trash copy are present")
            check(first in win._preset_names and second in win._preset_names and refreshed
                  and win.active_preset == first and win._slot_presets.get(key) == first
                  and win._toast_action is None, "lists refreshed without clearing or offering Undo")
            check(win.games_page.games == old_games + [game]
                  and game["preset"] == first.name
                  and (cfg_games.read_bytes() if cfg_games.exists() else None) == disk_games,
                  "game assignment stays file-based and unchanged")
        finally:
            trash._new_id, os.unlink = real_id, real_unlink
            win.games_page.refresh = real_refresh
            close_dialogs(win)
            entry.unlink(missing_ok=True)
            for path in files:
                path.unlink(missing_ok=True)
            (win.active_preset, win.active_values, win.preset_state, win.preset_adjusted,
             win._pending_preset, win._confirmed_here, win._preset_unwritten) = kept_active
            win._slot_presets, win.games_page.games = old_slots, old_games
            win._presets_changed()
            win._trash_changed()
    yield "preset copy kept after the first source removal fails", preset_delete_keeps_source

    def preset_restore_keeps_trash():
        source = config.preset_path("Trash Partial Restore")
        raw = b'{\r"name":"Trash Partial Restore","values":{"FF":11}}\r'
        source.write_bytes(raw)
        deleted = trash.put_preset(source)
        check(deleted.state is trash.DeleteState.DELETED, "created the restore fixture")
        entry = deleted.entry.path
        held = entry.read_bytes(), config.import_target(entry)
        real_unlink = os.unlink
        detail = "Synthetic restored entry unlink refusal"
        body = f"Preset saved at “{source}”. Trash entry kept at “{entry}”. {detail}"

        def refuse(name, *, dir_fd=None):
            if name == entry.name and dir_fd is not None:
                check(os.path.samestat(os.fstat(dir_fd), entry.parent.stat()),
                      "cleanup bound to the observed trash directory")
                raise PermissionError(detail)
            return real_unlink(name, dir_fd=dir_fd)

        try:
            close_dialogs(win)
            shown = win._show_trash("preset")
            [selected] = [i for i in shown.items if i["reference"] == deleted.entry]
            win._drop_message_actions()
            before_toast = j3c_toast()
            expect_error(f"Could not restore presets: {body}")
            try:
                os.unlink = refuse
                win._restore_from_trash(selected)
            finally:
                os.unlink = real_unlink
            check(j3c_heading() == "Could not restore presets"
                  and win.get_visible_dialog().get_body() == body,
                  "restore reports the two surviving copies")
            check(source.read_bytes() == raw and (entry.read_bytes(), config.import_target(entry)) == held
                  and source in win._preset_names
                  and any(i["reference"] == deleted.entry for i in shown.items)
                  and j3c_toast() == before_toast, "both lists refreshed without a success toast")
        finally:
            close_dialogs(win)
            source.unlink(missing_ok=True)
            entry.unlink(missing_ok=True)
            win._presets_changed()
            win._trash_changed()
    yield "preset restore reports retained trash entry", preset_restore_keeps_trash

    def preset_folder_confirmation_binds_members():
        kept = j3c_keep()
        first = config.preset_path("Trash Confirmed")
        late = config.preset_path("Trash Late")
        moved = config.preset_path("Trash Moved")
        old_bin = trash.items("preset")
        kept_active = (win.active_preset, win.active_values, win.preset_state, win.preset_adjusted,
                       win._pending_preset, win._confirmed_here, win._preset_unwritten)
        old_slots, slot_key = win._slot_presets, (False, "1")
        try:
            close_dialogs(win)
            config.write_preset(first, first.stem, {"FF": 11}, "Trash Fixed")
            win._ask_delete_folder("Trash Fixed", 1)
            dialog = win.get_visible_dialog()
            late.write_bytes(b'{"name":"Trash Late","folder":"Trash Fixed","future":1}\r\n')
            late_before = late.read_bytes(), config.import_target(late)
            dialog.emit("response", "all")
            check(not first.exists() and "Trash Fixed" in win.folder_flows
                  and (late.read_bytes(), config.import_target(late)) == late_before,
                  "a new member stays byte-identical and the kept folder stays")
            check("It may still contain presets." in j3c_toast(), "the kept folder is reported")

            close_dialogs(win)
            config.write_preset(moved, moved.stem, {"FF": 22}, "Trash Moving")
            win._set_active_preset(moved, {"FF": 22})
            win._slot_presets = {**old_slots, slot_key: moved}
            win._drop_message_actions()
            win._ask_delete_folder("Trash Moving", 1)
            dialog = win.get_visible_dialog()
            config.set_preset_folder(moved, "Trash Moved Out")
            before = moved.read_bytes(), config.import_target(moved)
            body = "the preset changed since confirmation"
            expect_error(f"Could not delete preset: {body}")
            dialog.emit("response", "all")
            check(j3c_heading() == "Could not delete preset" and win.get_visible_dialog().get_body() == body
                  and (moved.read_bytes(), config.import_target(moved)) == before
                  and config.preset_folder(moved) == "Trash Moved Out",
                  "a preset moved after confirmation is neither rewritten nor removed")
            check(win.active_preset == moved and win._slot_presets.get(slot_key) == moved
                  and win._toast_action is None,
                  "a refused deletion keeps the active and slot associations and offers no Undo")
            check([i["name"] for i in trash.items("preset") if i not in old_bin] == [first.stem],
                  "only the originally confirmed preset in the first dialog went to the trash")
        finally:
            close_dialogs(win)
            for item in trash.items("preset"):
                if item not in old_bin and item["name"] == first.stem:
                    trash.remove(item["id"], selected=item)
            for path in (first, late, moved):
                path.unlink(missing_ok=True)
            j3c_put_back(kept)
            (win.active_preset, win.active_values, win.preset_state, win.preset_adjusted,
             win._pending_preset, win._confirmed_here, win._preset_unwritten) = kept_active
            win._slot_presets = old_slots
            win._presets_changed()
            win._trash_changed()
    yield "preset folder delete uses the confirmed membership", preset_folder_confirmation_binds_members

    def preset_undo_rejects_replaced_entry():
        source = config.preset_path("Trash Stale Undo")
        source.write_bytes(b'{"name":"Trash Stale Undo","values":{"FF":17}}\n')
        entry = None
        try:
            close_dialogs(win)
            win._delete_presets([source])
            [item] = [i for i in trash.items("preset") if i["name"] == source.stem]
            entry = item["reference"].path
            undo = win._toast_action
            check(not source.exists() and callable(undo), "the actual Undo was offered")
            replacement = entry.with_suffix(".replacement")
            raw = entry.read_bytes()
            replacement.write_bytes(raw)
            replacement.replace(entry)
            held = config.import_target(entry)
            body = "the trash entry changed since it was selected"
            expect_error(f"Could not restore presets: {body}")
            win._on_toast_button(win._toast)
            check(j3c_heading() == "Could not restore presets" and win.get_visible_dialog().get_body() == body
                  and not source.exists() and entry.read_bytes() == raw
                  and config.import_target(entry) == held, "stale Undo did not act on the replacement")
            if callable(undo):
                undo()
            check(config.import_target(entry) == held and not source.exists(),
                  "even a refused Undo consumes its action")
        finally:
            close_dialogs(win)
            source.unlink(missing_ok=True)
            if entry is not None:
                entry.unlink(missing_ok=True)
            win._presets_changed()
            win._trash_changed()
    yield "preset Undo rejects a replaced entry", preset_undo_rejects_replaced_entry

    def folder_move_stops_partway():
        """A failed second move leaves the first visible and reports both."""
        first = config.preset_path("Partial Move A")
        second = config.preset_path("Partial Move B")
        old, new = "Partial Move From", "Partial Move To"
        kept = j3c_keep()
        real_write = config.write_import_file

        def fail_second(target, data, folder=None):
            if target.path == second:
                raise OSError("Disk full")
            return real_write(target, data, folder)

        try:
            config.write_preset(first, "Partial Move A", {"FF": 10}, old)
            config.write_preset(second, "Partial Move B", {"FF": 20}, old)
            before = second.read_bytes()
            win._presets_changed()
            toast_before = win._toast_text.get_label()
            config.write_import_file = fail_second
            body = ("The folder list was saved. Presets moved: 1 of 2.\n\n"
                    "Disk full")
            expect_error(f"Folder change incomplete: {body}")
            win._rename_folder(old, new)
            dialog = win.get_visible_dialog()
            check(dialog is not None
                  and dialog.get_heading() == "Folder change incomplete"
                  and dialog.get_body() == body, "folder move explains the partial result")
            check(config.preset_folder(first) == new and second.read_bytes() == before,
                  "first move published, second preset unchanged")
            check(all(win.folder_flows.get(folder) is not None for folder in (old, new)),
                  "both folders rebuilt from the stored presets")
            check(win._toast_text.get_label() == toast_before,
                  "no success toast after the partial move")
        finally:
            config.write_import_file = real_write
            close_dialogs(win)
            first.unlink(missing_ok=True)
            second.unlink(missing_ok=True)
            j3c_put_back(kept)
            win._presets_changed()
    yield "preset folder move stops partway", folder_move_stops_partway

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
            body = d.get_body() if isinstance(d, Adw.AlertDialog) else ""
            safety_folder = session_log.LOG_DIR / backup.SAFETY_FOLDER
            check(f"a safety copy of every file the import changes is made in "
                  f"{safety_folder}. It is private" in body
                  and "It is no export and can't be imported" in body
                  and "before-import.zip" not in body,
                  f"10.5d: the question tells where the private safety copy goes: {body!r}")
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
        gt3, taken = config.preset_path("Test GT3"), config.preset_path("Rename Taken")
        # A rename that fails takes a toast shown before with it, and its
        # Undo (of a file that may have changed since): also for a name
        # already used; nothing changed
        config.write_preset(taken, "Rename Taken", {"FF": 50})
        undo_called = []
        rename_files = (gt3.read_bytes(), taken.read_bytes())
        win._notify("Saved", "Undo", lambda: undo_called.append(True))
        win._rename_preset(gt3, "Test GT3", "Rename Taken")
        d = win.get_visible_dialog()
        check(isinstance(d, Adw.AlertDialog) and d.get_heading() == "Name Already Used"
              and win._toast_action is None and not undo_called
              and (gt3.read_bytes(), taken.read_bytes()) == rename_files
              and win.active_preset == gt3,
              f"rename: name used, no Undo left: {win._toast_action}")
        close_dialogs(win)
        taken.unlink()
        real_rename = config.rename_preset

        def changed_meanwhile(path, new_name):
            raise config.PresetConflict(f"{path.name} was changed")
        config.rename_preset = changed_meanwhile
        try:
            win._notify("Saved", "Undo", lambda: undo_called.append(True))
            win._rename_preset(gt3, "Test GT3", "Renamed")
        finally:
            config.rename_preset = real_rename
        d = win.get_visible_dialog()
        check(isinstance(d, Adw.AlertDialog)
              and d.get_heading() == "Could not rename preset"
              and d.get_body() == "The preset file or the list of games changed "
                                  "while renaming. Please review them and try again."
              and win._toast_action is None and not undo_called
              and gt3.read_bytes() == rename_files[0] and win.active_preset == gt3
              and not config.preset_path("Renamed").exists(),
              f"rename: changed meanwhile, no Undo left: {win._toast_action}")
        close_dialogs(win)
        win._rename_preset(config.preset_path("Test GT3"), "Test GT3", "Renamed")
        check(config.preset_path("Renamed").is_file(), "renamed file exists")
        check(win.active_preset == config.preset_path("Renamed"), "active follows rename")
        check(win.preset_label.get_label().startswith("Renamed"),
              f"preset button shows new name: {win.preset_label.get_label()!r}")
        check(not gt3.exists() and win._toast_action is None
              and win._toast_text.get_label() == "Preset renamed to “Renamed”",
              f"rename: told as renamed: {win._toast_text.get_label()!r}")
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
        win._error("Could not save", "Disk full")
    yield "open dialogs", dialogs
    yield "close dialogs", lambda: close_dialogs(win)

    def no_slot_reset():
        """The reset of the tuning slots is gone (DRV-3f.9): no way to it
        in the window or the preferences, RESET never opened to write and
        CENTER never opened (_watch_forbidden()), by anything run so far."""
        gone = [n for n in ("_confirm_reset", "_reset_slots", "_restore_slot",
                            "_mode_slots") if hasattr(win, n)]
        check(not gone, f"no reset or slot memory left: {gone}")
        titles = []
        prefs = getattr(win, "prefs", None)
        for root in (win, prefs):
            if root is None:
                continue
            titles += [w.get_title() for w in walk(root)
                       if isinstance(w, Adw.PreferencesRow)]
            titles += [w.get_label() for w in walk(root)
                       if isinstance(w, Gtk.Button) and w.get_label()]
        resets = [t for t in titles if t and "reset" in t.lower()
                  and "slot" in t.lower()]
        check(not resets, f"no reset of the slots offered: {resets}")
        touched = [(a, f) for a, f in drv.opened if a in FORBIDDEN]
        check(not touched and not [w for w in drv.writes if w[1] in FORBIDDEN],
              f"RESET and CENTER never opened by device.py: {touched}")
        check((dev / "RESET").read_text().strip() == "0"
              and center_signature() == CENTER_MADE,
              "RESET and CENTER as made")
    yield "no slot reset", no_slot_reset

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

    def prefs_survive_rebuild():
        check(win._prefs_open(), "prefs still open after language change")
        check(win.prefs.get_visible_page_name() == "wheelbase",
              f"prefs page kept: {win.prefs.get_visible_page_name()}")
        # F-D1: the subtitle of the display option, in German now
        subtitle = win.preset_display_row.get_subtitle() or ""
        check("die gelesenen Treiberwerte übereinstimmen" in subtitle,
              f"display option subtitle: {subtitle!r}")
    yield "prefs survive rebuild", prefs_survive_rebuild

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
        # the row's timer and the answer from its thread, then the checks
        settle(lambda: key_entry().row.has_css_class("error")),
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
        check(settle(lambda: not win._beta_looking), "the beta reply reached the main loop")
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
        # the answer comes from a thread: checked once it has arrived
        settle(lambda: not win._beta_looking),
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
        config.set_setting = lambda key, value, automatic=False: None if key in (
            "beta_handled", "beta_notified") else save(key, value, automatic)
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
              # back since "driver without tuning mode" (made again there)
              and "advanced_mode rw" in dict(win.report_details())["Hardware functions"],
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
        # F-002: the app's own on General, what is about games on Games
        win._show_preferences("general")
        pages = win._prefs_pages
        run = find_row(pages["general"], "Run in the Background")
        login = find_row(pages["general"], "Start at Login")
        check(run is not None and login is not None, "background switches found")
        check(find_row(pages["games"], "Run in the Background") is None
              and find_row(pages["games"], "Start at Login") is None
              and find_row(pages["general"], "Notify When a Game Starts") is None,
              "each background switch only on its own page")
        check(not login.get_sensitive(), "start at login needs the background")
        notify = find_row(pages["games"], "Notify When a Game Starts")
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
        win._apply_preset(bg_preset, game="BeamNG", bound=win._capture_values())
        complete_preset_readback()
        check((dev / "FF").read_text().strip() == "64", "applied in the background")
        check(notes == [("game-preset", "BeamNG started",
                         "The driver accepted the preset writes. Checking the values."),
                        ("game-preset", "BeamNG started",
                         "Preset “Background Test” matches the values read from the driver.")], f"notified: {notes}")
        notes.clear()
        path, win.device_path = win.device_path, None
        try:
            win._apply_preset(bg_preset, game="BeamNG", bound=win._capture_values())
            complete_preset_readback()
        finally:
            win.device_path = path
        check(notes == [("game-preset", "BeamNG started",
                         "Preset “Background Test” was not applied: no wheelbase "
                         "is connected.")], f"not applied, no wheelbase: {notes}")
        check(toast() == "BeamNG started: preset “Background Test” was not applied "
              "because no wheelbase is connected.", f"told in the window: {toast()!r}")
        notes.clear()
        config.set_setting("game_notifications", False)
        win._apply_preset(bg_preset, game="BeamNG", bound=win._capture_values())
        complete_preset_readback()
        check(not notes, "no notification when switched off")
        config.set_setting("game_notifications", None)
    yield "game starts in the background", game_in_background

    def connected_while_game_runs():
        """C10: a wheelbase connected while a game with a preset runs:
        its preset isn't applied, not when connected, not by a later look
        at the games (no start seen), nothing told for the game."""
        games_before, real_running = win.games_page.games, games.running_games
        win.games_page.games = [dict(game="test-game", name="BeamNG", auto=True,
                                     preset=bg_preset.name)]
        win._game_watch.running.add("test-game")
        games.running_games = lambda: {"test-game"}
        path, win.device_path = win.device_path, None
        try:
            win._apply_preset(bg_preset, game="BeamNG", bound=win._capture_values())  # no wheelbase yet
            complete_preset_readback()
            (dev / "FF").write_text("20\n")                 # its own value
            notes.clear()
            mark = drv.mark()
            win._plug_tick = -1                             # look right now
            win._check_plugged()
            check(win.device_path == path, "wheelbase found again")
            check((dev / "FF").read_text().strip() == "20" and since(mark) == [],
                  f"nothing written once connected: {since(mark)}")
            check(not [n for n in notes if n[0] == "game-preset"],
                  f"nothing told for the game: {notes}")
            win._check_games()
            check((dev / "FF").read_text().strip() == "20" and since(mark) == []
                  and not [n for n in notes if n[0] == "game-preset"],
                  f"not applied later for the game running: {since(mark)} {notes}")
        finally:
            win.device_path = win.device_path or path
            games.running_games = real_running
            win.games_page.games = games_before
            win._game_watch.running.discard("test-game")
            # The preset's value as before this step, reported by the
            # wheelbase (nothing written): no unsaved change for the next
            wb_report(FF=64)
            win._load_from_device()
            notes.clear()
        check(win.device_values["FF"] == 64 and not win._unsaved_preset_changes(),
              f"FF 64 again, as the next steps expect: {win.device_values['FF']}")
    yield "connected while a game runs", connected_while_game_runs

    def apply_once_connected():
        """A preset chosen without a wheelbase: connecting one writes nothing
        by itself, but offers it, in the message and in the menu. The values
        of the wheelbase aren't taken for changes to the preset then: saving
        them, as asked before, overwrote it."""
        later = config.preset_path("Later Test")
        config.write_preset(later, "Later Test", {"FF": 35})
        stored = later.read_bytes()
        offer = "Wheelbase connected. Preset “Later Test” has not been written yet."
        path = win.device_path

        def entry():
            """The first entry of the Presets menu, if it applies one."""
            section = win.preset_button.get_menu_model().get_item_link(0, "section")
            text = section.get_item_attribute_value(0, "label").get_string()
            target = section.get_item_attribute_value(0, "target")
            return (text, target.get_string()) if text.startswith("Apply ") else None

        def connect(choose=later):
            """Choose a preset without a wheelbase, then switch it on."""
            win.device_path = None
            win._apply_preset(choose, bound=win._capture_values())
            check(win.preset_state == "offline" and entry() is None,
                  f"chosen, nothing to apply it to: {win.preset_state} {entry()}")
            (dev / "FF").write_text("20\n")                 # its own value
            mark = drv.mark()
            win._plug_tick = -1                             # look right now
            win._check_plugged()
            check(win.device_path == path and since(mark) == []
                  and win.rows["FF"].get() == 20,
                  f"connected, only read: {since(mark)} {win.rows['FF'].get()}")

        def offered():
            check(toast() == offer and win._toast.get_button_label() == "Apply Now",
                  f"offered: {toast()!r} {win._toast.get_button_label()!r}")
            check(entry() == ("Apply “Later Test”", str(later)), f"menu: {entry()}")
            check(not win._unsaved_preset_changes() and win.update_action.get_enabled()
                  and win.preset_label.get_label() == "Later Test ○",
                  f"no changes to the preset: {win.preset_label.get_label()}")

        def applied(how):
            complete_preset_readback()
            check(win._save_dialog is None and later.read_bytes() == stored
                  and (dev / "FF").read_text().strip() == "35"
                  and win.preset_state == "applied" and entry() is None,
                  f"applied {how}: {win.preset_state} {entry()}")
        try:
            connect()
            offered()
            win._on_toast_button(win._toast)
            applied("from the message")
            mark = drv.mark()
            win._apply_not_written(later)
            check(since(mark) == [], f"offered once only: {since(mark)}")
            connect()
            offered()
            win.lookup_action("apply-preset").activate(
                GLib.Variant.new_string(entry()[1]))
            applied("from the menu")
            connect()
            win.apply_from_tray(later, win.bind_from_tray())
            check(not win.get_visible(), "tray: nothing to ask, stays closed")
            applied("from the tray")
            # Another preset active by now: the old message applies nothing
            connect(bg_preset)
            mark = drv.mark()
            win._apply_not_written(later)
            check(since(mark) == [] and win.active_preset == bg_preset,
                  f"not the one offered: {since(mark)} {win.active_preset}")
            # Nothing may be written: only told that it is connected
            win._tuning_edits_blocked = lambda: True
            try:
                connect_text = "Wheelbase connected"
                win.device_path = None
                win._plug_tick = -1
                win._check_plugged()
                check(toast() == connect_text and not win._toast.get_button_label(),
                      f"blocked, not offered: {toast()!r}")
            finally:
                del win._tuning_edits_blocked
        finally:
            # As the step before left it
            win.device_path = None
            win._apply_preset(bg_preset, game="BeamNG", bound=win._capture_values())
            win.device_path = path
            wb_report(FF=64)
            win._load_from_device()
            later.unlink()
            win._presets_changed()
            notes.clear()
        check(win.active_preset == bg_preset and win.preset_state == "offline"
              and win.device_values["FF"] == 64, "as the next steps expect")
    yield "apply once connected", apply_once_connected

    def confirmed_after_reconnecting():
        """An applied preset, the wheelbase switched off and on: confirmed
        again once its values were read twice as the preset has them, by
        reading only. Not with another value, in another slot, or if
        something changed in between."""
        kept = config.preset_path("Reconnect Test")
        config.write_preset(kept, "Reconnect Test", {"FF": 35, "SHO": 50})
        path = win.device_path
        glob, sho = device.SYSFS_GLOB, int((dev / "SHO").read_text())
        slot = win.device_values["SLOT"]

        def off_and_on(**values):
            """Applied, off, its own values changed meanwhile, on again."""
            win._apply_preset(kept, bound=win._capture_values())
            complete_preset_readback()
            check(win.preset_state == "applied", f"applied: {win.preset_state}")
            for on in (False, True):
                device.SYSFS_GLOB = glob if on else str(scratch / "sysfs" / "none" / "*")
                if on and values:
                    wb_report(**values)
                win._detect_device()
            check(win.device_path == path and win.preset_state == "unconfirmed"
                  and win._reconnect_check is not None,
                  f"on again, first not confirmed: {win.preset_state}")
            return drv.mark()

        def look():
            request = win._reconnect_check
            win._check_reconnected(request)
            win._check_reconnected(request)         # once only
        try:
            mark = off_and_on()
            before = toast()
            check(settle(lambda: win.preset_state == "applied", 3),
                  f"confirmed by itself: {win.preset_state}")
            check(since(mark) == [] and toast() == before
                  and win.preset_label.get_label() == "Reconnect Test"
                  and win._confirmed_here is not None and not win._preset_unwritten,
                  f"only read, nothing told: {since(mark)} {toast()!r}")
            mark = off_and_on(FF=20)
            look()
            check(win.preset_state == "unconfirmed" and since(mark) == []
                  and win.preset_label.get_label() == "Reconnect Test ? •",
                  f"another value: {win.preset_label.get_label()}")
            # The first read as the preset, the second not, and the other
            # way round (what the driver showed at first)
            mark = off_and_on()
            wb_report(SHO=70)
            look()
            check(win.preset_state == "unconfirmed" and since(mark) == [],
                  f"changed since the first read: {win.preset_state}")
            mark = off_and_on(SHO=70)
            wb_report(SHO=50)
            look()
            check(win.preset_state == "unconfirmed" and since(mark) == [],
                  f"otherwise at first: {win.preset_state}")
            # Another slot chosen on the wheelbase before the second read
            mark = off_and_on()
            wb_report(SLOT=2 if slot != 2 else 3)
            look()
            check(win.preset_state != "applied" and since(mark) == [],
                  f"another slot: {win.preset_state}")
            wb_report(SLOT=slot or "auto")
            win._load_from_device()
            # Gone again before the second read; its file changed meanwhile
            off_and_on()
            request = win._reconnect_check
            win._detect_device()
            win._check_reconnected(request)
            check(win.preset_state == "unconfirmed", "connected anew: that look is void")
            off_and_on()
            config.write_preset(kept, "Reconnect Test", {"FF": 36, "SHO": 50})
            look()
            check(win.preset_state == "unconfirmed", "its file holds other values")
        finally:
            # As the step before left it
            device.SYSFS_GLOB = glob
            win.device_path = None
            win._apply_preset(bg_preset, game="BeamNG", bound=win._capture_values())
            win.device_path = path
            wb_report(FF=64, SHO=sho, SLOT=slot or "auto")
            win._load_from_device()
            kept.unlink()
            win._presets_changed()
            notes.clear()
        check(win.active_preset == bg_preset and win.preset_state == "offline"
              and win.device_values["FF"] == 64, "as the next steps expect")
    yield "confirmed after reconnecting", confirmed_after_reconnecting

    def preset_from_tray():
        tray_preset = config.preset_path("Tray Test")
        config.write_preset(tray_preset, "Tray Test", {"FF": 30})
        try:
            listed = {name: (key, on) for name, key, on in application._tray_presets()}
            # Background Test, loaded without a wheelbase, stays so once it
            # is connected (nothing applied by itself): active, not checked,
            # "not written" at its name
            check(listed.get("Background Test (not written)") == (str(bg_preset), False)
                  and "Background Test" not in listed
                  and listed.get("Tray Test") == (str(tray_preset), False),
                  f"presets in the tray menu, the active one marked: {listed}")
            notes.clear()
            mark = drv.mark()
            application._tray_apply_preset(str(tray_preset))        # bound to nothing
            check(since(mark) == [] and win.active_preset != tray_preset
                  and notes == [("tray-preset", "Understeer",
                                 "Preset “Tray Test” was not applied. "
                                 + window_module.refusal_text(
                                     window_module.NO_EXPECTATION))],
                  f"not applied without what the click bound: {since(mark)} {notes}")
            notes.clear()
            application._tray_apply_preset(str(tray_preset),
                                           application._tray_bind_preset())
            check((dev / "FF").read_text().strip() == "30", "applied from the tray")
            check(win._in_background and not win.get_visible(), "window stays closed")
            check(win.active_preset == tray_preset, "now the active preset")
            check(notes == [("tray-preset", "Understeer",
                             "The driver accepted the preset writes. Checking the values.")],
                  f"intermediate tray notice: {notes}")
            complete_preset_readback()
            check(notes[-1:] == [("tray-preset", "Understeer",
                             "Preset “Tray Test” matches the values read from the driver.")], f"told: {notes}")
            check(dict((n, on) for n, _k, on in application._tray_presets())
                  .get("Tray Test (driver values match)") is True, "checked in the tray menu now")
            notes.clear()
            path, win.device_path = win.device_path, None
            try:
                application._tray_apply_preset(str(bg_preset),
                                               application._tray_bind_preset())
            finally:
                win.device_path = path
            check(notes and "was not written" in notes[0][2],
                  f"told it was not written without a wheelbase: {notes}")
            # C12/C19: bound at the click; another slot seen before the
            # callback queued with it runs: not applied, though it is back
            # (Background Test, chosen just before without a wheelbase, is
            # the active one, as loaded so: it stays so, refused or not)
            away = 2 if (dev / "SLOT").read_text().strip() != "2" else 3
            bound = application._tray_bind_preset()
            seen_away_and_back(SLOT=away)
            notes.clear()
            mark = drv.mark()
            before = (win.active_preset, win.preset_state)
            application._tray_apply_preset(str(bg_preset), bound)
            check(before == (bg_preset, "offline")
                  and (win.active_preset, win.preset_state) == before
                  and since(mark) == []
                  and notes == [("tray-preset", "Understeer",
                                 "Preset “Background Test” was not applied. "
                                 + window_module.refusal_text(
                                     device.REFUSED_GENERATION))],
                  f"C12: a state seen after the click: not applied: {before} "
                  f"{win.active_preset} {win.preset_state} {since(mark)} {notes}")
            # The fresh action starts on the verified device with values
            # matching the offline selection, so it need not ask yet.
            wb_report(FF=64)
            win._load_from_device()
            application._tray_apply_preset(str(tray_preset),
                                           application._tray_bind_preset())
            complete_preset_readback()
            win._set_setting("FF", 55)           # written, as by the user
            win.flush_live()
            check((dev / "FF").read_text().strip() == "55", "change written")
            notes.clear()
            application._tray_apply_preset(str(bg_preset),
                                           application._tray_bind_preset())
            check(win.get_visible() and win._save_dialog is not None,
                  "window shown to ask about unsaved changes")
            check(win.active_preset == tray_preset and not notes,
                  "nothing applied before the answer")
            # C19: another slot seen there and back while asking: the
            # answer applies nothing
            seen_away_and_back(SLOT=away)
            mark = drv.mark()
            d = win._save_dialog
            d.emit("response", "discard")
            d.force_close()
            check(since(mark) == [] and win.active_preset == tray_preset
                  and win._save_dialog is None and not notes
                  and toast() == "Preset “Background Test” was not applied. "
                  + window_module.refusal_text(device.REFUSED_GENERATION),
                  f"C19: asked, then a state seen: not applied: {since(mark)} {toast()!r}")
        finally:
            tray_preset.unlink()
            win._rebuild_preset_menu()
            notes.clear()
    yield "preset from the tray menu", preset_from_tray
    yield "started again", lambda: application.activate()
    def window_back():
        check(win.get_visible() and not win._in_background, "window shown again")
        win._apply_preset(bg_preset, game="BeamNG", bound=win._capture_values())
        check(not notes, "no notification with the window open")
        del win._desktop_notify
        bg_preset.unlink()
        win._set_active_preset(*active[0])     # as the next steps expect
    yield "window back", window_back

    def background_off():
        win._show_preferences("general")
        find_row(win.prefs, "Run in the Background").set_active(False)
        check(not background.autostart_enabled(), "autostart removed with it")
        check(not find_row(win.prefs, "Start at Login").get_sensitive()
              and not find_row(win.prefs, "Notify When a Game Starts").get_sensitive(),
              "both need the background again, also on the other page")
        check(not application.tray.running, "tray icon gone")
        win.prefs.close()
    yield "background off", background_off

    # -- export, import, layout ---------------------------------------------
    LEGACY = session_log.LOG_DIR / "before-import.zip"     # of an older Understeer
    LEGACY_BYTES = b"before-import.zip of an older Understeer"

    def safety_copies():
        """The safety copies made (paths), oldest name first."""
        folder = session_log.LOG_DIR / backup.SAFETY_FOLDER
        return sorted(folder.glob("before-import-*.zip")) if folder.is_dir() else []

    legacy_ours = []    # True once legacy_put() made the file itself

    def legacy_put():
        """A before-import.zip of an older Understeer next to the log, made
        new: anything already there under that name (a file, a link, any
        other kind) is neither written nor taken away, the step stops."""
        legacy_ours.clear()
        LEGACY.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(LEGACY, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except FileExistsError:
            raise AssertionError(f"10.5d: {LEGACY} there already, left as it is: "
                                 "step stopped") from None
        legacy_ours.append(True)
        with os.fdopen(fd, "wb") as f:
            f.write(LEGACY_BYTES)

    def legacy_taken():
        """Whether the file legacy_put() made is still as it was put there;
        taken away. One it didn't make is never taken away (False)."""
        if not legacy_ours:
            return False
        legacy_ours.clear()
        kept = LEGACY.is_file() and not LEGACY.is_symlink() and \
            LEGACY.read_bytes() == LEGACY_BYTES
        if LEGACY.is_file() and not LEGACY.is_symlink():
            LEGACY.unlink()
        return kept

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
        copies_before, notes, real_notify = safety_copies(), [], win._notify
        page_before = win.games_page
        legacy_put()

        def noted(text, *args, **kwargs):
            notes.append(text)
            return real_notify(text, *args, **kwargs)
        win._notify = noted
        try:
            win._import(backup.read(dest))
            check(Adw.StyleManager.get_default().get_color_scheme()
                  == Adw.ColorScheme.FORCE_DARK, "imported theme shown right away")
            check(application.tray.running, "tray icon of the import shown right away")
            made = [c for c in safety_copies() if c not in copies_before]
            check(len(made) == 1 and scratch in made[0].parents,
                  f"10.5d: one safety copy made, in the test folder: {made}")
            if made:
                copy = made[0]
                with zipfile.ZipFile(copy) as z:
                    names = set(z.namelist())
                check({"restore.json", "README.txt"} <= names,
                      f"10.5d: the copy can be put back by hand: {sorted(names)}")
                check(os.stat(copy).st_mode & 0o777 == 0o600
                      and os.stat(copy.parent).st_mode & 0o777 == 0o700,
                      "10.5d: the copy and its folder private")
                told = lambda: [n for n in notes if n.startswith("Imported (")]  # noqa: E731
                lines = told()[0].split("\n") if settle(told) and len(told()) == 1 else []
                check(len(lines) == 2 and lines[0].startswith("Imported (presets: ")
                      and ", games: " in lines[0] and lines[0].endswith(")")
                      and lines[1] == f"Copy: {copy.name}"
                      and copy.name.startswith("before-import-")
                      and copy.name.endswith(".zip"),
                      f"10.5d: success told once, on two lines, the second with the "
                      f"whole name of the copy: {notes}")
            check(j3_close_error() is None, "10.5d: no error after a good import")
            check(page_before.retired and win.games_page is not page_before
                  and not win.games_page.retired and not win._covers_held
                  and not win._tray_unsure,
                  "10.5e: the Games page before retired, the new one saves; nothing "
                  "held back after a good import")
        finally:
            win.__dict__.pop("_notify", None)
            check(legacy_taken(), "10.5d: before-import.zip of before left as it was")
        config.set_setting("theme", None)
        config.set_setting("background", None)
        theme.apply()
        application.update_tray()
    yield "export/import", export_import
    yield "after import", lambda: check(config.preset_path("Renamed").is_file(),
                                        "preset still there after import")

    # -- an import that can't be made says so (10.5b, 10.5d) ----------------
    import_notes = []

    def import_kept():
        """What a failed import leaves as it was: presets, settings files,
        pictures and every safety copy (bytes; None if not a file). The
        before-import.zip of an older Understeer: legacy_taken()."""
        files = sorted(config.CONFIG_DIR.glob("*.json"))
        files += sorted((config.CONFIG_DIR / "settings").glob("*.json"))
        if config.CUSTOM_COVER_DIR.is_dir():
            files += sorted(config.CUSTOM_COVER_DIR.iterdir())
        files += safety_copies()
        return {f: f.read_bytes() if f.is_file() else None for f in files}

    def import_failing(prepare):
        """win._import() of the export above once prepare() ran, with a
        before-import.zip of an older Understeer next to the log (taken
        away after by the step: legacy_taken()); (error shown, then
        closed; any other message shown after it closed)."""
        found = backup.read(scratch / "export.zip")
        legacy_put()
        prepare()
        win._notify = lambda *a, **k: import_notes.append(a)
        win._import(found)
        # One that stopped partway tells once the window shows it again
        settle(lambda: isinstance(win.get_visible_dialog(), Adw.AlertDialog))
        return j3_close_error(), j3_close_error()

    def import_not_shown_again(page, axes_loaded):
        """R7: a refused import, nothing changed: nothing of the window
        retired, held back or read again."""
        return (win.games_page is page and not page.retired
                and win.axes_loaded == axes_loaded
                and not win._covers_held and not win._tray_unsure)

    def import_refused_before_the_copy():
        """app.json here can't be used: refused before the safety copy is
        made; one error saying nothing was imported, no copy promised, no
        "Settings Not Saved"; every file as it was, no copy made."""
        app = config.APP_SETTINGS_FILE
        kept, before = app.read_bytes(), None

        def damage():
            nonlocal before
            app.write_bytes(b"{damaged")
            before = import_kept()
        try:
            json.loads("{damaged")
        except ValueError as e:         # what config reads app.json with
            expect_error("Could not import: Nothing was imported.\n\napp.json is "
                         f"damaged: {e}, so it was left as it is")
        page, axes_loaded = win.games_page, win.axes_loaded
        try:
            told, other = import_failing(damage)
            check(told is not None and told[0] == "Could not import"
                  and told[1].startswith("Nothing was imported.\n\napp.json is damaged")
                  and "safety copy" not in told[1],
                  f"10.5b: refused before the copy, said so: {told}")
            check(other is None, f"10.5b: no other message: {other}")
            check(import_kept() == before, "10.5b: every file as it was, no safety copy made")
            check(import_not_shown_again(page, axes_loaded),
                  "10.5e: refused before the copy: the window not read again")
        finally:
            win.__dict__.pop("_notify", None)
            j3_close_error()                    # left only if a check failed
            app.write_bytes(kept)
            check(legacy_taken(), "10.5d: before-import.zip of before left as it was")
    yield "import refused before the copy", import_refused_before_the_copy

    def import_refused_after_the_copy():
        """app.json changes once the copy is made: refused before the
        first write, told apart from a refusal before the copy, the copy
        checked named (it holds app.json as before); nothing written but
        the copy."""
        app, real_copy, made = config.APP_SETTINGS_FILE, backup.safety_copy, []
        kept = app.read_bytes()
        changed = json.dumps({**json.loads(kept), "smoke": "changed meanwhile"})
        before = import_kept()

        def copy_then_change(plan):
            copy = real_copy(plan)
            made.append(copy.path)
            app.write_text(changed)
            return copy
        page, axes_loaded = win.games_page, win.axes_loaded
        try:
            told, other = import_failing(
                lambda: setattr(backup, "safety_copy", copy_then_change))
            check(len(made) == 1 and made == [c for c in safety_copies() if c not in before]
                  and scratch in made[0].parents,
                  f"10.5d: the copy made first, in the test folder: {made}")
            path = made[0] if made else None
            if path is not None:
                expect_error("Could not import: Nothing was imported, nothing was "
                             "changed. The safety copy made and checked before is "
                             f"{path}.\n\n{app} changed since the safety copy was made")
            check(told is not None and told[0] == "Could not import"
                  and told[1].startswith(
                      "Nothing was imported, nothing was changed. The safety copy made "
                      f"and checked before is {path}.\n\n{app}")
                  and told[1].endswith("app.json changed since the safety copy was made"),
                  f"10.5d: refused after the copy, its path told: {told}")
            check(other is None, f"10.5b: no other message: {other}")
            if path is not None:
                with zipfile.ZipFile(path) as z:
                    check(z.read("files/settings/app.json") == kept,
                          "10.5d: the copy holds app.json as it was")
            check(app.read_text() == changed, "10.5b: app.json changed meanwhile left as it is")
            mutable = (app, path)
            check({f: b for f, b in import_kept().items() if f not in mutable}
                  == {f: b for f, b in before.items() if f not in mutable},
                  "10.5b: nothing else written")
            check(import_not_shown_again(page, axes_loaded),
                  "10.5e: refused after the copy: the window not read again")
        finally:
            backup.safety_copy = real_copy
            win.__dict__.pop("_notify", None)
            j3_close_error()                    # left only if a check failed
            app.write_bytes(kept)
            check(legacy_taken(), "10.5d: before-import.zip of before left as it was")
    yield "import refused after the copy", import_refused_after_the_copy

    def import_stopped_partway():
        """Writing fails once it began (an error of no known kind: it may
        have changed something): said that part may be imported, not that
        nothing was, the copy checked named; no write went through."""
        real_write = config.write_import_file
        before = import_kept()
        page = win.games_page

        def full(target, data, folder=None):
            raise OSError("No space left on device")
        try:
            told, other = import_failing(
                lambda: setattr(config, "write_import_file", full))
            made = [c for c in safety_copies() if c not in before]
            check(len(made) == 1 and scratch in made[0].parents,
                  f"10.5d: one safety copy made, in the test folder: {made}")
            if len(made) == 1:
                expect_error(
                    "Could not import: The import stopped partway: some of it may be "
                    f"imported already. The safety copy made and checked before it is "
                    f"{made[0]}: the README.txt in it says how to put back the state "
                    "before by hand.\n\nstopped after it began writing: "
                    + str(OSError("No space left on device")))
            check(told is not None and made and told[0] == "Could not import"
                  and told[1] == (
                      "The import stopped partway: some of it may be imported already. "
                      f"The safety copy made and checked before it is {made[0]}: the "
                      "README.txt in it says how to put back the state before by hand."
                      "\n\nstopped after it began writing: No space left on device"),
                  f"10.5b: stopped partway, said so: {told}")
            check(other is None, f"10.5b: no other message: {other}")
            now = import_kept()
            check({f: b for f, b in now.items() if f not in made}
                  == {f: b for f, b in before.items() if f not in made},
                  "10.5b: no write went through")
            check(page.retired and win.games_page is not page
                  and not win.games_page.retired and win._covers_held
                  and not win._tray_unsure and win.axes_loaded != config.UNUSABLE,
                  "10.5e: stopped partway: shown again, the Games page before "
                  "retired, covers held back, the axis roles read again")
        finally:
            config.write_import_file = real_write
            win._covers_held = False            # as the next steps expect
            win.__dict__.pop("_notify", None)
            j3_close_error()                    # left only if a check failed
            check(legacy_taken(), "10.5d: before-import.zip of before left as it was")
    yield "import stopped partway", import_stopped_partway

    def import_without_a_safety_copy():
        """No copy could be made (none left; one left but not checked), or
        the copy made can't be used when the import begins: each one error
        saying nothing was imported, no copy promised to put things back
        with, the one left named as not to be relied on; nothing
        written, no copy changed by the import."""
        real_archive, real_check, real_copy = (backup._safety_archive,
                                               backup._check_published, backup.safety_copy)
        cases = []

        def no_room(*_args):
            raise OSError(errno.ENOSPC, "smoke: no room")

        def not_checked(*_args):
            raise OSError(errno.EIO, "smoke: not as written")

        def made_then_damaged(plan):
            copy = real_copy(plan)
            os.truncate(copy.path, 10)
            return copy
        for case, prepare in (
                ("none made", lambda: setattr(backup, "_safety_archive", no_room)),
                ("made, not checked", lambda: setattr(backup, "_check_published",
                                                      not_checked)),
                ("unusable", lambda: setattr(backup, "safety_copy", made_then_damaged))):
            before = import_kept()
            try:
                told, other = import_failing(prepare)
            finally:
                backup._safety_archive, backup._check_published = real_archive, real_check
                backup.safety_copy = real_copy
                win.__dict__.pop("_notify", None)
                j3_close_error()                # left only if a check failed
                kept = legacy_taken()
            made = [c for c in safety_copies() if c not in before]
            cases.append((case, told, other, made, kept, before))
            # The error each case raised on purpose, as backup tells it
            if case == "none made":
                expect_error("Could not import: No safety copy could be made, so "
                             "nothing was imported.\n\nno safety copy could be made: "
                             + str(OSError(errno.ENOSPC, "smoke: no room")))
            elif len(made) == 1 and case == "made, not checked":
                inner = OSError(errno.EIO, "smoke: not as written")
                expect_error(
                    "Could not import: No safety copy could be made, so nothing was "
                    f"imported. A file was left at {made[0]}, but it could not be "
                    "checked: don't rely on it to put anything back.\n\nno safety "
                    "copy could be made: "
                    + str(OSError(errno.EIO, f"{made[0]} was made, but then: {inner}")))
            elif len(made) == 1:            # its size changed: not the file published
                expect_error(
                    "Could not import: Nothing was imported: the safety copy made for "
                    "it can no longer be used (it is missing or was changed). Don't "
                    f"rely on {made[0]} to put anything back.\n\nthe safety copy "
                    f"{made[0]} can't be used: "
                    + str(OSError(errno.ESTALE, "isn't the file published")))
        for case, told, other, made, kept, before in cases:
            body = told[1] if told is not None else ""
            if case == "none made":
                expected = made == [] and body.startswith(
                    "No safety copy could be made, so nothing was imported.\n\n"
                    "no safety copy could be made: ")
            elif case == "made, not checked":
                expected = len(made) == 1 and body.startswith(
                    "No safety copy could be made, so nothing was imported. A file was "
                    f"left at {made[0]}, but it could not be checked: don't rely on it "
                    "to put anything back.\n\nno safety copy could be made: ")
            else:
                expected = len(made) == 1 and body.startswith(
                    "Nothing was imported: the safety copy made for it can no longer be "
                    f"used (it is missing or was changed). Don't rely on {made[0]} to "
                    f"put anything back.\n\nthe safety copy {made[0]} can't be used: ")
            check(told is not None and told[0] == "Could not import" and expected
                  and "checked before" not in body and "Imported" not in body,
                  f"10.5d: {case}: nothing imported, no copy promised: {told} {made}")
            check(other is None, f"10.5d: {case}: no other message: {other}")
            check(all(scratch in c.parents for c in made),
                  f"10.5d: {case}: in the test folder: {made}")
            check(kept, f"10.5d: {case}: before-import.zip of before left as it was")
        now = import_kept()
        check(all(now.get(f) == b for f, b in cases[0][5].items()),
              "10.5d: no write went through, no copy changed but the one damaged")
    yield "import without a safety copy", import_without_a_safety_copy

    # -- 10.5e: an import that stopped after it wrote part of it ------------
    # 10.5f.4: the picture, the preset, axes.json and games.json written for
    # real, then app.json (written last) can't be: the window drops what it
    # held before, reads what is stored now and shows it, then the one
    # error; nothing written, downloaded or saved for showing it; whatever
    # still holds the page before changes nothing.
    E2_ZIP = scratch / "e2-export.zip"
    E2_PRESET = backup._folders()[0] / "E2 Import.json"
    E2_PRESET_BYTES = json.dumps({"name": "E2 Import", "values": {"FF": 5}}).encode()
    E2_GAMES_HERE = [{"game": "steam:9105001", "name": "E2 A", "preset": None,
                      "auto": True}]
    E2_AXES_HERE = {"e2:axis": "throttle"}
    E2_GAMES = [{"game": "steam:9105001", "name": "E2 A Imported", "preset": None,
                 "auto": False},
                {"game": "steam:9105002", "name": "E2 B", "preset": None,
                 "auto": True, "cover": "e2-b.png"}]
    E2_AXES = {"e2:axis": "brake"}
    E2_KEY = cover_search.KEY_SETTING
    E2_MARK = "smoke_e2_imported"       # only in the export's app.json
    E2_PICTURE = tiny_png(b"e2-b")

    def e2_dialog():
        return isinstance(win.get_visible_dialog(), Adw.AlertDialog)

    def e2_prepare():
        """games.json and axes.json of this computer as E2_*_HERE, running
        in the background and cover downloads off, the window showing
        them; then both switched on in app.json, stored but not shown yet
        (the import stops before it writes app.json: what is shown again
        comes from what is stored); an export to import over them. (files
        to put back, the picture of the export among them, whether the
        folder of pictures was there, read() of the export)"""
        kept = j3c_keep()
        picture = config.CUSTOM_COVER_DIR / "e2-b.png"
        kept[picture] = picture.read_bytes() if picture.is_file() else None
        covers_there = config.CUSTOM_COVER_DIR.is_dir()
        close_dialogs(win)
        config.GAMES_FILE.write_text(json.dumps(E2_GAMES_HERE))
        config.AXES_FILE.write_text(json.dumps(E2_AXES_HERE))
        data = config.load_json(config.APP_SETTINGS_FILE, {})
        data = data if isinstance(data, dict) else {}
        for name in ("background", "download_covers"):
            data.pop(name, None)
        config.APP_SETTINGS_FILE.write_text(json.dumps(data))
        application.update_tray()
        win.relocalize()                        # a Games page of these games
        win.axis_roles, win.roles_before_hidden, win.axes_loaded = \
            config.read_axis_roles()
        data.update({"background": True, "download_covers": True})
        config.APP_SETTINGS_FILE.write_text(json.dumps(data))   # not shown yet
        with zipfile.ZipFile(E2_ZIP, "w") as z:
            z.writestr(backup.MANIFEST, json.dumps({"format": 1}))
            z.writestr("presets/" + E2_PRESET.name, E2_PRESET_BYTES)
            z.writestr("settings/app.json", json.dumps(
                {"background": True, "download_covers": True, E2_MARK: True}))
            z.writestr("settings/axes.json", json.dumps(E2_AXES))
            z.writestr("settings/games.json", json.dumps(E2_GAMES))
            z.writestr("covers/e2-b.png", E2_PICTURE)
        return kept, covers_there, backup.read(E2_ZIP)

    def e2_put_back(kept, covers_there):
        """The files as before e2_prepare(), the window read again from
        them, nothing held back."""
        close_dialogs(win)
        for f, content in kept.items():
            if content is None:
                f.unlink(missing_ok=True)
            else:
                f.write_bytes(content)
        E2_PRESET.unlink(missing_ok=True)
        folder = config.CUSTOM_COVER_DIR
        if not covers_there and folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()                      # made by the import, empty
        win._covers_held = win._tray_unsure = False
        theme.apply()
        application.update_tray()
        win.axis_roles, win.roles_before_hidden, win.axes_loaded = \
            config.read_axis_roles()
        win.relocalize()                        # a Games page read again

    def e2_no_room(real_write):
        def no_room_for_app_json(target, data, folder=None):
            if target.path.name == config.APP_SETTINGS_FILE.name \
                    and target.path.parent.name == "settings":
                raise OSError("smoke: no room for app.json")
            return real_write(target, data, folder)
        return no_room_for_app_json

    def e2_body(copy):
        return ("The import stopped partway: some of it may be imported already. "
                f"The safety copy made and checked before it is {copy}: the "
                "README.txt in it says how to put back the state before by hand."
                "\n\nstopped after it began writing: smoke: no room for app.json")

    def e2_written():
        """The picture, the preset, axes.json and games.json of the export
        as written by the import, app.json not (as stored before: no mark
        of the export, running in the background and cover downloads on)."""
        app = config.load_json(config.APP_SETTINGS_FILE, {})
        picture = config.CUSTOM_COVER_DIR / "e2-b.png"
        return (config.load_json(config.GAMES_FILE) == E2_GAMES
                and config.load_json(config.AXES_FILE) == E2_AXES
                and isinstance(app, dict) and E2_MARK not in app
                and app.get("background") is True and app.get("download_covers") is True
                and E2_PRESET.is_file() and E2_PRESET.read_bytes() == E2_PRESET_BYTES
                and picture.is_file() and picture.read_bytes() == E2_PICTURE)

    class E2Spies:
        """Writes, downloads and the bin, noted and not made: each spy
        raises (or says not done) after noting its call."""
        NAMES = (("config", "write_file"), ("config", "write_new_file"),
                 ("config", "save_games"), ("config", "set_setting"),
                 ("config", "copy_game_cover"), ("config", "delete_game_cover"),
                 ("trash", "put_game"), ("trash", "read_game"), ("trash", "drop"),
                 ("trash", "bin_game"), ("trash", "drop_item"),
                 ("trash", "prepare_game"), ("trash", "publish_game"),
                 ("config", "save_prepared_games"), ("config", "publish_game_bytes"),
                 ("tasks", "in_thread"), ("cover_search", "CoverSearch"),
                 ("window", "write_values"), ("window", "write_tuning"),
                 ("display", "write"))

        def __init__(self, skip=()):
            from understeer.ui import tasks
            self.modules = {"config": config, "trash": trash, "tasks": tasks,
                            "cover_search": cover_search, "window": window_module,
                            "display": window_module.display}
            self.skip = set(skip)               # "module.name" made for real
            self.real, self.calls = {}, []

        def __enter__(self):
            for module, name in self.NAMES:
                if f"{module}.{name}" in self.skip:
                    continue
                where = self.modules[module]
                self.real[(module, name)] = getattr(where, name)

                def spy(*args, _what=f"{module}.{name}", **kwargs):
                    self.calls.append((_what, args))
                    if _what == "tasks.in_thread":
                        return None             # not run: no thread, no network
                    raise OSError(f"smoke: {_what} not made")
                setattr(where, name, spy)
            return self

        def __exit__(self, *_exc):
            for (module, name), real in self.real.items():
                setattr(self.modules[module], name, real)

        def made(self, *names):
            return [what for what, _args in self.calls if not names or what in names]

    def import_stopped_after_writing():
        """R1, R2, R3, R5, R6: written for real, then stopped; shown again
        and told once; nothing written, downloaded or saved for it; the
        page before and its callbacks change nothing; covers held back
        over a rebuild until asked for."""
        kept, covers_there, found = e2_prepare()
        old, real_write, real_notify = win.games_page, config.write_import_file, win._notify
        copies_before, notes, undone, ran, flushed = safety_copies(), [], [], [], []
        game_a = [g for g in old.games if g["game"] == "steam:9105001"]
        picture = scratch / "e2.png"
        picture.write_bytes(tiny_png())
        own = config.COVER_DIR / "steamgriddb-e2.png"
        try:
            real_notify("10.5e: a message with Undo", "Undo", lambda: undone.append(1))
            win._notify = lambda *a, **k: notes.append(a)
            win.flush_live = lambda: flushed.append(1)
            with E2Spies() as spies:
                old._download(game_a[0])            # a download of the page before
                started = [a for w, a in spies.calls if w == "tasks.in_thread"]
                spies.calls.clear()
                config.write_import_file = e2_no_room(real_write)
                GLib.idle_add(lambda: ran.append(1) and False)
                # 10.5e.2b1: a key typed and waiting is saved once, before the
                # plan (only that write made), nothing more as the page retires
                spied = {n: getattr(config, n) for n in ("set_setting", "write_file")}
                key_writes = []

                def key_written(name):
                    def noted(*args, **kwargs):
                        key_writes.append((name, args[0] if name == "set_setting"
                                           else pathlib.Path(args[0]).name,
                                           kwargs.get("automatic")))
                        return spies.real[("config", name)](*args, **kwargs)
                    return noted
                for name in spied:
                    setattr(config, name, key_written(name))
                try:
                    old.key_entry.row.set_text("smoke-e2-stopped")
                    win._import(found)
                finally:
                    for name, spy in spied.items():
                        setattr(config, name, spy)
                config.write_import_file = real_write
                check(ran == [], "10.5e: the main loop didn't run during the import")
                check(key_writes == [("set_setting", E2_KEY, True),
                                     ("write_file", config.APP_SETTINGS_FILE.name, None)]
                      and config.get_setting(E2_KEY) == "smoke-e2-stopped"
                      and old.key_entry._retired and not old.key_entry._timer,
                      f"10.5e.2b1: the key typed saved once before the import, "
                      f"nothing more as it stopped: {key_writes}")
                made = [c for c in safety_copies() if c not in copies_before]
                copy_bytes = made[0].read_bytes() if len(made) == 1 else None
                if len(made) == 1:          # told once it is shown again
                    expect_error("Could not import: " + e2_body(made[0]))
                check(e2_written(), "10.5f.4: the picture, the preset, axes.json and "
                      "games.json written, app.json not")
                check(old.retired and old.loaded == config.UNUSABLE
                      and win.axes_loaded == config.UNUSABLE and win._covers_held
                      and win._tray_unsure and win._toast_action is None,
                      "10.5e: right away nothing of before saved, message buttons gone")
                win._on_toast_button(win._toast)
                # Before it is shown again: what the window held can't be saved
                old._set_auto(game_a[0], True)
                listener = config._refusal_listener     # logged, no dialog here
                config.set_refusal_listener(None)
                try:
                    stale = config.save_axis_roles({"e2:axis": "clutch"}, {},
                                                   win.axes_loaded)
                finally:
                    config.set_refusal_listener(listener)
                check(not stale and undone == [] and spies.made() == [],
                      f"10.5e: stale games and axis roles not saved: {spies.made()}")
                check(not e2_dialog(), "10.5e: told only once shown again")
                settle(e2_dialog)
                reload_calls = spies.made()
                told, other = j3_close_error(), j3_close_error()
                check(len(made) == 1 and scratch in made[0].parents
                      and told == ("Could not import", e2_body(made[0])),
                      f"10.5e: stopped partway, told once with the copy: {told} {made}")
                check(other is None and not [n for n in notes if "Imported" in n[0]],
                      f"10.5e: no other message, nothing told as imported: {other} {notes}")
                check(reload_calls == [] and flushed == [],
                      f"10.5e: nothing written, downloaded or saved for showing it: "
                      f"{reload_calls} {flushed}")
                check(made and made[0].read_bytes() == copy_bytes
                      and os.stat(made[0]).st_mode & 0o777 == 0o600,
                      "10.5e: the safety copy as made, private")
                new = win.games_page
                games_now, loaded_now = config.read_games()
                check(new is not old and not new.retired and new.games == games_now
                      and new.loaded == loaded_now == config.OK,
                      "10.5e: the new Games page holds what is stored, saves again")
                check(win.axis_roles == E2_AXES and win.axes_loaded == config.OK,
                      f"10.5e: axis roles read again: {win.axis_roles}")
                check(application.tray.running and not win._tray_unsure,
                      "10.5e: tray icon as stored (switched on, not shown before)")
                check(win.get_visible_dialog() is None
                      and E2_PRESET.name in {pathlib.Path(p).name for p in win._preset_names},
                      "10.5e: the imported preset shown")
                # The page before and its callbacks: nothing changes
                spies.calls.clear()
                g = old.games[0]
                old._set_auto(g, False)
                old._set_preset(g, E2_PRESET.name)
                old._rename(g, "E2 Stale")
                old._add("steam:9105003", "E2 C")
                old._remove_games([g])
                old.restore("e2:item")
                old.set_cover(g, str(picture))
                old._remove_cover(g)
                old._on_download_toggled(old.download_row, None)
                old._on_key_accepted()
                old.key_entry.row.set_text("smoke-e2-late")     # 10.5e.2b1
                old.key_entry.flush()
                old.key_entry.settle()
                check(old.key_entry.save_for_import() and not old.key_entry._timer,
                      "10.5e.2b1: the key row of the page before saves nothing")
                old.search_covers()
                old.choose_covers([g])
                old.reload()
                own.parent.mkdir(parents=True, exist_ok=True)
                own.write_bytes(b"made by this download")
                done = started[0][1] if started else (lambda *_a: None)
                done(("steamgriddb", *cover_search.own_file(own)), None)
                check(not own.exists(), "10.5e: the download's own file taken away")
                own.write_bytes(b"made by this download")
                made_now = cover_search.own_file(own)
                foreign = own.with_name(own.name + ".other")
                foreign.write_bytes(b"of another download")
                os.replace(foreign, own)
                done(("steamgriddb", *made_now), None)
                check(own.is_file() and own.read_bytes() == b"of another download",
                      "10.5e: a file of another download under its name kept")
                check(len(started) == 1 and spies.made() == [] and old.retired
                      and old.loaded == config.UNUSABLE and e2_written(),
                      f"10.5e: nothing changes from the page before: {spies.made()}")
                # Covers held back over a rebuild, until asked for
                win.relocalize()
                check(win._covers_held and spies.made() == [],
                      f"10.5e: no download by itself after a rebuild: {spies.made()}")
                # 10.5f.4: game A, without a cover (B's picture was imported)
                a = [g for g in win.games_page.games if g["game"] == "steam:9105001"]
                win.games_page.search_covers(a)
                check(not win._covers_held and "tasks.in_thread" in spies.made()
                      and set(spies.made()) == {"tasks.in_thread"},
                      f"10.5e: asked for, covers downloaded again: {spies.made()}")
                win.games_page._downloading.clear()     # never run: no answer
                win.games_page._search = None
        finally:
            config.write_import_file = real_write
            own.unlink(missing_ok=True)
            win.__dict__.pop("_notify", None)
            win.__dict__.pop("flush_live", None)
            j3_close_error()                    # left only if a check failed
            e2_put_back(kept, covers_there)
    yield "import stopped after writing", import_stopped_after_writing

    def import_stopped_showing_failed():
        """R4: showing it again fails (the tray icon, the window): told
        once all the same; the Games page before stays retired (saves
        nothing, isn't read again), the axis roles saved again once read;
        closing the window then quits, never runs on hidden without a
        tray icon."""
        kept, covers_there, found = e2_prepare()
        old, real_write = win.games_page, config.write_import_file
        copies_before, notes, tried, closing = safety_copies(), [], [], []

        def no_tray():
            raise RuntimeError("smoke: no tray icon")

        def not_rebuilt(*_args, **_kwargs):
            tried.append("relocalize")
            raise RuntimeError("smoke: not rebuilt")
        try:
            config.write_import_file = e2_no_room(real_write)
            application.update_tray = no_tray
            win.relocalize = not_rebuilt
            win._notify = lambda *a, **k: notes.append(a)
            win._import(found)
            config.write_import_file = real_write
            settle(e2_dialog)
            told, other = j3_close_error(), j3_close_error()
            made = [c for c in safety_copies() if c not in copies_before]
            if len(made) == 1:
                expect_error("Could not import: " + e2_body(made[0]))
            check(len(made) == 1 and told == ("Could not import", e2_body(made[0]))
                  and other is None and not [n for n in notes if "Imported" in n[0]],
                  f"10.5e: told once all the same: {told} {other} {notes}")
            check(tried == ["relocalize"] and win.games_page is old and old.retired
                  and old.loaded == config.UNUSABLE,
                  "10.5e: not rebuilt: the Games page before stays retired")
            with E2Spies() as spies:
                old._set_auto(old.games[0], True)
                old.reload()
                check(spies.made() == [] and old.loaded == config.UNUSABLE
                      and e2_written(),
                      f"10.5e: nothing saved from it, not read again: {spies.made()}")
            check(win.axis_roles == E2_AXES and win.axes_loaded == config.OK,
                  "10.5e: the axis roles read again, saved from again")
            check(win._tray_unsure and application.runs_in_background(),
                  "10.5e: tray icon not known to be shown, background set")
            win.go_to_background = lambda *a, **k: closing.append("background")
            win.shut_down = lambda: closing.append("shut down")
            application.quit_all = lambda *a, **k: closing.append("quit")
            win._on_close(win)
            check(closing in (["shut down"], ["quit"]),
                  f"10.5e: closing quits, not hidden without a tray icon: {closing}")
        finally:
            config.write_import_file = real_write
            for name in ("update_tray", "quit_all"):
                application.__dict__.pop(name, None)
            for name in ("relocalize", "go_to_background", "shut_down", "_notify"):
                win.__dict__.pop(name, None)
            j3_close_error()                    # left only if a check failed
            e2_put_back(kept, covers_there)
    yield "import stopped, showing it failed", import_stopped_showing_failed

    def import_refused_while_written():
        """R6a (L5): a live change waits to be written: not begun, before
        the key typed is saved or anything planned; one error; the timer
        neither run nor stopped."""
        found = backup.read(scratch / "export.zip")
        real_plan, timer = backup.plan_import, GLib.timeout_add(600000, lambda: False)
        live_before, planned, notes = win._live_timer, [], []
        key_before, before, copies = config.get_setting(E2_KEY), import_kept(), safety_copies()
        page, axes_loaded = win.games_page, win.axes_loaded
        try:
            win._live_timer = timer
            page.key_entry.row.set_text("smoke-e2-waiting")
            backup.plan_import = lambda f: planned.append(f) or real_plan(f)
            win._notify = lambda *a, **k: notes.append(a)
            win._import(found)
            told, other = j3_close_error(), j3_close_error()
            check(told == ("Could not import", "Nothing was imported.\n\na change was "
                           "still being written to the wheelbase: import again once it "
                           "is written") and other is None and notes == [],
                  f"10.5e: not begun with a live change waiting: {told} {other} {notes}")
            check(win._live_timer == timer and planned == []
                  and import_kept() == before and safety_copies() == copies,
                  "10.5e: the timer as it was, nothing planned, written or copied")
            check(config.get_setting(E2_KEY) == key_before and page.key_entry._timer,
                  "10.5e: the key typed not saved by the import, still waiting")
            check(import_not_shown_again(page, axes_loaded),
                  "10.5e: the window not read again")
        finally:
            backup.plan_import = real_plan
            GLib.source_remove(timer)
            win._live_timer = live_before
            page.key_entry.show_saved()         # its timer stopped, nothing saved
            win.__dict__.pop("_notify", None)
            j3_close_error()                    # left only if a check failed
    yield "import refused while a change is written", import_refused_while_written

    def import_saves_the_key_first():
        """R6b: a key typed and waiting is saved before anything is
        planned, without asking SteamGridDB or telling more; if it can't
        be saved, nothing is begun, one error; no key in a message or the
        log."""
        found = backup.read(scratch / "export.zip")
        real_plan, real_set = backup.plan_import, config.set_setting
        app, kept_app = config.APP_SETTINGS_FILE, config.APP_SETTINGS_FILE.read_bytes()
        key_before, page, axes_loaded = config.get_setting(E2_KEY), win.games_page, \
            win.axes_loaded
        order, notes = [], []

        def set_noted(key, value, automatic=False):
            order.append(("set", key, automatic))
            return real_set(key, value, automatic)

        def plan_stopped(f):
            order.append(("plan", config.get_setting(E2_KEY) == "smoke-e2-key"))
            raise backup.Refused("smoke: planned no further")
        try:
            with E2Spies(skip={"config.write_file", "config.set_setting"}) as spies:
                config.set_setting = set_noted      # noted, made
                backup.plan_import = plan_stopped
                win._notify = lambda *a, **k: notes.append(a)
                page.key_entry.row.set_text("smoke-e2-key")
                win._import(found)
                told, other = j3_close_error(), j3_close_error()
                check(order == [("set", E2_KEY, True), ("plan", True)]
                      and not page.key_entry._timer,
                      f"10.5e: the key saved first, then planned: {order}")
                check(told == ("Could not import",
                               "Nothing was imported.\n\nsmoke: planned no further")
                      and other is None and notes == [],
                      f"10.5e: one message, none of the key: {told} {other} {notes}")
                check(spies.made() == [], f"10.5e: SteamGridDB not asked: {spies.made()}")
                # Can't be saved (app.json can't be used): nothing begun
                order.clear()
                page.key_entry.row.set_text("smoke-e2-key2")
                app.write_bytes(b"{damaged")
                before, copies = import_kept(), safety_copies()
                win._import(found)
                told, other = j3_close_error(), j3_close_error()
                check(told == ("Could not import", "Nothing was imported.\n\nthe "
                               "SteamGridDB API key entered couldn't be saved in app.json")
                      and other is None and notes == [],
                      f"10.5e: key not saved: one error, no other dialog: {told} {other}")
                # 10.5e.2b1: app.json that can't be used is checked first, so
                # writing isn't even tried (never taken for a saved empty key)
                check(order == [] and import_kept() == before
                      and safety_copies() == copies
                      and page.key_entry.row.has_css_class("error"),
                      f"10.5e: nothing planned, written or copied: {order}")
                check(spies.made() == [], f"10.5e: nothing else made: {spies.made()}")
            check(import_not_shown_again(page, axes_loaded),
                  "10.5e: the window not read again")
            logged = session_log.LOG_FILE.read_text() if session_log.LOG_FILE.is_file() else ""
            check("smoke-e2-key" not in logged, "10.5e: no key in the log")
        finally:
            backup.plan_import, config.set_setting = real_plan, real_set
            app.write_bytes(kept_app)
            real_set(E2_KEY, key_before)
            page.key_entry.show_saved()
            win.__dict__.pop("_notify", None)
            j3_close_error()                    # left only if a check failed
    yield "import saves the typed key first", import_saves_the_key_first

    # -- 10.5e.2b1: what a key row saves, and nothing once replaced ------
    K_CONFLICT = ("Not saved: app.json changed meanwhile and was read again. "
                  "Please make the change again.")

    class KeyRows:
        """For the key row steps: config.set_setting noted and made, each
        refusal of a settings file noted instead of shown, the window's
        messages noted; app.json put back after. Key rows made here
        (row()) tell and accept into notes and accepted."""
        def __init__(self):
            self.sets, self.notes, self.accepted, self.refusals, self.rows = [], [], [], [], []
            self.app = config.APP_SETTINGS_FILE

        def __enter__(self):
            self.kept = self.app.read_bytes() if self.app.exists() else None
            self.real_set, self.listener = config.set_setting, config._refusal_listener

            def set_noted(key, value, automatic=False):
                self.sets.append((key, automatic))
                return self.real_set(key, value, automatic)
            config.set_setting = set_noted
            config.set_refusal_listener(lambda path, automatic, why: self.refusals.append(
                (pathlib.Path(path).name, automatic)))
            win._notify = lambda *a, **k: self.notes.append(a[0])
            return self

        def __exit__(self, *_exc):
            for r in self.rows:
                r._stop_timer()
            config.set_setting = self.real_set
            config.set_refusal_listener(self.listener)
            win.__dict__.pop("_notify", None)
            if self.kept is None:
                self.app.unlink(missing_ok=True)
            else:
                self.app.write_bytes(self.kept)
            win.games_page.key_entry.show_saved()

        def row(self):
            r = cover_search.KeyRow(self.notes.append, lambda: self.accepted.append(1))
            self.rows.append(r)
            return r

        def stored(self, value):
            """Saved elsewhere (another row, an import): not noted."""
            self.real_set(E2_KEY, value)

        def unusable(self):
            """app.json damaged; returns the bytes to put back."""
            good = self.app.read_bytes()
            self.app.write_bytes(b"{damaged")
            return good

    def key_row_saves_only_what_is_typed():
        """B4: only what the user typed is saved: never a key shown as read
        over one saved since (also an empty one, or one refused before),
        nor one typed back to it; typed while the saved key changed: a
        conflict, told, the saved key kept and shown; a key that couldn't
        be saved isn't tried again by itself; app.json that can't be used
        is no saved empty key; before an import (K2) a key typed and
        waiting is saved once, silently. set_setting made and noted;
        SteamGridDB, downloads and other writes only noted (E2Spies)."""
        with E2Spies(skip={"config.write_file", "config.set_setting"}) as spies, \
                KeyRows() as k:
            def nothing_else():
                return k.notes == [] and k.accepted == [] and spies.made() == []
            # Shown as read: shown again, told the key changed elsewhere
            k.stored("smoke-k-old")
            shown = k.row()
            shown.show_saved()
            shown.saved_elsewhere()
            k.stored("smoke-k-new")
            shown.flush()
            shown.row.emit("entry-activated")
            check(k.sets == [] and config.get_setting(E2_KEY) == "smoke-k-new"
                  and shown.save_for_import() and k.sets == [] and nothing_else(),
                  f"10.5e.2b1: a row as shown saves nothing over a newer key: {k.sets}")
            k.stored(None)
            empty = k.row()
            k.stored("smoke-k-new2")
            empty.flush()
            empty.settle()
            check(k.sets == [] and config.get_setting(E2_KEY) == "smoke-k-new2"
                  and nothing_else(),
                  f"10.5e.2b1: an empty row removes no key saved since: {k.sets}")
            k.stored("smoke-k-bad")
            refused = k.row()
            refused.row.add_css_class("error")      # as SteamGridDB refused it
            k.stored("smoke-k-fixed")
            refused.flush()
            check(k.sets == [] and config.get_setting(E2_KEY) == "smoke-k-fixed"
                  and nothing_else(),
                  f"10.5e.2b1: a refused key shown saves nothing over one fixed: {k.sets}")
            # Typed: saved, then SteamGridDB asked (not run here)
            typed = k.row()
            typed.row.set_text("smoke-k-typed")
            waits = bool(typed._timer)
            typed.flush()
            check(waits and k.sets == [(E2_KEY, False)]
                  and config.get_setting(E2_KEY) == "smoke-k-typed"
                  and spies.made() == ["tasks.in_thread"] and not typed._timer,
                  f"10.5e.2b1: a key typed is saved, then checked: {k.sets} {spies.made()}")
            k.sets.clear()
            spies.calls.clear()
            # Typed back to what is shown: nothing to save
            back = k.row()
            back.row.set_text("smoke-k-typing")
            back.row.set_text("smoke-k-typed")
            k.stored("smoke-k-other")
            back.flush()
            check(k.sets == [] and not back._timer and back.save_for_import()
                  and config.get_setting(E2_KEY) == "smoke-k-other" and nothing_else(),
                  f"10.5e.2b1: typed back, nothing saved over a newer key: {k.sets}")
            # Typed while the saved key changed: a conflict
            mine = k.row()
            mine.row.set_text("smoke-k-mine")
            k.stored("smoke-k-theirs")
            mine.flush()
            check(k.sets == [] and config.get_setting(E2_KEY) == "smoke-k-theirs"
                  and mine.row.get_text() == "smoke-k-theirs" and not mine._timer
                  and k.notes == [K_CONFLICT] and k.accepted == [] and spies.made() == [],
                  f"10.5e.2b1: a conflict told, the saved key kept: {k.sets} {k.notes}")
            k.notes.clear()
            mine.row.set_text("smoke-k-mine")
            k.stored("smoke-k-theirs2")
            check(not mine.save_for_import() and k.sets == []
                  and config.get_setting(E2_KEY) == "smoke-k-theirs2"
                  and mine.row.get_text() == "smoke-k-theirs2" and nothing_else(),
                  f"10.5e.2b1: a conflict before an import: refused, untold: {k.sets}")
            # Not saved (app.json can't be used): not tried again by itself
            failed = k.row()
            failed.row.set_text("smoke-k-fail")
            good = k.unusable()
            failed.flush()
            k.app.write_bytes(good)
            marked = failed.row.has_css_class("error")
            failed.flush()
            failed._timeout()
            check(marked and k.sets == [] and k.refusals == [("app.json", False)]
                  and not failed.save_for_import() and k.sets == []
                  and config.get_setting(E2_KEY) == "smoke-k-theirs2" and nothing_else(),
                  f"10.5e.2b1: a key not saved isn't tried again: {k.sets} {k.refusals}")
            failed.row.set_text("smoke-k-again")
            failed.flush()
            check(k.sets == [(E2_KEY, False)] and spies.made() == ["tasks.in_thread"]
                  and not failed.row.has_css_class("error"),
                  f"10.5e.2b1: typed again, tried again: {k.sets}")
            k.sets.clear()
            spies.calls.clear()
            k.refusals.clear()
            # Removing that fails: the key stays, not removed before an import
            gone = k.row()
            gone.row.set_text("")
            good = k.unusable()
            gone.flush()
            k.app.write_bytes(good)
            check(gone.row.has_css_class("error") and not gone.save_for_import()
                  and k.sets == [] and config.get_setting(E2_KEY) == "smoke-k-again"
                  and nothing_else(),
                  f"10.5e.2b1: a failed removal not taken as done: {k.sets}")
            # Emptied, app.json can't be used: no saved empty key
            cleared = k.row()
            cleared.row.set_text("")
            k.refusals.clear()
            good = k.unusable()
            result = cleared.save_for_import()
            untouched = k.row()                 # nothing typed: nothing to save
            untouched_result = untouched.save_for_import()
            k.app.write_bytes(good)
            check(not result and untouched_result and k.sets == []
                  and k.refusals == [("app.json", True)]
                  and cleared.row.has_css_class("error") and nothing_else(),
                  f"10.5e.2b1: an emptied key and unusable app.json refuse the "
                  f"import: {k.sets} {k.refusals}")
            # K2: typed and waiting, saved once before an import, silently
            k2 = k.row()
            k2.row.set_text("smoke-k-k2")
            check(k2.save_for_import() and k.sets == [(E2_KEY, True)]
                  and config.get_setting(E2_KEY) == "smoke-k-k2" and not k2._timer
                  and nothing_else() and k2.save_for_import()
                  and k.sets == [(E2_KEY, True)],
                  f"10.5e.2b1: saved once before an import, nothing asked or "
                  f"told: {k.sets} {spies.made()}")
        logged = session_log.LOG_FILE.read_text() if session_log.LOG_FILE.is_file() else ""
        check("smoke-k-" not in logged, "10.5e.2b1: no key in the log")
    yield "key rows save only what is typed", key_row_saves_only_what_is_typed

    def key_rows_replaced_change_nothing():
        """B1, B4: settle() saves a key typed and waiting, without asking
        SteamGridDB, telling it saved or calling accepted() (a conflict
        told as by flush()); then nothing more of the row, also no late
        answer. A cover search: closing it saves no key shown as read over
        one saved since; once its Games page was replaced, its key row
        saves, checks and tells nothing, a late answer neither, and no
        cover is downloaded."""
        held = win._covers_held
        with E2Spies(skip={"config.write_file", "config.set_setting",
                           "cover_search.CoverSearch"}) as spies, KeyRows() as k:
            try:
                def nothing_else():
                    return k.notes == [] and k.accepted == [] and spies.made() == []
                # settle(): saved as typed, nothing asked, told or accepted
                asked = k.row()
                asked.row.set_text("smoke-k-asked")
                asked.flush()
                answer = [a for w, a in spies.calls if w == "tasks.in_thread"][-1][1]
                k.sets.clear()
                spies.calls.clear()
                waiting = k.row()
                waiting.row.set_text("smoke-k-settle")
                waiting.settle()
                asked.settle()
                answer(None, None)                  # SteamGridDB took it, late
                check(k.sets == [(E2_KEY, False)] and waiting._retired
                      and config.get_setting(E2_KEY) == "smoke-k-settle"
                      and not waiting._timer and nothing_else(),
                      f"10.5e.2b1: settle() saves, asks and tells nothing: "
                      f"{k.sets} {k.notes} {spies.made()}")
                k.sets.clear()
                waiting.row.set_text("smoke-k-later")
                waiting.row.emit("entry-activated")
                waiting.flush()
                check(not waiting._timer and waiting.save_for_import()
                      and k.sets == [] and nothing_else(),
                      f"10.5e.2b1: a row replaced saves nothing more: {k.sets}")
                still = k.row()
                k.stored("smoke-k-still")
                still.settle()
                clash = k.row()
                clash.row.set_text("smoke-k-clash")
                k.stored("smoke-k-clash2")
                clash.settle()
                check(k.sets == [] and config.get_setting(E2_KEY) == "smoke-k-clash2"
                      and k.notes == [K_CONFLICT] and k.accepted == []
                      and spies.made() == [],
                      f"10.5e.2b1: settle() with nothing waiting or a conflict: "
                      f"nothing saved: {k.sets} {k.notes}")
                k.notes.clear()
                # A cover search closed: nothing saved over a key saved since
                k.stored(None)
                fresh = cover_search.CoverSearch(win.games_page, {"name": "Smoke K"})
                k.stored("smoke-k-prefs")           # e.g. in the preferences
                fresh._on_close(fresh.dialog)       # what closing it runs
                fresh.dialog.force_close()
                k.stored(None)
                again = cover_search.CoverSearch(win.games_page, {"name": "Smoke K"})
                k.stored("smoke-k-bad2")
                again.nav.replace([again._key_page()])  # as after a refused key
                k.stored("smoke-k-fixed2")
                again._on_close(again.dialog)
                again.dialog.force_close()
                check(k.sets == [] and config.get_setting(E2_KEY) == "smoke-k-fixed2"
                      and nothing_else(),
                      f"10.5e.2b1: closing a cover search saves no key as shown: {k.sets}")
                # Its Games page replaced: nothing of it any more
                k.stored(None)
                page = win.games_page
                old = cover_search.CoverSearch(page, {"name": "Smoke K"})
                old.key_row.row.set_text("good-k-early")
                old.key_row.flush()
                answer = [a for w, a in spies.calls if w == "tasks.in_thread"][-1][1]
                check(k.sets == [(E2_KEY, False)]
                      and config.get_setting(E2_KEY) == "good-k-early",
                      f"10.5e.2b1: typed before, saved: {k.sets}")
                k.sets.clear()
                spies.calls.clear()
                win._covers_held = True             # no download by the rebuild
                win.flush_live = lambda: None       # no live change written
                win.relocalize()
                answer(None, None)                  # SteamGridDB took it, late
                old.key_row.row.set_text("good-k-late")
                old.key_row.row.emit("entry-activated")
                old.key_row.flush()
                old._choose({"url": "https://smoke.invalid/c.png"}, Gtk.Stack(),
                            {"id": 1})
                old._on_close(old.dialog)
                check(page.retired and win.games_page is not page
                      and k.sets == [] and nothing_else()
                      and config.get_setting(E2_KEY) == "good-k-early"
                      and old.nav.get_visible_page().get_tag() == "key"
                      and not old.key_row._timer
                      and win.games_page.key_entry.row.get_text() == "good-k-early",
                      f"10.5e.2b1: the cover search of a page replaced changes "
                      f"nothing: {k.sets} {k.notes} {spies.made()}")
            finally:
                win._covers_held = held
                win.__dict__.pop("flush_live", None)
                close_dialogs(win)
        logged = session_log.LOG_FILE.read_text() if session_log.LOG_FILE.is_file() else ""
        check("smoke-k-" not in logged and "good-k-" not in logged,
              "10.5e.2b1: no key in the log")
    yield "key rows replaced change nothing", key_rows_replaced_change_nothing
    yield "no import told after it failed", lambda: check(
        import_notes == [] and j3_close_error() is None,
        f"10.5b: no success told for a failed import: {import_notes}")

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
        return tuning_state()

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
        imp["write"], window_module.write_tuning = window_module.write_tuning, \
            lambda permit, values: imp.setdefault("hw", []).append(values) \
            or device.TuningWriteResult(refused=tuple((a, "test") for a in values))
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
        real_replace = os.replace

        def full(source, target, **kwargs):
            folder = kwargs.get("dst_dir_fd")
            if target == "Community Rally.json" and folder is not None and os.path.samestat(
                    os.fstat(folder), config.CONFIG_DIR.stat()):
                raise OSError("Disk full")
            return real_replace(source, target, **kwargs)

        os.replace = full
        try:
            d.emit("response", "import")
            d.force_close()
        finally:
            os.replace = real_replace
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
        window_module.write_tuning = imp.pop("write")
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
        share["write"], window_module.write_tuning = window_module.write_tuning, \
            lambda permit, values: share.setdefault("hw", []).append(values) \
            or device.TuningWriteResult(refused=tuple((a, "test") for a in values))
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
        window_module.write_tuning = share.pop("write")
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

    def small_windows():
        """RT-07: the window can get no smaller than what everything in it
        needs, in the longer language too. With breakpoints GTK doesn't see
        to that: what didn't fit was cut off."""
        H, V = Gtk.Orientation.HORIZONTAL, Gtk.Orientation.VERTICAL
        smallest = (window_module.MIN_WIDTH, window_module.MIN_HEIGHT)
        check(tuple(win.get_size_request()) == smallest,
              f"smallest window: {win.get_size_request()}")
        before = (win._narrow, win._low, win._medium, win.layout)
        content = win.toasts.get_child()
        roles = win.axis_roles
        four = [_inputs.Axis("FANATEC Pedals", n, 0, 255, 0) for n in range(1, 5)]
        try:
            # Four pedals in the live strip, the most and widest there are
            win.axis_roles = dict(zip((a.key for a in four), (
                "throttle", "brake", "clutch", "handbrake")))
            win._rebuild_strip_pedals(four)
            check(len(win.strip_widgets) == 4, "four pedals in the strip")
            for win.layout in ("compact", "full"):
                win._apply_layout()
                for width, narrow, medium in ((smallest[0], True, True),
                                              (641, False, True),
                                              (1021, False, False)):
                    win._set_narrow(narrow, low=narrow)
                    win._set_medium(medium)
                    needs = content.measure(H, -1)[0]
                    check(needs <= width, f"{win.layout}: fits into {width} px: "
                          f"{needs} px, pages " + ", ".join(
                              str(win.views.get_child_by_name(k).measure(H, -1)[0])
                              for k in ("tuning", "presets", "games", "diagnostics")))
                    needs = content.measure(V, width)[0]
                    check(needs <= smallest[1],
                          f"{win.layout}: {width} px wide, fits into the height: {needs}")
                    check(win.strip_pedals.get_visible() == (not narrow),
                          "pedals left out of the live strip in a low window only")
                    check((win.preset_head.get_ancestor(Gtk.ScrolledWindow)
                           is not None) == narrow,
                          "head of the presets scrolls in a low window only")
            # The buttons next to the heading wrap below it instead
            row = win.preset_selection.button.get_parent()
            head = row.get_parent()
            check(head.measure(V, smallest[0])[0] > head.measure(V, 1021)[0]
                  and row.measure(V, 300)[0] > row.measure(V, 1021)[0],
                  "the buttons of the presets wrap")
        finally:
            win.layout = before[3]
            win._apply_layout()
            win._set_narrow(*before[:2])
            win._set_medium(before[2])
            win.axis_roles = roles
            win._rebuild_axes_list()
    yield "small windows", small_windows

    def game_menu_readable():
        """RT-08: the button on a picture is dark, its menu has the colours
        of the theme: below a widget with "osd" it was see-through."""
        button = win.games_page._game_menu(
            {"game": "dummy:menu", "name": "Menu", "preset": None, "auto": False})
        above, found = button.get_popover(), []
        while above is not None:
            found += [c for c in above.get_css_classes() if c == "osd"]
            above = above.get_parent()
        check(not found and button.get_first_child().has_css_class("osd"),
              f"game menu in the colours of the theme: {found}")
    yield "game menu readable", game_menu_readable

    def share_german():
        menu = win._share_menu(share["path"])
        section = menu.get_item_link(menu.get_n_items() - 1, "section")
        label = section.get_item_attribute_value(0, "label").get_string()
        check(label == "Mit der Community teilen …", f"menu in German: {label!r}")
        share_open(share["path"])
        d = share_dialog()
        check(d.get_title() == "Mit der Community teilen", f"German title: {d.get_title()}")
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
    yield "reload", lambda: win.lookup_action("reload").activate(None)

    # -- grids of a list built anew aren't kept (after the timed steps) ------
    own_grids = {"loose": config.preset_path("Grid Loose"),
                 "in folder": config.preset_path("Grid Folder")}

    def tile_grids(box):
        from understeer.ui import layout
        return [w for w in walk(box) if isinstance(w, layout.TileGrid)]

    def holds(grids, grid):
        return any(g is grid for g in grids)

    def built_anew(rebuild, columns, box, times=3):
        """rebuild() times over, the main loop not running in between: the
        grids columns held after each, and the grids shown after the last.
        The lists keep every grid alive: no two of them are one object, so
        "is" can't mistake a new grid for an old one."""
        held = []
        for _ in range(times):
            rebuild()
            held.append(list(columns._grids))
        return held, tile_grids(box)

    def only_last(held, shown, unshown):
        """Every grid shown is held; held are only grids of the last build:
        none of an earlier one, as many after each build (same presets),
        besides the ones shown just unshown ones, never put anywhere."""
        last = held[-1]
        return (all(holds(last, g) for g in shown)
                and not any(holds(last, g) for earlier in held[:-1] for g in earlier)
                and len({len(h) for h in held}) == 1
                and len(last) == len(shown) + unshown
                and sum(1 for g in last if g.get_parent() is None) == unshown)

    def empty_folders():
        """Folders without presets: each still gets a grid that isn't put
        on the page (its section says "Drag presets here")."""
        return sum(1 for folder, group in config.list_presets_by_folder(empty=True)
                   if folder is not None and not group)

    def rebuilt_grids():
        for preset_file in own_grids.values():
            if os.path.lexists(preset_file):
                raise AssertionError(f"test preset there already: {preset_file}")
        if "grid f" in (f.casefold() for f in config.list_folders()):
            raise AssertionError("test folder there already: Grid F")
        config.write_preset(own_grids["loose"], "Grid Loose", {"FF": 50})
        config.write_preset(own_grids["in folder"], "Grid Folder", {"FF": 51}, "Grid F")
        win._select_page("presets")
        held, shown = built_anew(win._rebuild_presets_list, win.preset_columns,
                                 win.presets_box)
        unshown = empty_folders()
        check(only_last(held, shown, unshown) and win.presets_flow is not None
              and holds(shown, win.presets_flow),
              f"T1: preset grids of the last build only: held "
              f"{[len(h) for h in held]} shown {len(shown)} empty folders {unshown}")
        # The axis analysis on axes of its own, as the input devices would
        # report them (see "live input"), whatever the steps before left:
        # the steering axis in the health check, one more in its device's
        # section; the axes as they were afterwards
        axes, monitor = win.axis_diagnostics, win.inputs
        kept = (monitor.axes, monitor.all_axes, monitor.devices, monitor.denied)
        own = [inputs.Axis("Grid Test Wheel", code, 0, 65535, 30000) for code in (0, 1)]
        monitor.axes = {a.key: a for a in own}
        monitor.all_axes = dict(monitor.axes)
        monitor.devices, monitor.denied = ["Grid Test Wheel"], []
        try:
            held, shown = built_anew(axes.rebuild, axes.columns, axes.column)
            check(len(shown) > 0 and only_last(held, shown, 0),
                  f"T1: axis grids of the last build only: held "
                  f"{[len(h) for h in held]} shown {len(shown)}")
        finally:
            monitor.axes, monitor.all_axes, monitor.devices, monitor.denied = kept
            axes.rebuild()          # the axes as they were
        # No preset without a folder: no grid made for them
        real_groups = config.list_presets_by_folder
        config.list_presets_by_folder = lambda empty=False: [
            g for g in real_groups(empty) if g[0] is not None]
        try:
            held, shown = built_anew(win._rebuild_presets_list, win.preset_columns,
                                     win.presets_box, times=2)
            unshown = empty_folders()
            check(only_last(held, shown, unshown) and win.presets_flow is None
                  and "Grid F" in win.folder_flows,
                  f"T3: no grid without loose presets: held {[len(h) for h in held]} "
                  f"shown {len(shown)} empty folders {unshown} {win.presets_flow}")
        finally:
            config.list_presets_by_folder = real_groups
        win._rebuild_presets_list()     # measured once idle, see below
    yield "grids of a rebuilt list", rebuilt_grids

    def rebuilt_grids_measured():
        from understeer.ui import layout
        try:
            grids = tile_grids(win.presets_box)
            places = [p for g in grids for p in walk(g)
                      if isinstance(p, Gtk.FlowBoxChild) and p.get_child() is not None
                      and p.get_child().get_visible()]
            # Each place lines up with the columns of the page ...
            shared = all(isinstance(p.get_layout_manager(), layout._ColumnLayout)
                         and p.get_layout_manager().columns is win.preset_columns
                         for p in places)
            # ... which were measured, and all of them ask for one width
            widths = {p.measure(Gtk.Orientation.HORIZONTAL, -1)[1] for p in places}
            filled = [g for g in grids if any(p.get_parent() is g for p in places)]
            check(shared and len(widths) == 1 and len(filled) >= 3
                  and win.preset_columns.width > 0,
                  f"T2: rebuilt grids in one width: {shared} {widths} {len(filled)} "
                  f"{win.preset_columns.width}")
        finally:
            for preset_file in own_grids.values():
                preset_file.unlink(missing_ok=True)
            config.delete_folder("Grid F")
            win._presets_changed()
    yield "grids of a rebuilt list measured", rebuilt_grids_measured


def trace_timing(event, since=None, **fields):
    """With SMOKE_TRACE set (not empty), for timing the steps: one line
    "SMOKE_TIMING <event> t=<time.monotonic() in s> <field>=<value> ..."
    to stderr at once, with duration_ms since since (a t this returned);
    returns its t. Without it: nothing, and None."""
    if not os.environ.get("SMOKE_TRACE"):
        return None
    now = time.monotonic()
    told = "".join(f" {key}={value}" for key, value in fields.items())
    if since is not None:
        told += f" duration_ms={(now - since) * 1000:.3f}"
    print(f"SMOKE_TIMING {event} t={now:.6f}{told}", file=sys.stderr, flush=True)
    return now


def main():
    application = app.TunerApplication()

    def gate_lost(where):
        """Whether the error gate stopped working (decision 8): then a
        failure, no further step, the app quit; never put back."""
        problems = error_gate.problems()
        for problem in problems:
            failures.append(f"error gate not effective {where}: {problem}")
        if problems:
            application.quit()
        return bool(problems)

    def run_steps():
        if started:     # activated again, e.g. by showing the window
            return False
        started.append(True)
        win = application.get_active_window()
        check(isinstance(win, Adw.ApplicationWindow), "main window shown")
        it = steps(win)
        begun = []          # the names of the steps begun, in order

        def next_step():
            if gate_lost("before the next step"):
                return False
            try:
                name, fn = next(it)
                if os.environ.get("SMOKE_TRACE"):
                    print("step:", name, file=sys.stderr, flush=True)
            except StopIteration:
                trace_timing("FINISHED", steps=len(begun))
                finished.append(True)
                application.quit()
                return False
            begun.append(name)
            number = len(begun)     # names can repeat, numbers don't
            since = trace_timing("BEGIN", step=number, name=repr(name))
            ended = "aborted"       # left by an exception that isn't caught here
            try:
                # Its ERROR records judged when it ends (smoke_errors.py)
                with error_gate.scope(name, probe=name == PROBE_STEP) as scope:
                    scope.expect_all(step_errors(name))
                    fn()
                ended = "returned"  # only that: its checks may have failed
                steps_done.append(name)
            except Exception:
                ended = "raised"
                failures.append(f"step {name}: " + traceback.format_exc())
            finally:
                if since is not None:
                    trace_timing("END", since, step=number, outcome=ended)
            return not gate_lost(f"after the step {name!r}")
        GLib.timeout_add(STEP_MS, next_step)
        return False

    application.connect("activate", lambda a: GLib.timeout_add(1500, run_steps))
    # The steps take STEP_MS each (about 80 s for all of them), and many run
    # long synchronous checks of their own (rebuilding the window for another
    # language among them): this leaves them room to finish. A hang still ends
    # here; test_ui.py's 180 s for the process is the limit beyond that.
    trace_timing("TIMER_ARMED", limit_s=170)
    GLib.timeout_add_seconds(170, lambda: (failures.append("timeout"),
                                           trace_timing("TIMEOUT"),
                                           application.quit()))
    # setup() takes every handler away: the gate put back right after,
    # once; what it judged before is kept (K1)
    if error_gate.after_setup(session_log.setup()):
        config.migrate_config()
        application.run([])
    else:
        failures.append("the error gate doesn't work after session_log.setup(): "
                        "nothing run")
    error_gate.finish()
    if finished and error_gate.probe_accepted != 1:
        failures.append(f"error gate probe: {error_gate.probe_accepted} records "
                        "accepted, not 1")
    failures.extend(f"log: {f}" for f in error_gate.failures)
    if not finished and "timeout" not in failures:
        failures.append("the app ended before all steps ran")
    print(f"steps done: {len(steps_done)}")
    print(f"expected ERROR records: {error_gate.accepted}, "
          f"probe: {error_gate.probe_accepted}")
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
