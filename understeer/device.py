"""Reading and writing the wheelbase settings in sysfs, without GTK."""
import glob
import grp
import logging
import os
import pwd
import re
import shlex
import shutil
import stat
import subprocess
import time
import weakref
from dataclasses import dataclass, field

SYSFS_GLOB  = "/sys/class/ftec_tuning/*"
RUMBLE_GLOB = "/sys/bus/hid/devices/*/rumble"

log = logging.getLogger("understeer.device")

# The group the udev rule of hid-fanatecff (fanatec.rules) is meant to give
# access to the wheelbase. What that covers depends on the driver and its
# rule: the hints below look at the actual permissions of each file.
# Understeer installs no rule of its own and changes no permissions: only
# joining this group is offered (join_group()).
GAMES_GROUP = "games"

# The rule older versions of Understeer installed ("Set Up") or the README
# told to install: looked at only, never changed or removed here. The three
# versions differ in what they allow; all of them change access to the
# wheelbase beside the rule of the driver.
OLD_UDEV_RULE_PATH = "/etc/udev/rules.d/99-fanatec-tuner.rules"
# Its contents as they were written, byte for byte: the app wrote them with
# printf %s, the README with tee, both ending in a newline.
OLD_UDEV_RULES = (
    # README until July 2026
    'SUBSYSTEM=="ftec_tuning", ACTION=="add", TAG+="uaccess"\n'
    'SUBSYSTEM=="hid", DRIVERS=="fanatecff", ACTION=="add", TAG+="uaccess"\n',
    # README from July 2026, the app until November 2026
    'ACTION!="add|change", GOTO="fanatec_tuner_end"\n'
    "\n"
    'SUBSYSTEM=="ftec_tuning", RUN+="/bin/sh -c \'find /sys%p -type f -exec chmod 666 {} +\'"\n'
    'SUBSYSTEM=="hid", DRIVER=="fanatec", RUN+="/bin/sh -c \'chmod 666 /sys%p/rumble 2>/dev/null\'"\n'
    "\n"
    'LABEL="fanatec_tuner_end"\n',
    # README and the app until 2.4.0-beta.4
    'ACTION!="add|change", GOTO="fanatec_tuner_end"\n'
    "\n"
    'SUBSYSTEM=="ftec_tuning", RUN+="/bin/sh -c \'find /sys%p -type f -exec chmod 666 {} +\'"\n'
    'SUBSYSTEM=="hid", DRIVER=="fanatec", RUN+="/bin/sh -c \'chmod 666 /sys%p/rumble 2>/dev/null\'"\n'
    'SUBSYSTEM=="input", KERNEL=="event*", ATTRS{idVendor}=="0eb7", MODE="0644"\n'
    "\n"
    'LABEL="fanatec_tuner_end"\n',
)
_OLD_RULE_LIMIT = 4096      # bytes read at most: more is none of them


def find_device_path():
    candidates = [p for p in glob.glob(SYSFS_GLOB) if os.path.isdir(p)]
    valid = [p for p in candidates if os.path.exists(os.path.join(p, "FF"))]
    return valid[0] if valid else (candidates[0] if candidates else None)


def model_id(device_path):
    """Vendor and product id of the wheelbase, e.g. "0EB7:0020".

    The driver names the folder after the HID device ("0003:0EB7:0020.0005");
    the number after the dot changes on every reconnect, so it is left out.
    Other names are returned unchanged.
    """
    name = os.path.basename(os.path.normpath(device_path))
    m = re.fullmatch(r"[0-9A-Fa-f]{4}:([0-9A-Fa-f]{4}):([0-9A-Fa-f]{4})\.[0-9A-Fa-f]+",
                     name)
    return f"{m[1]}:{m[2]}".upper() if m else name


# Names for the ids hid-fanatecff reports (from its hid-ftec.h). Product
# names, so they aren't translated.
WHEEL_BASES = {          # USB product id
    0x0001: "ClubSport Wheel Base V2",
    0x0004: "ClubSport Wheel Base V2.5",
    0x0005: "CSL Elite Wheel Base (PS4)",
    0x0006: "Podium Wheel Base DD1",
    0x0007: "Podium Wheel Base DD2",
    0x0011: "CSR Elite Wheel Base",
    0x0020: "CSL DD",
    0x0E03: "CSL Elite Wheel Base",
}
RIMS = {                 # rim_id
    0x01: "ClubSport Steering Wheel BMW M3 GT2",
    0x02: "ClubSport Steering Wheel F1",
    0x03: "ClubSport Steering Wheel Porsche 918 RSR",
    0x04: "ClubSport Universal Hub",
    0x06: "ClubSport Universal Hub for Xbox One",
    0x07: "CSL Steering Wheel P1 for Xbox One",
    0x08: "CSL Steering Wheel P1 V2",
    0x09: "CSL Elite Steering Wheel McLaren GT3",
    0x0A: "ClubSport Steering Wheel Formula V2",
    0x0B: "CSL Elite Steering Wheel McLaren GT3 V2",
    0x0C: "Podium Button Module Endurance",
    0x0D: "CSL Elite Steering Wheel WRC",
    0x0E: "Podium Steering Wheel Bentley GT3",
    0x0F: "Podium Steering Wheel BMW M4 GT3",
    0x10: "Podium Steering Wheel GT",
    0x11: "CSL Universal Hub",
    0x12: "CSL Elite Steering Wheel WRC",
    0x13: "ClubSport Steering Wheel BMW GT2 V2",
    0x14: "ClubSport Steering Wheel RS",
    0x15: "ClubSport Universal Hub V2",
    0x16: "ClubSport Steering Wheel F1 Esports V2",
    0x18: "Podium Steering Wheel GT X",
}


def wheel_info(device_path):
    """What the driver tells about the wheelbase and the wheel on it:
    {"base": name or None, "base_firmware", "rim_id", "rim_firmware"}.

    The wheelbase firmware comes with hid-fanatecff 0.2.3, rim_id and the
    wheel's firmware with its master from October 2026 (no numbered release
    yet); with older drivers they are None. rim_id 0 means no wheel was
    reported yet. The files belong to the HID device, the parent of the
    tuning folder.
    """
    hid = os.path.join(device_path, "device")
    product = model_id(device_path).partition(":")[2]
    try:
        base = WHEEL_BASES.get(int(product, 16))
    except ValueError:
        base = None
    rim_id = read_int(os.path.join(hid, "rim_id"))
    return {"base": base,
            "base_firmware": read_int(os.path.join(hid, "fw_version")),
            "rim_id": rim_id or None,
            "rim_firmware": read_int(os.path.join(hid, "fw_version_rim"))
            if rim_id else None}


# The steering angle (SEN) per wheelbase, as hid-fanatecff allows it
# ("max_range" in its hid-ftec.c). Writing 0 sets the largest value; on
# most wheelbases that is one step past the largest angle and stands for
# Auto (AUT in the tuning menu of the wheelbase). The others get their
# largest angle.
DIRECT_DRIVE = {0x0006, 0x0007, 0x0020}     # Podium DD1, DD2, CSL DD
UP_TO_900 = {0x0001, 0x0004, 0x0011, 0x0197}  # ClubSport V2, V2.5, CSR Elite, Porsche 911


def steering_range(device_path):
    """(largest steering angle, the value the driver reports for Auto or
    None if the wheelbase has no Auto) of the wheelbase."""
    try:
        product = int(model_id(device_path).partition(":")[2], 16)
    except ValueError:
        product = None
    if product in DIRECT_DRIVE:
        return 2520, 2530
    if product in UP_TO_900:
        return 900, None
    return 1080, 1090           # CSL Elite and the driver's default


def find_rumble_path():
    matches = glob.glob(RUMBLE_GLOB)
    return matches[0] if matches else None


def can_write(device_path):
    """sysfs dirs are rarely writable even when their files are, so test FF."""
    attr = os.path.join(device_path, "FF")
    return os.access(attr if os.path.exists(attr) else device_path, os.W_OK)


def games_membership():
    """How the user belongs to the "games" group (GAMES_GROUP): (state, gid).

    state: "session" if this session has the group, so its rights apply
    now; "primary" if it is the user's primary group, or "listed" if the
    user is listed as its member, but this session doesn't have it yet
    (after logging in again it will); "none" if the user is no member;
    "missing" (gid None) if there is no such group. Looks only."""
    try:
        group = grp.getgrnam(GAMES_GROUP)
    except KeyError:
        return "missing", None
    gid, members = group.gr_gid, group.gr_mem
    if gid in os.getgroups() or gid in (os.getgid(), os.getegid()):
        return "session", gid
    try:
        user = pwd.getpwuid(os.getuid())
    except KeyError:
        return "none", gid
    if user.pw_gid == gid:
        return "primary", gid
    if user.pw_name in members:
        return "listed", gid
    return "none", gid


def _hint_for(state):
    if state == "none":
        return "join", GAMES_GROUP
    if state in ("primary", "listed"):
        return "relogin", GAMES_GROUP
    return "driver", None


def permission_hint(device_path):
    """How the user can get write access to the tuning settings, which the
    udev rule of hid-fanatecff hands to the "games" group.

    Returns ("join", "games") if joining that group would help,
    ("relogin", "games") if the user is a member but this session doesn't
    have the group yet, or ("driver", None) if joining can't help: the
    settings aren't writable for that group (the driver's rule is missing
    or doesn't apply), there is no such group, or this session has it and
    still can't write. Looks only; nothing is changed.
    """
    try:
        st = os.stat(os.path.join(device_path, "FF"))
    except OSError:
        return "driver", None
    state, gid = games_membership()
    if gid is None or st.st_gid != gid or not st.st_mode & stat.S_IWGRP:
        return "driver", None
    return _hint_for(state)


def _games_could_read(devnode, gid):
    """Whether joining the group gid would let this user read devnode: True
    if it belongs to that group, the group may read it and the user doesn't
    own it (then the owner's rights count, not the group's); False if not;
    None if that can't be checked. Looks only."""
    try:
        st = os.stat(devnode)
    except (OSError, TypeError, ValueError):
        return None
    if st.st_uid == os.getuid():
        return False
    return st.st_gid == gid and bool(st.st_mode & stat.S_IRGRP)


def input_permission_hint(devnodes):
    """As permission_hint(), for the wheel's input devices that can't be
    read (devnodes, as InputMonitor.denied lists them). Each of them is
    looked at: joining the "games" group can only help for one that
    belongs to that group and that the group may read.

    Returns (kind, group, complete). kind "join" if the user is no member
    and joining would help for at least one of them, "relogin" if the user
    is a member but this session doesn't have the group yet; group is then
    "games", and complete tells whether that helps for every one of them
    (False: some stay unreadable for another reason, or can't be checked).
    ("none", None, False) if joining can't help or that can't be checked:
    no such group, this session has it already and still can't read them,
    none of them is readable for the group, or nothing to look at. Looks
    only; nothing is changed."""
    state, gid = games_membership()
    if gid is None or state not in ("none", "primary", "listed") or not devnodes:
        return "none", None, False
    helped = [_games_could_read(d, gid) for d in devnodes]
    if True not in helped:
        return "none", None, False
    kind = "join" if state == "none" else "relogin"
    return kind, GAMES_GROUP, all(h is True for h in helped)


def old_udev_rule(path=OLD_UDEV_RULE_PATH):
    """Whether the udev rule older versions of Understeer installed is
    there: None if there is no file at path; "understeer" if it is a plain
    file that holds exactly one of OLD_UDEV_RULES; "other" if it is a plain
    file that was read and holds something else (another content, changed,
    not UTF-8, or too long to be one of them); "unknown" if that can't be
    checked (a link, not a plain file, unreadable, a read error, or the
    path can't be looked at): then nothing is said about what it is.
    Reads at most _OLD_RULE_LIMIT bytes; never changes or deletes
    anything."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        return "unknown"    # a link, unreadable, ...
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return "unknown"
        data = os.read(fd, _OLD_RULE_LIMIT + 1)
    except OSError:
        return "unknown"
    finally:
        os.close(fd)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return "other"
    return "understeer" if text in OLD_UDEV_RULES else "other"


def read_int(path):
    try:
        with open(path) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


STANDARD_SLOTS = (0, 1)     # Auto and Custom (A SET, C SET on a CSL DD)
AUTO = 0                    # the number of the slot Auto

# The models (model_id(), e.g. "0EB7:0020") of which the app may offer Auto
# in the Advanced menu as a slot to switch to. None for now: the only
# identification there is, the USB product id, is shared (0EB7:0020 is a
# CSL DD, a DD Pro and a ClubSport DD; hid-fanatecff can't tell them apart
# either, see FUL in hid-ftecff-tuning.c), and no firmware is shown to take
# SLOT=auto in Advanced mode. An Advanced menu already on Auto is no part of
# this: it is read and shown as it is (observable_slots()).
ADVANCED_AUTO_MODELS = frozenset()


def advanced_auto_offered(hid_folder):
    """Whether Auto may be offered as a slot to switch to in the Advanced
    menu of the wheelbase whose HID folder is hid_folder (the fourth item
    of tuning_identity()): only a model of ADVANCED_AUTO_MODELS, told from
    the name of that folder. A folder that is none, or that doesn't name a
    model (model_id() gives its name back unchanged), offers nothing."""
    if not isinstance(hid_folder, str) or not hid_folder:
        return False
    return model_id(hid_folder) in ADVANCED_AUTO_MODELS


def slots_in_menu(advanced, count, auto=False):
    """The slots the tuning menu offers to switch to, Auto (0) first: in
    Standard mode (advanced False) Auto and Custom, which the driver
    reports as auto and 1; in Advanced mode slots 1 to count, and Auto
    before them if auto (advanced_auto_offered())."""
    if advanced is False:
        return list(STANDARD_SLOTS)
    return ([AUTO] if auto else []) + list(range(1, count + 1))


def read_slot(path):
    """The tuning slot the wheelbase is on: its number, 0 for its Auto
    setup (the driver writes "auto" then), None if path (the SLOT file)
    can't be read."""
    try:
        with open(path) as f:
            text = f.read().strip()
        return 0 if text == "auto" else int(text)
    except (OSError, ValueError):
        return None


def read_advanced_mode(path):
    """Whether the tuning menu is in Advanced mode: True, False for
    Standard, None if path (the advanced_mode file) can't be read or holds
    something else.

    hid-fanatecff writes "1" or "0" there (hid-ftecff-tuning.c); before the
    wheelbase has reported its settings it says 0.
    """
    value = read_int(path)
    return bool(value) if value in (0, 1) else None


# -- Telling whether tuning settings may be written --------------------------
# Building blocks only: they look, they never write. hid-fanatecff 0.3.0
# numbers the slots as the wheelbase does and added CENTER (the center
# calibration) to the tuning folder; older drivers number them one off. Its
# presence is a sign of that interface, no proof of a driver version: a fork
# or backport may have one without the other.

CENTER = "CENTER"           # never opened, never written by Understeer
TUNING_CLASS = "ftec_tuning"    # the device class of the tuning folders

# slot_interface(): what the tuning folder looks like
INTERFACE_OK = "ok"              # CENTER, rim_id, no wheel_id: 0.3.0 numbering
INTERFACE_OUTDATED = "outdated"  # a tuning folder without CENTER
INTERFACE_CONFLICT = "conflict"  # CENTER or rim_id no plain file, rim_id
                                 # missing, or wheel_id beside them
INTERFACE_UNKNOWN = "unknown"    # no tuning folder, or it can't be looked at


def _text_path(path):
    """path (str, bytes or a path object) as str; bytes that aren't UTF-8
    are kept as surrogates (os.fsdecode()). TypeError for anything else,
    ValueError for a NUL in it (no path can have one)."""
    path = os.fsdecode(os.fspath(path))
    if chr(0) in path:
        raise ValueError("NUL in a path")
    return path


def slot_interface(tuning):
    """Which tuning interface the folder tuning (find_device_path(), str,
    bytes or a path object) has, from metadata only (stat and lstat;
    CENTER and rim_id are never opened): one of INTERFACE_OK,
    INTERFACE_OUTDATED, INTERFACE_CONFLICT, INTERFACE_UNKNOWN. OK is
    CENTER as a plain file and, in its HID folder ("device"), rim_id as a
    plain file and no wheel_id: the interface of hid-fanatecff 0.3.0, no
    proof of a driver version. Only INTERFACE_OK can allow slot-dependent
    writes; whatever can't be told is never INTERFACE_OK. What other
    attributes (SLOT, ...) are there plays no part."""
    if not tuning:
        return INTERFACE_UNKNOWN
    try:
        tuning = _text_path(tuning)
        if not stat.S_ISDIR(os.stat(tuning).st_mode):
            return INTERFACE_UNKNOWN
        center = os.lstat(os.path.join(tuning, CENTER))
    except FileNotFoundError:
        # The folder itself gone, or no CENTER in it
        return (INTERFACE_OUTDATED if os.path.isdir(tuning)
                else INTERFACE_UNKNOWN)
    except (OSError, ValueError, TypeError):
        return INTERFACE_UNKNOWN
    if not stat.S_ISREG(center.st_mode):
        return INTERFACE_CONFLICT       # a link, a folder, ...
    # The driver before October 2026 reported the wheel in HID/wheel_id;
    # from then on in HID/rim_id, before CENTER came
    hid = os.path.join(tuning, "device")
    try:
        if not stat.S_ISDIR(os.stat(hid).st_mode):
            return INTERFACE_UNKNOWN
        os.lstat(os.path.join(hid, "wheel_id"))
    except FileNotFoundError:
        if not os.path.isdir(hid):
            return INTERFACE_UNKNOWN
    except (OSError, ValueError):
        return INTERFACE_UNKNOWN
    else:
        return INTERFACE_CONFLICT
    try:
        rim_id = os.lstat(os.path.join(hid, "rim_id"))
    except FileNotFoundError:
        return INTERFACE_CONFLICT       # CENTER without rim_id
    except (OSError, ValueError):
        return INTERFACE_UNKNOWN
    return INTERFACE_OK if stat.S_ISREG(rim_id.st_mode) else INTERFACE_CONFLICT


# read_slot_strict(): whether the slot allows writing
SLOT_READY = "ready"          # auto or a slot the driver can switch to
SLOT_NOT_READY = "not ready"  # -1 (driver not set up yet) or not readable
SLOT_INVALID = "invalid"      # anything else, 0 too: never ready
_SLOT_LIMIT = 64              # bytes read at most
_SLOT_NUMBER = re.compile(r"[1-9][0-9]*")
_SLOT_SPACE = " \t\r\n"       # all parse_slot() takes away around the text
# O_NOFOLLOW: no link followed; O_NONBLOCK: a FIFO put there doesn't block
# open(); O_NOCTTY: a terminal there doesn't become the controlling one
_SLOT_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY


def parse_slot(text, count):
    """(state, slot) for the text of a SLOT file: (SLOT_READY, 0) for
    "auto", (SLOT_READY, n) for a slot n from 1 to count, (SLOT_NOT_READY,
    None) for -1, else (SLOT_INVALID, None): 0, other numbers, empty or
    other text. Only spaces, tabs, CR and LF around it are ignored; any
    other control character makes it SLOT_INVALID."""
    text = text.strip(_SLOT_SPACE)
    if text == "auto":
        return SLOT_READY, 0
    if text == "-1":
        return SLOT_NOT_READY, None
    if _SLOT_NUMBER.fullmatch(text) and int(text) <= count:
        return SLOT_READY, int(text)
    return SLOT_INVALID, None


def read_slot_strict(path, count):
    """parse_slot() of the SLOT file path; (SLOT_NOT_READY, None) if it
    can't be read, (SLOT_INVALID, None) if it isn't a plain file, too long
    or not text. Doesn't follow a link (_SLOT_FLAGS); reads until the end
    of the file, but no more than _SLOT_LIMIT + 1 bytes in all: a short
    read is no end. A read error, also after a part was read, is
    (SLOT_NOT_READY, None); so is a path that can't be opened at all (a
    NUL in it, not a path). read_slot() stays as it is for showing the
    slot."""
    state, text = _read_text_strict(path)
    return parse_slot(text, count) if state == SLOT_READY else (state, None)


def _read_text_strict(path):
    """(SLOT_READY, text) for the ASCII text of the small attribute file
    path, read as read_slot_strict() tells; else (SLOT_NOT_READY, None) or
    (SLOT_INVALID, None)."""
    try:
        fd = os.open(path, _SLOT_FLAGS)
    except (OSError, ValueError, TypeError):
        return SLOT_NOT_READY, None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return SLOT_INVALID, None
        data = b""
        while len(data) <= _SLOT_LIMIT:
            part = os.read(fd, _SLOT_LIMIT + 1 - len(data))
            if not part:
                break           # the end of the file
            data += part
    except OSError:
        return SLOT_NOT_READY, None
    finally:
        os.close(fd)
    if len(data) > _SLOT_LIMIT:
        return SLOT_INVALID, None
    try:
        return SLOT_READY, data.decode("ascii")
    except UnicodeDecodeError:
        return SLOT_INVALID, None


def parse_mode(text):
    """(SLOT_READY, advanced) for the text of an advanced_mode file: "1"
    Advanced (True), "0" Standard (False); else (SLOT_INVALID, None). Only
    spaces, tabs, CR and LF around it are ignored."""
    text = text.strip(_SLOT_SPACE)
    if text in ("0", "1"):
        return SLOT_READY, text == "1"
    return SLOT_INVALID, None


def read_mode_strict(path):
    """parse_mode() of the advanced_mode file path, read as
    read_slot_strict() reads SLOT; (SLOT_NOT_READY, None) if it can't be
    read."""
    state, text = _read_text_strict(path)
    return parse_mode(text) if state == SLOT_READY else (state, None)


# read_value_strict(): what the file of a tuning value gave when read
VALUE_READY = "ready"           # a whole number, as text the driver wrote
VALUE_MISSING = "missing"       # no such file (ENOENT)
VALUE_UNREADABLE = "unreadable"     # it couldn't be opened or read
VALUE_INVALID = "invalid"       # not a plain file, too long, not a number
_VALUE_NUMBER = re.compile(r"-?[0-9]+")


def read_value_strict(path):
    """(state, value, error) of the tuning value file path, read now:
    (VALUE_READY, number, None) for the text of a whole number (only
    spaces, tabs, CR and LF around it ignored); (VALUE_MISSING, None,
    ENOENT) if there is no such file; (VALUE_UNREADABLE, None, errno) if
    it can't be opened or read (errno None if it can't be told, also a
    path that can't be one, e.g. with a NUL in it), also after a part was
    read; (VALUE_INVALID, None, None) for anything else: not a plain file,
    more than _SLOT_LIMIT bytes, not ASCII, empty or no whole number.
    Reads as read_slot_strict() does: no link followed (a link is
    VALUE_UNREADABLE with ELOOP), until the end of the file. Only reads,
    and tells nothing about whether the value fits the setting (see
    settings.plausible()). read_int() stays as it is for its callers."""
    try:
        fd = os.open(path, _SLOT_FLAGS)
    except FileNotFoundError as e:
        return VALUE_MISSING, None, e.errno
    except OSError as e:
        return VALUE_UNREADABLE, None, e.errno
    except (ValueError, TypeError):
        return VALUE_UNREADABLE, None, None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return VALUE_INVALID, None, None
        data = b""
        while len(data) <= _SLOT_LIMIT:
            part = os.read(fd, _SLOT_LIMIT + 1 - len(data))
            if not part:
                break           # the end of the file
            data += part
    except OSError as e:
        return VALUE_UNREADABLE, None, e.errno
    finally:
        os.close(fd)
    if len(data) > _SLOT_LIMIT:
        return VALUE_INVALID, None, None
    try:
        text = data.decode("ascii").strip(_SLOT_SPACE)
    except UnicodeDecodeError:
        return VALUE_INVALID, None, None
    if not _VALUE_NUMBER.fullmatch(text):
        return VALUE_INVALID, None, None
    return VALUE_READY, int(text), None


def tuning_identity(tuning):
    """What tells this tuning folder from another one that took its place
    (plugged in again, another wheelbase): (real path, st_dev, st_ino, real
    path of its HID folder or None), or None if the folder can't be looked
    at (also a path that can't be one). Two equal identities are no proof
    of the same device."""
    if not tuning:
        return None
    try:
        tuning = _text_path(tuning)
        folder = os.path.realpath(tuning)
        st = os.stat(folder)
    except (OSError, ValueError, TypeError):
        return None
    if not stat.S_ISDIR(st.st_mode):
        return None
    hid = os.path.join(tuning, "device")
    hid = os.path.realpath(hid) if os.path.isdir(hid) else None
    return (folder, st.st_dev, st.st_ino, hid)


def is_tuning_path(path):
    """Whether path is (or would be) a file of a tuning folder, by where it
    is, not by what is there: whether the path as given, normalised or
    resolved has a folder named TUNING_CLASS in it, or its folder is one
    of the tuning folders (SYSFS_GLOB). True also for a file that doesn't
    exist (SLOT, CENTER, ... gone) and for anything below such a folder.
    path may be str, bytes or a path object; one that can't be told (a NUL
    in it, not a path, resolving fails) counts as one: fail closed."""
    try:
        path = _text_path(path)
        real = os.path.realpath(path)
        for form in (path, os.path.normpath(path), real):
            if TUNING_CLASS in form.split(os.sep)[:-1]:
                return True
        folder = os.path.dirname(real)
        return any(os.path.realpath(p) == folder for p in glob.glob(SYSFS_GLOB))
    except (OSError, ValueError, TypeError):
        return True


def _is_center(path):
    """Whether path (str, bytes or a path object) names CENTER, as given,
    normalised or resolved; also True if that can't be told (fail
    closed)."""
    try:
        path = _text_path(path)
        return CENTER in {os.path.basename(path),
                          os.path.basename(os.path.normpath(path)),
                          os.path.basename(os.path.realpath(path))}
    except (OSError, ValueError, TypeError):
        return True


# -- Writing tuning settings under a permit ----------------------------------
# The only way left to write the tuning folder: write_values() refuses
# every tuning path, TuningMode only reads (the app's callers move over to
# this all at once). A write
# is bound to what the user acted on (TuningExpectation, read when the user
# acts, never right before the write) and to one operation (TuningPermit);
# everything is read again from the folder before each single write. A
# write the driver took is no confirmation by the wheelbase, and nothing
# read back is one either: the driver changes its copy of the settings
# before sending them (also when sending fails), reports from the
# wheelbase may change that copy meanwhile, and the driver doesn't
# synchronise the two (ftecff_raw_event() copies a report into it without
# a lock, hid-ftecff.c). So after a value write that failed from os.write()
# on, the guard holds value writes back (REFUSED_LOCKED): the next one
# would send the failed value along (hid-fanatecff 0.3.0,
# hid-ftecff-tuning.c ftec_tuning_write() sends the whole copy). That hold
# lives in this process only: once Understeer ends it is gone, while the
# driver may still hold the failed value; starting the app again is no
# safe way out of it. Switching slot or menu stays allowed: the driver
# sends those from a buffer of their own (ftec_tuning_select(),
# ftec_tuning_advanced_mode_store()). All of it is checked in this process
# only, between looking and writing other programs and the wheelbase may
# change things: no atomicity is claimed.

MAX_SLOTS = 5               # the driver switches to slots 1-5, on every base
SLOT_CONFIRM_SECONDS = 2.0  # how long a slot switch gets to be read back
MODE_CONFIRM_SECONDS = 5.0  # ... and a switch of the tuning menu

OP_VALUES = "values"        # settings of the slot (FF, SEN, ...)
OP_SLOT = "slot"            # switching the slot
OP_MODE = "mode"            # switching Standard/Advanced
# What each operation may write: nothing else, never RESET or CENTER. The
# values are the settings hid-fanatecff 0.3.0 has (FTEC_TUNING_ATTRS).
_OP_ATTRS = {
    OP_VALUES: frozenset({"SEN", "FF", "SHO", "BLI", "FFS", "DRI", "FOR",
                          "SPR", "DPR", "NDP", "NFR", "brF", "FEI", "ACP",
                          "INT", "NIN", "FUL"}),
    OP_SLOT: frozenset({"SLOT"}),
    OP_MODE: frozenset({"advanced_mode"}),
}
_NEVER = frozenset({CENTER, "RESET"})

# Why a write isn't allowed (TuningWriteResult.refused, check_tuning())
REFUSED_BUSY = "a switch isn't settled"
REFUSED_FOLDER = "no tuning folder"
# ... also another state seen since (TuningGuard.observed)
REFUSED_GENERATION = "another wheelbase generation"
REFUSED_IDENTITY = "another tuning folder"
REFUSED_INTERFACE = "not the tuning interface of hid-fanatecff 0.3.0"
REFUSED_SLOT = "not the slot expected"
REFUSED_MODE = "not the tuning menu expected"
REFUSED_NOT_PERMITTED = "a slot the tuning menu doesn't have"
REFUSED_AUTO_READ_ONLY = "the values of Auto are read only"
REFUSED_OPERATION = "no such operation"
REFUSED_ATTRIBUTE = "not an attribute of this operation"
REFUSED_VALUE = "not a value of this operation"
REFUSED_PERMIT = "no permit"
REFUSED_SPENT = "permit already used"
REFUSED_MISSING = "attribute not there"
REFUSED_NOT_PLAIN = "attribute not a plain file"
REFUSED_LOCKED = "a failed value write may linger in the driver"
REFUSED_UNCHANGED = "no new state of the wheelbase read"
REFUSED_CHANGE = "not the switch held"

# Opened to write: no link followed, never made or truncated, no waiting
# on a FIFO, no terminal taken, not handed on to programs started
_WRITE_FLAGS = (os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY
                | os.O_CLOEXEC)
# The tuning folder, opened to write in it: no link followed
_FOLDER_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def observable_slots(advanced, count):
    """The slots the wheelbase may be on and be read as a valid state: in
    Standard mode (advanced False) Auto (0) and slot 1, in Advanced mode
    Auto and slots 1 to count, at most MAX_SLOTS; none if the mode or count
    isn't known. Says nothing about what may be written: Auto is a valid
    state whose values are read only (REFUSED_AUTO_READ_ONLY), and not
    every model takes a switch to Auto in Advanced mode (selectable_slots())."""
    if advanced is False:
        return STANDARD_SLOTS
    if advanced is True and type(count) is int:
        return (AUTO, *range(1, min(count, MAX_SLOTS) + 1))
    return ()


def selectable_slots(advanced, count, auto=False):
    """The slots a write may switch to: in Standard mode Auto and slot 1,
    in Advanced mode slots 1 to count, at most MAX_SLOTS, and Auto if auto
    (advanced_auto_offered(): only for a model shown to take it); none if
    the mode or count isn't known."""
    if advanced is False:
        return STANDARD_SLOTS
    if advanced is True and type(count) is int:
        return (*((AUTO,) if auto else ()), *range(1, min(count, MAX_SLOTS) + 1))
    return ()


def _real_folder(folder):
    """The resolved path of folder as str, None if it can't be told."""
    if not folder:
        return None
    try:
        return os.path.realpath(_text_path(folder))
    except (OSError, ValueError, TypeError):
        return None


def _gone(folder):
    """Whether folder is shown to be gone: looking at it finds nothing
    there (FileNotFoundError). One that can't be looked at (permissions,
    a path that can't be told, ...) is no proof of that."""
    try:
        os.lstat(_text_path(folder))
    except FileNotFoundError:
        return True
    except (OSError, ValueError, TypeError):
        return False
    return False


@dataclass(frozen=True, eq=False)
class _ValuesLock:
    """Value writes held back for the wheelbase of identity (generation:
    the one of the failed write) after a value write failed from
    os.write() on. baseline: (slot, advanced) read right after the
    failure; None if they couldn't be read or the write never returned:
    then only another identity is free of it."""
    identity: tuple
    generation: int
    baseline: object = None


def _content(obj, names):
    """What obj says in names, with the type of each, to tell it changed."""
    values = [getattr(obj, n) for n in names]
    return tuple((type(v), v) for v in values)


_EXPECTATION_FIELDS = ("folder", "generation", "identity", "switches", "slot",
                       "advanced", "count", "observed", "auto")
# The expectation is compared by identity (eq=False), the rest by value
_PERMIT_FIELDS = ("expectation", "op", "attrs", "target")


class TuningGuard:
    """The one authority over writes to the tuning folder: tells the
    generation of the wheelbase from what is there now, holds the slot or
    mode switch under way, knows the expectations and permits it gave and
    holds value writes back after one failed. One for the app, shared by
    every caller: an expectation, permit or switch counts with the guard
    that gave it only, never with another one, and a copy of one counts
    with none. The guard itself can't be copied: copy() and deepcopy()
    give it back, pickling fails.

    generation() reads the folder each time: it goes up whenever the
    resolved folder or its identity (tuning_identity()) differ from the
    last time asked, also gone and back; so it never compares two stored
    values only. A switch keeps it busy, also once confirmed, until
    release() reads a new state of the wheelbase: no permit is given
    meanwhile. switches counts the switches written: an action from
    before one never fits again, even if the slot is back as it was.

    observed counts the changes of state seen otherwise: another folder
    or identity, slot or tuning menu than the state last seen, or one
    that can't be read (any more), as observe() reads it when the app
    looks at the wheelbase and as expect_tuning() reads it. An action
    from before such a change never fits again either, also once the
    wheelbase is back as it was (REFUSED_GENERATION). The same state seen
    again changes nothing. It is kept apart from switches: it holds no
    switch, lets none go, lifts no value lock and tells no generation.
    Only what is seen counts: a state come and gone between two looks
    can't be told.

    Expectations and permits are held weakly (gone with the object), a
    permit with its content and whether it is used up: nothing gathers
    up. Value locks: one per identity whose value write failed, until
    lifted (see _values_lock()); like everything here they live in this
    process only, and nothing the guard reads is a confirmation by the
    wheelbase or its firmware."""

    def __init__(self):
        self._seen = object()           # (folder, identity) last seen
        self._generation = 0
        self._change = None             # SlotChange or ModeChange
        self.switches = 0
        self._expectations = weakref.WeakKeyDictionary()  # -> its content
        self._permits = weakref.WeakKeyDictionary()   # -> [content, used]
        self._locks = {}                # identity -> _ValuesLock
        self.observed = 0               # changes of state seen (observe())
        self._state_seen = None         # (folder, identity, slot, advanced)

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self

    def __reduce_ex__(self, protocol):
        raise TypeError("a TuningGuard can't be copied or pickled")

    def generation(self, folder):
        real = _real_folder(folder)
        key = (real, tuning_identity(real) if real else None)
        if key != self._seen:
            self._seen = key
            self._generation += 1
        return self._generation

    @property
    def busy(self):
        """A switch under way or not let go. Ordinary writes are blocked."""
        return self._change is not None

    @property
    def change(self):
        return self._change

    def release(self, change, folder=None, *, sample=None):
        """Let the switch held go once it has ended (also confirmed) and a
        new state of the wheelbase is read: None if let go, else why not;
        it stays held then. Read here, now: the folder of the switch (its
        identity and generation, the tuning interface), its slot and
        tuning menu (ready, a slot the menu has, Auto too). For the same identity
        the generation must be the one the switch started in (gone and
        back with the same identity proves nothing) and slot or menu must
        differ from those the switch started from: read unchanged they are
        no new state, also when the switch timed out or failed but may
        have happened all the same. Another identity in that folder counts
        as a wheelbase set up anew.

        folder: the tuning folder the app found now (find_device_path()),
        for a wheelbase plugged in again under another name. Looked at
        only if the folder of the switch is shown to be gone (not there;
        one that can't be looked at is no proof, REFUSED_FOLDER); then it
        must be the folder find_device_path() finds now, with another
        identity than the folder of the switch, the interface of 0.3.0, a
        slot and menu ready and one the menu offers (_replaced()). In
        hid-fanatecff 0.3.0 a new folder comes with a new driver copy of
        the settings (probe, hid-ftec.c); another identity is no proof
        that the wheelbase or its firmware started anew. The guard checks
        all of that itself; that folder is the one the app shows and acts
        on, and that nothing waits to be written meanwhile, is the app's
        part.

        Only the switch this guard holds, none of another guard and none
        let go before. Writes nothing, and nothing is resumed: every
        expectation and permit given before the switch stays useless (it
        counted switches), a value lock stays with the identity it was
        set for (a new identity has none). The app reads the wheelbase
        anew before (its new starting state) and asks for a new
        expectation after."""
        if (not isinstance(change, _Change) or change is not self._change
                or not isinstance(change.permit, TuningPermit)
                or change.permit.guard is not self):
            return REFUSED_CHANGE
        if not change.done:
            return REFUSED_BUSY
        old = change.permit.expectation
        if sample is not None:
            real, identity, slot, advanced = sample
            if real != old.folder and not _gone(old.folder):
                return REFUSED_FOLDER
            if slot not in observable_slots(advanced, old.count):
                return REFUSED_NOT_PERMITTED
            if identity == old.identity and (slot, advanced) == (old.slot, old.advanced):
                return REFUSED_UNCHANGED
        reason = self._new_state(old, folder)
        if reason is None and sample is not None and sample_tuning(folder) != sample:
            reason = REFUSED_GENERATION
        if reason is None:
            self._change = None
        return reason

    def _new_state(self, old, folder=None):
        """None if a new state of the wheelbase of old is read now, else
        why not (release())."""
        real = _real_folder(old.folder)
        generation = self.generation(real)
        identity = tuning_identity(real) if real else None
        if identity is None:
            return self._replaced(old, folder)
        same = identity == old.identity
        if same and generation != old.generation:
            return REFUSED_GENERATION
        if slot_interface(real) != INTERFACE_OK:
            return REFUSED_INTERFACE
        reason, slot, advanced = _read_state(real, old.count)
        if reason:
            return reason
        if tuning_identity(real) != identity:
            return REFUSED_IDENTITY
        if same and (slot, advanced) == (old.slot, old.advanced):
            return REFUSED_UNCHANGED
        return None

    def _replaced(self, old, folder):
        """None if the folder of old is shown to be gone and folder is the
        tuning folder find_device_path() finds now, set up anew: another
        identity in another place with another HID folder, the interface
        of 0.3.0, slot and menu ready and offered; else why not
        (release())."""
        if folder is None or not _gone(old.folder):
            return REFUSED_FOLDER
        real = _real_folder(folder)
        if real is None or real != _real_folder(find_device_path()):
            return REFUSED_FOLDER
        generation = self.generation(real)
        identity = tuning_identity(real)
        if identity is None:
            return REFUSED_FOLDER
        # Plugged in again, the driver makes both the tuning folder and its
        # HID folder anew, under new names: the same one moved is none.
        if (identity == old.identity or identity[0] == old.identity[0]
                or identity[3] is None or identity[3] == old.identity[3]):
            return REFUSED_IDENTITY
        if slot_interface(real) != INTERFACE_OK:
            return REFUSED_INTERFACE
        reason, _slot, _advanced = _read_state(real, old.count)
        if reason:
            return reason
        if (tuning_identity(real) != identity
                or self.generation(real) != generation
                or not _gone(old.folder)):
            return REFUSED_IDENTITY
        return None

    def observe(self, folder):
        """The state of the tuning folder folder (find_device_path(); None
        for none) read now, as the app sees it when it looks at the
        wheelbase: if it differs from the state seen last (another folder
        or identity, slot or tuning menu, or one not readable), observed
        goes up and every expectation and permit given before no longer
        fits. Reads only; writes, holds, lets go and lifts nothing.
        Returns observed."""
        real = _real_folder(folder)
        identity = tuning_identity(real) if real else None
        slot = advanced = None
        if identity is not None:
            _state, slot = read_slot_strict(os.path.join(real, "SLOT"),
                                            MAX_SLOTS)
            _state, advanced = read_mode_strict(
                os.path.join(real, "advanced_mode"))
        self._see((real, identity, slot, advanced))
        return self.observed

    def record_sample(self, folder, sample):
        """Record a checked sample, including a failed coherent observation."""
        self._see(sample or (_real_folder(folder), tuning_identity(folder), None, None))

    def _see(self, state):
        """state (folder, identity, slot, advanced; None where not known)
        seen now: observed goes up if it differs from the one seen last;
        the first one seen is no change."""
        if self._state_seen is not None and state != self._state_seen:
            self.observed += 1
            log.info("Another state of the wheelbase seen: what was acted on "
                     "before no longer fits (%d)", self.observed)
        self._state_seen = state

    def _hold(self, change):
        self._change = change
        self.switches += 1

    # Expectations and permits given by this guard
    def _register_expectation(self, expected):
        self._expectations[expected] = _content(expected, _EXPECTATION_FIELDS)

    def _gave_expectation(self, expected):
        """Whether this guard gave expected and it is unchanged."""
        try:
            content = self._expectations.get(expected)
        except TypeError:               # not one that can be held weakly
            return False
        return (content is not None
                and content == _content(expected, _EXPECTATION_FIELDS))

    def _register_permit(self, permit):
        self._permits[permit] = [_content(permit, _PERMIT_FIELDS), False]

    def _permit_state(self, permit):
        """None for a permit this guard gave, unused and unchanged;
        REFUSED_SPENT if used; else REFUSED_PERMIT (and one that was
        changed is used up)."""
        try:
            entry = self._permits.get(permit)
        except TypeError:
            return REFUSED_PERMIT
        if entry is None or permit.guard is not self:
            return REFUSED_PERMIT
        if entry[0] != _content(permit, _PERMIT_FIELDS):
            entry[1] = True
            return REFUSED_PERMIT
        return REFUSED_SPENT if entry[1] else None

    def _use(self, permit):
        self._permits[permit][1] = True

    # Holding value writes back after one failed (see the comment above)
    def _doubt(self, expected):
        """Right before a value write: held back until it went through."""
        lock = _ValuesLock(expected.identity, expected.generation)
        self._locks[expected.identity] = lock
        return lock

    def _settle(self, lock, failed, expected):
        """After the value write of lock: lifted if it went through, else
        bound to the slot and menu read now."""
        if self._locks.get(lock.identity) is not lock:
            return
        if not failed:
            del self._locks[lock.identity]
            return
        self._locks[lock.identity] = _ValuesLock(
            lock.identity, lock.generation, _baseline(expected))

    def values_locked(self, identity, slot, advanced):
        """Whether a failed value write holds value writes back for the
        wheelbase of identity on slot and advanced, to tell it: as
        _values_lock() would say, but looks only and lifts nothing."""
        lock = self._locks.get(identity)
        return lock is not None and (lock.baseline is None
                                     or (slot, advanced) == lock.baseline)

    def _values_lock(self, identity, slot, advanced):
        """REFUSED_LOCKED while a failed value write may linger in the
        driver's copy for the wheelbase of identity, else None. slot and
        advanced: read now. Lifted only when they differ from those read
        after the failure: in hid-fanatecff 0.3.0 only a report of the
        wheelbase changes them, and that report copies its settings over
        the driver's copy (ftecff_raw_event(), hid-ftecff.c; a new device
        starts with a new copy, another identity). That is the best sign
        there is, no proof: the driver doesn't synchronise the report with
        a value write, so one overlapping the failed write may leave its
        byte in place, and a report that changes values only isn't seen
        at all. Reading the value back, the same slot and menu, a new
        expectation or permit, or a new generation lift nothing. The lock
        lives in this process only: when Understeer ends it is gone, while
        the driver may still hold the failed value; starting the app again
        is no safe way out of it."""
        lock = self._locks.get(identity)
        if lock is None:
            return None
        if lock.baseline is not None and (slot, advanced) != lock.baseline:
            del self._locks[identity]
            return None
        return REFUSED_LOCKED


def _baseline(expected):
    """(slot, advanced) of the folder of expected read now, None if they
    can't be read or it isn't the folder expected."""
    folder = expected.folder
    if tuning_identity(folder) != expected.identity:
        return None
    state, slot = read_slot_strict(os.path.join(folder, "SLOT"), MAX_SLOTS)
    mode_state, advanced = read_mode_strict(
        os.path.join(folder, "advanced_mode"))
    if (state != SLOT_READY or mode_state != SLOT_READY
            or tuning_identity(folder) != expected.identity):
        return None
    return slot, advanced


@dataclass(frozen=True, eq=False)
class TuningExpectation:
    """The wheelbase a user's change is meant for, as read when the user
    made it (expect_tuning()): its folder (resolved), generation and
    identity, the switches written until then (TuningGuard.switches), the
    slot (0 Auto) and tuning menu (advanced) then, the slots of the
    Advanced menu (count), the changes of state seen until then
    (TuningGuard.observed) and whether the wheelbase's model may be
    switched to Auto in the Advanced menu (auto, advanced_auto_offered()).
    Counts only with the guard that gave it, as it was given; equal only to
    itself."""
    folder: str
    generation: int
    identity: tuple
    switches: int
    slot: int
    advanced: bool
    count: int
    observed: int = 0
    auto: bool = False


@dataclass(frozen=True, eq=False)
class TuningPermit:
    """One operation (OP_*) on exactly these attributes, for the wheelbase
    as expected; target: the slot (0 Auto) or tuning menu switched to,
    None for values. Made by check_tuning() only, which registers it with
    its guard; used once by write_tuning(). A copy, a permit made by hand
    or one changed afterwards writes nothing."""
    guard: TuningGuard
    expectation: TuningExpectation
    op: str
    attrs: frozenset
    target: object = None


@dataclass(frozen=True)
class TuningWriteResult:
    """What write_tuning() did, attribute by attribute, in order.

    written: the driver took the write; no confirmation by the wheelbase,
    a value read back proves nothing more. failed: (attribute, error),
    tried and failed; the driver may have acted all the same, nothing
    read back makes it written. refused: (attribute, reason), not tried,
    the permit didn't hold (any more). not_tried: not tried after a
    failure or refusal before them. attempted: the attributes whose
    write() was called (the written ones and a failure from write() on),
    not compared. Nothing is undone or tried again."""
    written: tuple = ()
    failed: tuple = ()
    refused: tuple = ()
    not_tried: tuple = ()
    attempted: tuple = field(default=(), compare=False)

    @property
    def complete(self):
        return not (self.failed or self.refused or self.not_tried)


def _read_state(folder, count):
    """(reason, slot, advanced) of the tuning folder now: reason None if
    its slot and tuning menu can be read and the slot is one the menu
    has (Auto too)."""
    state, slot = read_slot_strict(os.path.join(folder, "SLOT"), MAX_SLOTS)
    if state != SLOT_READY:
        return REFUSED_SLOT, None, None
    state, advanced = read_mode_strict(os.path.join(folder, "advanced_mode"))
    if state != SLOT_READY:
        return REFUSED_MODE, slot, None
    if slot not in observable_slots(advanced, count):
        return REFUSED_NOT_PERMITTED, slot, advanced
    return None, slot, advanced


def sample_tuning(folder, *, mode_optional=False):
    """Return a consistent (resolved folder, identity, slot, mode) sample.

    The driver exposes separate files. Repeated readings narrow the
    observation window, but cannot provide an atomic firmware snapshot.
    """
    real = _real_folder(folder)
    identity = tuning_identity(real)
    if identity is None:
        return None

    def read():
        slot_state, slot = read_slot_strict(os.path.join(real, "SLOT"), MAX_SLOTS)
        mode_path = os.path.join(real, "advanced_mode")
        mode_state, advanced = read_mode_strict(mode_path)
        if slot_state == SLOT_READY and (mode_state == SLOT_READY
                                         or mode_optional and _gone(mode_path)):
            return slot, advanced
        return None

    current = read()
    if current is None or read() != current or tuning_identity(folder) != identity:
        return None
    return real, identity, *current


def expect_tuning(guard, folder, count):
    """(TuningExpectation, None) for the wheelbase at folder as it is now,
    or (None, reason) if nothing may be written to it: a switch not
    settled, another interface, a slot or tuning menu that can't be read,
    a slot the menu doesn't have. Auto is a state like any other: it is
    switched from as any other, only its values are never written
    (REFUSED_AUTO_READ_ONLY, _verify()). To be called when the user acts (moves
    a slider, chooses a slot, opens a dialog), never right before the
    write: that would make a stale action fit what is there now. The
    state read is seen by the guard (TuningGuard.observe()): another one
    than seen last makes every expectation given before no longer fit;
    this one is bound to the changes seen until now."""
    if guard.busy:
        return None, REFUSED_BUSY
    real = _real_folder(folder)
    if real is None:
        return None, REFUSED_FOLDER
    generation = guard.generation(real)
    identity = tuning_identity(real)
    if identity is None:
        return None, REFUSED_FOLDER
    if slot_interface(real) != INTERFACE_OK:
        return None, REFUSED_INTERFACE
    reason, slot, advanced = _read_state(real, count)
    if reason:
        return None, reason
    guard._see((real, identity, slot, advanced))
    expected = TuningExpectation(real, generation, identity, guard.switches,
                                 slot, advanced, count, guard.observed,
                                 advanced_auto_offered(identity[3]))
    guard._register_expectation(expected)
    return expected, None


def _verify(guard, expected, op):
    """None if the wheelbase is still as expected, read now, and op may be
    written to it; else why not. Values not on Auto, in either menu
    (REFUSED_AUTO_READ_ONLY, after the reasons of what is read now: a
    wheelbase that is not on Auto any more says so), and not while a failed
    value write may linger in the driver (TuningGuard._values_lock(); it
    isn't asked on Auto, so a visit to Auto lifts nothing). Nor once the
    guard has seen another state since expected was given
    (TuningGuard.observed), also when it is back as it was now:
    REFUSED_GENERATION, after the reasons of what is read now."""
    if guard.busy or guard.switches != expected.switches:
        return REFUSED_BUSY
    if guard.generation(expected.folder) != expected.generation:
        return REFUSED_GENERATION
    if tuning_identity(expected.folder) != expected.identity:
        return REFUSED_IDENTITY
    if slot_interface(expected.folder) != INTERFACE_OK:
        return REFUSED_INTERFACE
    reason, slot, advanced = _read_state(expected.folder, expected.count)
    if reason == REFUSED_NOT_PERMITTED and advanced != expected.advanced:
        return REFUSED_MODE
    if reason:
        return reason
    if advanced != expected.advanced:
        return REFUSED_MODE
    if slot != expected.slot:
        return REFUSED_SLOT
    if guard.observed != expected.observed:
        return REFUSED_GENERATION       # another state seen in between
    if op == OP_VALUES:
        if slot == AUTO:
            return REFUSED_AUTO_READ_ONLY
        return guard._values_lock(expected.identity, slot, advanced)
    return None


def _target_ok(expected, op, target):
    """Whether target fits op for the wheelbase expected: none for
    values, a slot the menu offers to switch to (selectable_slots()) other
    than the one expected, the other menu."""
    if op == OP_VALUES:
        return target is None
    if op == OP_SLOT:
        return (type(target) is int and target != expected.slot
                and target in selectable_slots(expected.advanced,
                                               expected.count, expected.auto))
    if op == OP_MODE:
        return type(target) is bool and target != expected.advanced
    return False


def check_tuning(guard, expected, op, attrs, target=None):
    """(TuningPermit, None) for op on attrs of the wheelbase expected
    (expect_tuning()), or (None, reason). OP_VALUES: attrs among the
    settings, target None. OP_SLOT: attrs {"SLOT"}, target a slot the
    menu offers other than the expected one. OP_MODE: attrs
    {"advanced_mode"}, target the other menu (True Advanced). The
    wheelbase is read now and must be as expected. expected must be one
    guard gave, unchanged; the permit is registered with guard. Values
    not while a failed value write may linger (REFUSED_LOCKED); switching
    slot or menu stays allowed then."""
    if (not isinstance(guard, TuningGuard)
            or not isinstance(expected, TuningExpectation)
            or not guard._gave_expectation(expected)):
        return None, REFUSED_PERMIT
    allowed = _OP_ATTRS.get(op) if isinstance(op, str) else None
    if allowed is None:
        return None, REFUSED_OPERATION
    try:
        attrs = frozenset(attrs)
    except TypeError:
        return None, REFUSED_ATTRIBUTE
    if not attrs or not attrs <= allowed or attrs & _NEVER:
        return None, REFUSED_ATTRIBUTE
    if not _target_ok(expected, op, target):
        return None, REFUSED_VALUE
    reason = _verify(guard, expected, op)
    if reason:
        return None, reason
    permit = TuningPermit(guard, expected, op, attrs, target)
    guard._register_permit(permit)
    return permit, None


def revalidate(permit):
    """None if permit still holds now (read from the folder now), else
    why not: also one its guard didn't give, one changed or used up.
    Doesn't use it up."""
    if (not isinstance(permit, TuningPermit)
            or not isinstance(permit.guard, TuningGuard)
            or not isinstance(permit.expectation, TuningExpectation)):
        return REFUSED_PERMIT
    reason = permit.guard._permit_state(permit)
    if reason:
        return reason
    return _verify(permit.guard, permit.expectation, permit.op)


def _value_of(permit, name, value):
    """The text to write for value of name under permit, None if it isn't
    one: values whole numbers (no bool), the slot and menu only the
    permit's target; Auto only as "auto"."""
    if permit.op == OP_VALUES:
        return str(value) if type(value) is int else None
    if type(value) is not type(permit.target) or value != permit.target:
        return None
    if permit.op == OP_SLOT:
        return "auto" if value == 0 else str(value)
    return "1" if value else "0"


def _write_attr(permit, name, text):
    """Write text to the attribute name in the folder of permit, in one
    write(): (refused, error, attempted). refused: a reason, nothing was
    opened to write. error: None on success, else what failed. attempted:
    whether write() was called.

    The folder is opened without following a link and must be the one
    expected (st_dev, st_ino); the attribute is looked at (lstat) and
    opened relative to that descriptor, never made, truncated or
    followed, and the file opened must be the plain file looked at.
    Before a value write the guard holds value writes back
    (TuningGuard._doubt()) until it went through; a failure from write()
    on (also a short write or closing after it) keeps them held back.
    Every descriptor is closed. Between looking and writing the folder
    can still change: no atomicity is claimed."""
    expected = permit.expectation
    try:
        folder = os.open(expected.folder, _FOLDER_FLAGS)
    except (OSError, ValueError, TypeError):
        return REFUSED_FOLDER, None, False
    try:
        return _write_in(permit, folder, name, text.encode("ascii"))
    finally:
        try:
            os.close(folder)
        except OSError as e:
            log.debug("Closing the tuning folder failed: %s", e)


def _write_in(permit, folder, name, data):
    """_write_attr() within the descriptor folder."""
    expected, guard = permit.expectation, permit.guard
    try:
        st = os.fstat(folder)
    except OSError:
        return REFUSED_FOLDER, None, False
    if (not stat.S_ISDIR(st.st_mode)
            or (st.st_dev, st.st_ino) != tuple(expected.identity[1:3])):
        return REFUSED_IDENTITY, None, False
    try:
        looked = os.lstat(name, dir_fd=folder)
    except FileNotFoundError:
        return REFUSED_MISSING, None, False
    except (OSError, ValueError, TypeError):
        return REFUSED_NOT_PLAIN, None, False
    if not stat.S_ISREG(looked.st_mode):
        return REFUSED_NOT_PLAIN, None, False
    try:
        fd = os.open(name, _WRITE_FLAGS, dir_fd=folder)
    except OSError as e:
        return None, e.strerror or str(e), False
    except (ValueError, TypeError) as e:
        return None, str(e), False
    reason, error, attempted, lock = None, None, False, None
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            error = "not a plain file"
        elif (opened.st_dev, opened.st_ino) != (looked.st_dev, looked.st_ino):
            error = "not the file looked at"
        else:
            if permit.op == OP_VALUES:
                lock = guard._doubt(expected)
            attempted = True
            n = os.write(fd, data)
            if n != len(data):
                error = f"short write: {n} of {len(data)} bytes"
    except OSError as e:
        error = e.strerror or str(e)
    finally:
        try:
            os.close(fd)
        except OSError as e:
            error = error or f"closing failed: {e.strerror or e}"
    if lock is not None:
        guard._settle(lock, error is not None, expected)
    return reason, error, attempted


# Between two values written in one go. With every value hid-fanatecff (0.3.2)
# sends all it knows, and a report of the wheelbase replaces all of that: one
# still on its way undoes the values written meanwhile, and the next write
# sends the old ones. On a CSL DD, writing 16 values without a pause lost some
# of them each time, with 5 ms none in 6 tries.
WRITE_PAUSE_S = 0.02


def write_tuning(permit, values, answers=None):
    """Write values {attribute: value} under permit, in order, each once,
    and return the TuningWriteResult. Only the permit's attributes, all of
    them; values whole numbers, the slot and menu the permit's target. A
    permit is used once, and only one its guard gave, unchanged. Before
    each write the permit is checked again against the folder (as
    revalidate()) and the attribute must be the plain file looked at in
    the folder expected (_write_attr()): nothing is made. The first
    refusal or failure ends the batch; what was written stays written,
    nothing is tried again. A value write that failed from write() on
    holds value writes back (REFUSED_LOCKED). Waits WRITE_PAUSE_S between
    two values, about a third of a second for a whole preset. answers
    (answers.Answers) hears which of them the wheelbase took."""
    names = list(values) if isinstance(values, dict) else []

    def refuse(reason):
        return TuningWriteResult(refused=tuple((n, reason) for n in names)
                                 or ((None, reason),))
    if (not isinstance(permit, TuningPermit)
            or not isinstance(permit.guard, TuningGuard)
            or not isinstance(permit.expectation, TuningExpectation)
            or not isinstance(permit.op, str)
            or not isinstance(permit.attrs, frozenset)):
        return refuse(REFUSED_PERMIT)
    guard, expected = permit.guard, permit.expectation
    reason = guard._permit_state(permit)
    if reason:
        return refuse(reason)
    if (not names or set(names) != permit.attrs
            or not permit.attrs <= _OP_ATTRS.get(permit.op, frozenset())
            or permit.attrs & _NEVER):
        return refuse(REFUSED_ATTRIBUTE)
    texts = [_value_of(permit, n, values[n]) for n in names]
    if (None in texts
            or not _target_ok(expected, permit.op, permit.target)):
        return refuse(REFUSED_VALUE)
    guard._use(permit)
    written, attempted = [], []
    if answers is not None:
        answers.begin()
    for i, (name, text) in enumerate(zip(names, texts)):
        rest = tuple(names[i + 1:])
        if i:
            time.sleep(WRITE_PAUSE_S)       # then checked again as it is now
        reason = _verify(guard, expected, permit.op)
        error = None
        if reason is None and _is_center(os.path.join(expected.folder, name)):
            reason = REFUSED_NOT_PLAIN
        if reason is None:
            if answers is not None:
                answers.look(expected.folder)
            reason, error, tried = _write_attr(permit, name, text)
            if tried:
                attempted.append(name)
        if reason:
            log.warning("Not written: %s=%s (%s)", name, text, reason)
            return TuningWriteResult(tuple(written), (), ((name, reason),),
                                     rest, tuple(attempted))
        if error:
            log.warning("Could not write %s=%s: %s", name, text, error)
            return TuningWriteResult(tuple(written), ((name, error),), (),
                                     rest, tuple(attempted))
        written.append(name)
        if answers is not None:
            answers.wrote(name)
    log.debug("Wrote %s", ", ".join(f"{n}={t}" for n, t in zip(names, texts)))
    return TuningWriteResult(tuple(written), attempted=tuple(attempted))


# Switching slot or tuning menu: one write, then only reading back
CHANGE_WAITING = "waiting"            # written, not read back yet
# read back as asked: the driver's copy, no confirmation by the wheelbase
# or its firmware
CHANGE_CONFIRMED = "confirmed"
CHANGE_TIMED_OUT = "timed out"        # not read back in time
CHANGE_ELSEWHERE = "changed elsewhere"  # another slot or menu read back
CHANGE_ABORTED = "aborted"            # gone, replaced, unreadable, invalid
CHANGE_NOT_WRITTEN = "not written"    # refused or failed


class _Change:
    """One switch: write_tuning() once, then poll() only reads. Every end,
    CHANGE_CONFIRMED too, leaves the guard busy until TuningGuard.release()
    finds a new state of the wheelbase (the app reads it anew before); a
    switch refused or failing before write() was called leaves it as it
    was. A report read back after the end changes nothing: no write
    follows, nothing is set back, nothing let go."""
    OP = None
    SECONDS = None

    def __init__(self, permit, clock=time.monotonic):
        self.permit, self._clock = permit, clock
        self.state = CHANGE_NOT_WRITTEN
        self.result = None
        self._deadline = None

    @classmethod
    def start(cls, permit, clock=time.monotonic):
        """Write the switch of permit (its op must be cls.OP) once."""
        change = cls(permit, clock)
        if not isinstance(permit, TuningPermit) or permit.op != cls.OP:
            change.result = TuningWriteResult(refused=((cls.OP, REFUSED_PERMIT),))
            return change
        name = next(iter(_OP_ATTRS[cls.OP]))
        change.result = write_tuning(permit, {name: permit.target})
        if change.result.written:
            change.state = CHANGE_WAITING
            change._deadline = clock() + cls.SECONDS
            permit.guard._hold(change)
        elif change.result.failed and change.result.attempted:
            permit.guard._hold(change)      # may have switched all the same
        return change

    @property
    def done(self):
        return self.state != CHANGE_WAITING

    def poll(self):
        """Read back (nothing else) and return the state. Never lets the
        guard go, also when confirmed: TuningGuard.release() does."""
        if self.done:
            return self.state
        self.state = self._look()
        return self.state

    def _common(self):
        """(state or None, slot, advanced) read now."""
        expected = self.permit.expectation
        guard = self.permit.guard
        if guard.change is not self:
            return CHANGE_ABORTED, None, None     # the guard let it go
        if (guard.generation(expected.folder) != expected.generation
                or tuning_identity(expected.folder) != expected.identity
                or slot_interface(expected.folder) != INTERFACE_OK):
            return CHANGE_ABORTED, None, None
        state, slot = read_slot_strict(
            os.path.join(expected.folder, "SLOT"), MAX_SLOTS)
        mode_state, advanced = read_mode_strict(
            os.path.join(expected.folder, "advanced_mode"))
        if state != SLOT_READY or mode_state != SLOT_READY:
            return CHANGE_ABORTED, None, None
        if self._timed_out():
            return CHANGE_TIMED_OUT, None, None   # read back late: no use
        return None, slot, advanced

    def _timed_out(self):
        return self._clock() >= self._deadline


class SlotChange(_Change):
    """Switching the slot (permit of OP_SLOT): written as "auto" or the
    number, then read back for SLOT_CONFIRM_SECONDS at most."""
    OP = OP_SLOT
    SECONDS = SLOT_CONFIRM_SECONDS

    def _look(self):
        state, slot, advanced = self._common()
        if state:
            return state
        expected = self.permit.expectation
        if advanced != expected.advanced:
            return CHANGE_ELSEWHERE
        if slot == self.permit.target:
            return CHANGE_CONFIRMED
        if slot != expected.slot:
            return CHANGE_ELSEWHERE
        return CHANGE_WAITING


class ModeChange(_Change):
    """Switching Standard/Advanced (permit of OP_MODE): written once, then
    read back for MODE_CONFIRM_SECONDS at most; never asked again.

    A write to advanced_mode the driver took tells next to nothing:
    hid-fanatecff 0.3.0 (ftec_tuning_advanced_mode_store(),
    hid-ftecff-tuning.c) returns success whatever happens, for a number
    it can't parse, for the mode it knows already and when sending
    failed; and a number other than the mode it knows makes it ask the
    wheelbase to toggle, not to take a mode. Only the menu read back
    counts, and that is no proof by the wheelbase either.

    The slot switched meanwhile with the menu not (yet) switched is
    CHANGE_ELSEWHERE: a report of the wheelbase carries both, so another
    slot came from elsewhere. slot, slot_changed and slot_permitted: the
    slot read when the menu was read back switched, whether it differs
    from the slot the switch started from, and whether the new menu
    offers it (if not, release() refuses until one it offers is chosen
    on the wheelbase)."""
    OP = OP_MODE
    SECONDS = MODE_CONFIRM_SECONDS
    slot = None
    slot_changed = False
    slot_permitted = False

    def _look(self):
        state, slot, advanced = self._common()
        if state:
            return state
        expected = self.permit.expectation
        if advanced == self.permit.target:
            self.slot = slot
            self.slot_changed = slot != expected.slot
            self.slot_permitted = slot in observable_slots(
                advanced, expected.count)
            return CHANGE_CONFIRMED
        if slot != expected.slot:
            return CHANGE_ELSEWHERE
        return CHANGE_WAITING


# The app's own pause, nothing written: a CSL DD ignores a request to switch
# its menu for about two seconds after it switched (measured: 1.8 s
# ignored, 2.3 s taken), so the app keeps its switch unusable that long.
# A switch itself is written once by ModeChange, never asked again.
MODE_SETTLE_SECONDS = 2.5


class TuningMode:
    """Follows the Standard/Advanced mode of the tuning menu, reading
    only: it never writes, asks for nothing and tries nothing again.
    Switching the menu is ModeChange's (one write under a permit of the
    guard), switching the slot SlotChange's; poll() tells a mode read
    anew, wherever the switch came from. What advanced_mode shows is the
    driver's copy, no confirmation by the wheelbase.
    """
    CHANGED = "changed"     # another mode read than the one known

    def __init__(self):
        self.path = None        # the advanced_mode file, None if there is none
        self.identity = None    # the caller's observed tuning folder identity
        self.current = None     # valid mode in the latest observation
        self.advanced = None    # mode last read: True, False or None (unknown)

    def attach(self, path, identity=None, readable=True):
        """Read the mode of a newly bound context, with no inherited value."""
        if (path, identity) == (self.path, self.identity):
            return
        self.path, self.identity = path, identity
        self.current = self.advanced = None
        if path is not None and readable:
            state, mode = read_mode_strict(path)
            if state == SLOT_READY:
                self.current = self.advanced = mode

    def poll(self):
        """Read the mode again. Returns CHANGED if it differs from the
        mode known, else None. An invalid observation clears current but
        preserves the last valid mode for the next comparison."""
        if not self.path:
            return None
        state, mode = read_mode_strict(self.path)
        self.current = mode if state == SLOT_READY else None
        if self.current is None or self.current == self.advanced:
            return None
        known, self.advanced = self.advanced is not None, self.current
        return self.CHANGED if known else None


def _value_text(value):
    """What is written for value: a whole number, or "auto" for SLOT."""
    return "auto" if value == "auto" else str(int(value))


def write_values(writes):
    """Write {path: int or "auto"}, each path directly, in order, once.

    Returns the list of paths that could not be written, in order. A path
    without write access is one of them: nothing is written another way
    and no password is asked for (the udev rule of hid-fanatecff gives the
    "games" group access, see permission_hint()). CENTER (the center
    calibration) is never written: such a path is one of them without
    being opened. Nor is any path of a tuning folder (is_tuning_path():
    SLOT, advanced_mode, RESET, the settings, also through a link or as
    bytes) or one that can't be told: those are written under a permit
    only (write_tuning()). Meant for the files beside them: rumble.
    """
    failed, written, denied = [], [], []
    for path, value in writes.items():
        name = f"{os.path.basename(path)}={_value_text(value)}"
        if _is_center(path):
            log.warning("Refused to write %s: CENTER is never written, nor "
                        "a path that can't be told", path)
            failed.append(path)
            continue
        if is_tuning_path(path):
            log.warning("Refused to write %s: a tuning path is written "
                        "under a permit only, nor a path that can't be told",
                        path)
            failed.append(path)
            continue
        try:
            with open(path, "w") as f:
                f.write(_value_text(value))
            written.append(name)
        except PermissionError:
            denied.append(name)
            failed.append(path)
        except OSError as e:
            # The driver answers e.g. EINVAL for values it does not accept
            # and ENODEV once the wheelbase is gone.
            log.warning("Could not write %s to %s: %s", name, path,
                        e.strerror or e)
            failed.append(path)
    if written:
        log.debug("Wrote %s", ", ".join(written))
    if denied:
        log.warning("No write access, not written: %s", ", ".join(denied))
    return failed


def run_privileged(script):
    """Run script as root with one password prompt (pkexec, else sudo).
    Returns True on success. Only for join_group(), which the user starts:
    nothing on the wheelbase is ever written this way."""
    tool = "pkexec" if shutil.which("pkexec") else "sudo"
    try:
        subprocess.run([tool, "/bin/sh", "-c", script], check=True,
                       capture_output=True, text=True)
        return True
    except subprocess.CalledProcessError as e:
        # pkexec: 126 = password dialog cancelled, 127 = not authorised
        log.warning("%s failed (exit code %s) running: %s\n%s", tool,
                    e.returncode, script, (e.stderr or "").strip())
        return False
    except OSError as e:
        log.warning("Could not run %s: %s", tool, e)
        return False


def describe_access(device_path):
    """One line about who may write the tuning settings, for the log.

    Says through what the user may write, or why not: the udev rule of
    hid-fanatecff makes the settings writable for a group (usually
    "games"); writable for everyone, another rule does, e.g. some versions
    of the one older versions of Understeer installed (see
    old_udev_rule()).
    """
    path = os.path.join(device_path, "FF")
    try:
        st = os.stat(path)
        try:
            owner = pwd.getpwuid(st.st_uid).pw_name
        except KeyError:
            owner = str(st.st_uid)
        try:
            group = grp.getgrgid(st.st_gid).gr_name
        except KeyError:
            group = str(st.st_gid)
        mode = stat.filemode(st.st_mode)
    except OSError as e:
        return f"settings not readable: {e}"
    if st.st_mode & stat.S_IWOTH:
        how = "writable for everyone (udev rule)"
    elif st.st_mode & stat.S_IWGRP:
        # Only the group that matters; the user's other groups are private.
        member = st.st_gid in os.getgroups() or st.st_gid == os.getgid()
        how = f"user {'in' if member else 'not in'} group {group}"
    else:
        how = f"only {owner} may write"
    result = "writable" if os.access(path, os.W_OK) else "not writable"
    return f"settings {mode} {owner}:{group}, {how}: {result}"


def join_group():
    """Add the current user to the "games" group (GAMES_GROUP), with one
    password prompt; only when the user asks for it. The only privileged
    action Understeer has. Returns True on success."""
    user = pwd.getpwuid(os.getuid()).pw_name
    return run_privileged(
        f"usermod -aG {shlex.quote(GAMES_GROUP)} {shlex.quote(user)}")
