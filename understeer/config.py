"""Presets and app settings in ~/.config/Understeer, without depending on GTK.

Every *.json directly in CONFIG_DIR is a preset:
    {"name": "BeamNG Drift", "folder": "BeamNG", "values": {"FF": 55, ...}}
"folder" is optional: presets can be grouped in folders, one level deep.
The folder is only a field in the file, so games keep their presets by
file name and older versions just show all presets without folders.
"history", optional too, holds the values a preset had before others were
saved into it (_with_history()). In the file, it stays with the preset when
that is renamed, moved, deleted and restored, or exported with everything.
"""
from contextlib import contextmanager
from enum import Enum, auto
import errno
import hashlib
import json
import logging
import math
import os
import pathlib
import re
import secrets
import stat
import tempfile
import time
import typing

from .names import one_line

CONFIG_DIR  = pathlib.Path.home() / ".config" / "Understeer"
# Used by SimPower and by Understeer up to v1.0.4, when it still had that name
OLD_CONFIG_DIR = pathlib.Path.home() / ".config" / "SimPower"
# Kept in a subfolder: every *.json directly in CONFIG_DIR is a preset.
AXES_FILE   = CONFIG_DIR / "settings" / "axes.json"
SLOT_NAMES_FILE = CONFIG_DIR / "settings" / "slot_names.json"
SLOT_COUNTS_FILE = CONFIG_DIR / "settings" / "slot_counts.json"  # older versions only
APP_SETTINGS_FILE = CONFIG_DIR / "settings" / "app.json"
GAMES_FILE = CONFIG_DIR / "settings" / "games.json"
# Downloaded game covers can be fetched again, so they go to the cache.
COVER_DIR = (pathlib.Path(os.environ.get("XDG_CACHE_HOME") or
                          pathlib.Path.home() / ".cache") / "Understeer" / "covers")
# Pictures the user picked for a game can't be fetched again: config, not cache.
CUSTOM_COVER_DIR = CONFIG_DIR / "covers"

log = logging.getLogger("understeer.config")


def write_file(path, data):
    """Write UTF-8 text or bytes and publish the complete file in one step."""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _replace_file(path) as out:
        out.write(data.encode("utf-8") if isinstance(data, str) else data)


def sync_folder(path):
    """Make the entries of the folder path durable: what was made, renamed
    or removed in it before. Raises OSError."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def load_json(path, default=None):
    """What the JSON file at path holds (read as UTF-8, as written), or
    default if it is missing or damaged."""
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):       # also JSONDecodeError, UnicodeDecodeError
        return default


# -- settings files: app.json, games.json, axes.json, slot_names.json ----------
# Each is read and written whole. A file that is there but can't be used
# (can't be read, no regular file, not UTF-8, damaged, empty, nested too
# deeply, or holding no object, for games.json no list) is never written:
# what it holds may still be wanted, e.g. once it is repaired. Reading it
# gives what a missing file gives. Within that, a file is read as leniently
# as ever (NaN, keys twice, values of the wrong kind are left to the reader
# of each setting). Not atomic: between the check and the write another
# program can still change the file (no compare-and-swap).
MAX_SETTINGS_DEPTH = 64     # lists and objects in each other in a settings file

MISSING = "missing"         # nothing is there, not even a broken symlink
OK = "ok"                   # read as it is
UNUSABLE = "unusable"       # there, but can't be used: never written over
_LOADED = (MISSING, OK, UNUSABLE)


class SettingsFileError(OSError):
    """A settings file that has to be written for a change can't be: it is
    there but can't be used, or writing it failed. Nothing was changed by
    the step that raised it."""


def _settings_read(path, kind=dict):
    """(state, data, why) of the settings file at path: (OK, its data of
    kind (dict or list), None), (MISSING, None, None) or (UNUSABLE, None,
    why, for the log). Read without blocking (_read_regular()); lists and
    objects nested deeper than MAX_SETTINGS_DEPTH are refused before
    json.loads() reads them, the same on every Python. Writes nothing."""
    path = pathlib.Path(path)
    try:
        raw = _read_regular(path)[1]
    except FileNotFoundError:
        try:
            os.lstat(path)
        except FileNotFoundError:
            return MISSING, None, None
        except OSError as e:
            return UNUSABLE, None, f"can't be read: {e}"
        return UNUSABLE, None, "can't be read: it leads nowhere"   # e.g. a broken symlink
    except OSError as e:            # also not a regular file
        return UNUSABLE, None, f"can't be read: {e}"
    data, why = _settings_parse(raw, kind)
    if why is not None:
        return UNUSABLE, None, why
    return OK, data, None


def _settings_parse(raw, kind=dict):
    """(data, None): the data of kind (dict or list) the bytes of a
    settings file hold; (None, why) if they can't be used: not UTF-8,
    nested deeper than MAX_SETTINGS_DEPTH (refused before json.loads()
    reads them), damaged (e.g. empty), or not of kind. Read leniently,
    as ever (NaN, keys twice)."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        return None, f"can't be read: {e}"
    # Not in the try below: refused before json.loads() is given the text
    if _nested_deeper(text, MAX_SETTINGS_DEPTH):
        return None, "is nested too deeply"
    try:
        data = json.loads(text)
    except RecursionError:
        return None, "is nested too deeply"
    except ValueError as e:         # also JSONDecodeError, e.g. an empty file
        return None, f"is damaged: {e}"
    if not isinstance(data, kind):
        return None, "holds no list" if kind is list else "holds no object"
    return data, None


def parse_settings(raw, kind=dict, what="the settings file"):
    """The data of kind (dict or list) in the bytes raw of a settings file
    (e.g. one in an export), read as this computer's settings files are
    read (_settings_parse()). Raises ValueError, with what (e.g. the
    file's name) and why in its message."""
    data, why = _settings_parse(raw, kind)
    if why is not None:
        raise ValueError(f"{what} {why}")
    return data


def _read_json(path):
    """The dict in the settings file at path, or {} if it is missing or
    can't be used (_settings_read())."""
    state, data, _why = _settings_read(path, dict)
    return data if state == OK else {}


# -- refused writes: told once (set_refusal_listener()) --------------------------
_refusal_listener = None
_logged = {}                # (path, automatic) -> the last refusal logged
_told = {}                  # (path, automatic) -> the last refusal told to the listener


def set_refusal_listener(listener):
    """listener(path, automatic, why) is called once when a settings file
    isn't written: automatic, whether nobody asked for the write (e.g. a
    time noted by the app); why, in English, for the log. The same refusal
    again (same file, same reason, the file unchanged, the same kind of
    write) is told only once; one of an automatic write doesn't hide one
    of a write the user asked for. Called while the write is refused, so
    it must not raise, write settings or read them again for a retry.
    None: nobody is told (still logged)."""
    global _refusal_listener
    _refusal_listener = listener


def _file_seen(path):
    """What identifies the file at path now, for telling a refusal once:
    (device, inode, size, change time), or the kind of error."""
    try:
        st = os.lstat(path)
    except OSError as e:
        return ("error", e.errno)
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def _refused(path, why, automatic, error=None):
    """A settings file left unwritten: logged once and told once (each
    remembered on its own), the same refusal again neither. error: the
    OSError writing failed with, logged as before ("Could not save")."""
    path, automatic = pathlib.Path(path), bool(automatic)
    refusal = (why, _file_seen(path))
    if _logged.get((path, automatic)) != refusal:
        _logged[(path, automatic)] = refusal
        mark = " (automatic)" if automatic else ""
        if error is not None:
            log.warning("Could not save%s %s: %s", mark, path, error)
        else:
            log.warning("Not saved%s: %s %s", mark, path, why)
    if _refusal_listener is not None and _told.get((path, automatic)) != refusal:
        _told[(path, automatic)] = refusal
        try:
            _refusal_listener(path, automatic, why)
        except Exception:       # telling it can't change what was written
            log.exception("Telling that %s wasn't saved failed", path)


def _written(path):
    """path was written: a refusal of it later is new again."""
    path = pathlib.Path(path)
    for remembered in (_logged, _told):
        for automatic in (False, True):
            remembered.pop((path, automatic), None)


def _refusal(path, kind=dict, loaded=None):
    """Why writing the settings file at path (holding kind) is refused as
    it is now, before any data is looked at; None if it isn't. The rules
    of _write_settings() (which uses this): the file there can't be used;
    loaded UNUSABLE, whatever the file is now; loaded MISSING, but a file
    is there now. Writes nothing."""
    if loaded not in _LOADED and loaded is not None:
        raise TypeError(f"loaded: one of {_LOADED} or None, not {loaded!r}")
    state, _data, why = _settings_read(path, kind)
    if state == UNUSABLE:
        return f"{why}, so it was left as it is"
    if loaded == UNUSABLE:
        return "was read when it couldn't be used: read it again first"
    if loaded == MISSING and state != MISSING:
        return "is there now, but was missing when it was read: read it again first"
    return None


def _writable(path, kind=dict, loaded=None, automatic=False):
    """Whether the settings file at path would be written now, checked
    before a change that needs it (_refusal()); a refusal is logged and
    told as one of writing it (_refused()). Writes nothing and guarantees
    nothing: the write checks again, and can still fail or be refused
    (the file changed meanwhile, the disk full, data that can't be
    written as JSON)."""
    path = pathlib.Path(path)
    why = _refusal(path, kind, loaded)
    if why is not None:
        _refused(path, why, automatic)
    return why is None


def games_writable(loaded=None, automatic=False):
    """Whether save_games() with loaded would write games.json as it is
    now (_writable()): checked before a change of the games and what goes
    with it (the bin, pictures)."""
    return _writable(GAMES_FILE, list, loaded, automatic)


def axis_roles_writable(loaded=None):
    """Whether save_axis_roles() with loaded would write axes.json as it
    is now (_writable())."""
    return _writable(AXES_FILE, dict, loaded)


def settings_writable(automatic=False):
    """Whether set_setting() would write app.json as it is now
    (_writable()), e.g. before presets go to the bin with their folder."""
    return _writable(APP_SETTINGS_FILE, dict, None, automatic)


def slot_names_writable():
    """Whether save_slot_name() would write slot_names.json as it is now
    (_writable())."""
    return _writable(SLOT_NAMES_FILE, dict)


def _write_settings(path, data, kind=dict, sort_keys=False, loaded=None,
                    automatic=False):
    """Write data (of kind) as the settings file at path; None if it was
    written, else why not (logged and told once, see _refused()). Not
    written: if the file there can't be used; if loaded (the state the
    caller read the file in, see _settings_read()) is UNUSABLE, whatever
    the file is now, until the caller read it again; if loaded is MISSING
    but a file is there now; if data can't be written as JSON or would be
    nested deeper than MAX_SETTINGS_DEPTH; if writing fails. loaded None:
    the file is only checked as it is now. Nothing guards a usable file
    changed between the check and the write (no compare-and-swap)."""
    path = pathlib.Path(path)
    why = _refusal(path, kind, loaded)
    if why is None:
        text, why = _settings_text(data, sort_keys)
    error = None
    if why is None:
        try:
            write_file(path, text)
        except OSError as e:
            why, error = f"can't be written: {e}", e
    if why is not None:
        _refused(path, why, automatic, error)
        return why
    _written(path)
    return None


def _settings_text(data, sort_keys=False):
    """(text, None): data as a settings file holds it; (None, why) if it
    can't be written as JSON or would be nested deeper than
    MAX_SETTINGS_DEPTH."""
    try:
        text = json.dumps(data, indent=2, sort_keys=sort_keys)
    except RecursionError:
        return None, "can't be written: nested too deeply"
    except (ValueError, TypeError) as e:
        return None, f"can't be written: {e}"
    if _nested_deeper(text, MAX_SETTINGS_DEPTH):
        return None, "can't be written: nested too deeply"
    return text, None


# -- settings written as planned (an import) ------------------------------------
class SettingsPlan(typing.NamedTuple):
    """What plan_settings() checked to be written to a settings file."""
    path: pathlib.Path
    kind: type          # dict or list
    state: str          # MISSING or OK: as the file was read
    seen: tuple         # _file_seen() of the file then
    text: str           # what is to be written, checked


def _holds_no(kind):
    return "holds no list" if kind is list else "holds no object"


def plan_settings(path, new, merge, kind=dict, sort_keys=False):
    """Plan writing new (of kind, dict or list) into the settings file at
    path, for a change of several files that is checked before anything
    is written (an import): what merge(old, new) gives, old being what
    the file holds now, None if it is missing. Checked: new is of kind
    and could be written as a settings file (_settings_text()); the file
    can be used or is missing (_settings_read(): one that can't be used is
    never taken as missing) and stayed the same file (_file_seen()) while
    it was read; what merge() gives is of kind and could be written.
    Returns a SettingsPlan, else raises SettingsFileError. Writes nothing
    and tells nobody (no refusal listener: the caller tells)."""
    if kind not in (dict, list):
        raise TypeError(f"kind: dict or list, not {kind!r}")
    path = pathlib.Path(path)
    name = path.name
    if not isinstance(new, kind):
        raise SettingsFileError(f"{name} to import {_holds_no(kind)}")
    _text, why = _settings_text(new, sort_keys)
    if why is not None:
        raise SettingsFileError(f"{name} to import {why}")
    seen = _file_seen(path)
    state, old, why = _settings_read(path, kind)
    if state == UNUSABLE:
        raise SettingsFileError(f"{name} {why}, so it was left as it is")
    if _file_seen(path) != seen:
        raise SettingsFileError(
            f"{name} changed while it was read, so it was left as it is")
    merged = merge(old, new)
    if not isinstance(merged, kind):
        raise SettingsFileError(f"{name} {_holds_no(kind)} once merged")
    text, why = _settings_text(merged, sort_keys)
    if why is not None:
        raise SettingsFileError(f"{name} {why}")
    return SettingsPlan(path, kind, state, seen, text)


def check_planned(plan):
    """Raise SettingsFileError if plan (plan_settings()) can't be written
    as the file is now: it isn't the file that was read (_file_seen()),
    or writing it is refused with the state it was read in (_refusal(),
    which reads it again: its identity is checked after that too). Writes
    nothing and tells nobody. Guarantees nothing about later: no
    compare-and-swap, the file can still change before it is written."""
    if not isinstance(plan, SettingsPlan):
        raise TypeError(f"plan: a SettingsPlan, not {plan!r}")
    name = plan.path.name
    changed = f"{name} changed since it was checked, so it was left as it is"
    if _file_seen(plan.path) != plan.seen:
        raise SettingsFileError(changed)
    why = _refusal(plan.path, plan.kind, plan.state)
    if why is not None:
        raise SettingsFileError(f"{name} {why}")
    if _file_seen(plan.path) != plan.seen:
        raise SettingsFileError(changed)


def write_planned(plan, target, folder=None):
    """Write plan (plan_settings()) once check_planned() let it, through
    write_import_file() to target (import_target() of plan.path; folder:
    as there), and note it as written (_written()), also if it was
    replaced but what followed failed. Raises SettingsFileError if
    refused, WriteRefused if not written (nothing was changed either
    way), WriteUnfinished if written but not made durable. Tells nobody:
    the caller does. Not a transaction: the file can change between the
    check and the write."""
    if not isinstance(target, ImportTarget) or target.path != pathlib.Path(plan.path):
        raise TypeError(f"no ImportTarget of {plan.path}: {target!r}")
    check_planned(plan)
    try:
        write_import_file(target, plan.text, folder)
    except WriteUnfinished:
        _written(plan.path)
        raise
    _written(plan.path)


# -- the import's own way of writing (backup.import_()) -------------------------
# Only below CONFIG_DIR, each folder opened from it without following a
# symlink (CONFIG_DIR itself none either; the folders above it are not
# checked). A file is written to a temporary file of its own in the same
# folder (O_EXCL: never one there already, so another *.part file is
# neither opened nor changed nor deleted), made durable (fsync), then
# put in place of the target, which must still be as it was checked:
# missing or the same regular file, never a symlink or another kind of
# file. Not a transaction and not safe from a race: a file changed right
# between the last check and the replace isn't noticed, a change that
# keeps all of the identity neither.
IMPORT_TEMP_TRIES = 100     # names tried for a temporary file of its own
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_TEMP_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


class WriteRefused(OSError):
    """Nothing was changed: the target (and its folder) is as it was; a
    temporary file of its own is removed (or, if that fails, logged)."""


class WriteUnfinished(OSError):
    """The target was changed (replaced or the folder made), but what had
    to follow failed (e.g. making it durable): it may hold the new data."""


class ImportTarget(typing.NamedTuple):
    """A file the import writes, as import_target() found it: path, the
    identity of its folder ((device, inode); None if the folder is
    missing) and of the file (_target_identity(); None if missing), and
    the permission bits it has (None if missing)."""
    path: pathlib.Path
    folder: typing.Any
    seen: typing.Any
    mode: typing.Any


class FolderTarget(typing.NamedTuple):
    """A folder the import may make: path, the identity of the folder it
    is in (None if that is missing) and of itself (None if missing)."""
    path: pathlib.Path
    parent: typing.Any
    seen: typing.Any


def _dir_identity(st):
    return (st.st_dev, st.st_ino)


def _target_identity(st):
    """What identifies a regular file: (device, inode, size, change and
    modification time)."""
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _import_parts(folder):
    """The names of folder below CONFIG_DIR (() for CONFIG_DIR itself).
    Raises OSError for a folder not in it."""
    root, folder = pathlib.Path(CONFIG_DIR), pathlib.Path(folder)
    if folder == root:
        return ()
    if root not in folder.parents:
        raise OSError(errno.EINVAL, "not in the Understeer folder", str(folder))
    parts = folder.relative_to(root).parts
    if any(part in (".", "..") for part in parts):
        raise OSError(errno.EINVAL, "not a plain folder name", str(folder))
    return parts


def _open_import_folder(folder):
    """A file descriptor of folder (CONFIG_DIR or below it), opened from
    CONFIG_DIR one name after another, none through a symlink (OSError,
    e.g. ELOOP or ENOTDIR); FileNotFoundError if one is missing."""
    parts = _import_parts(folder)
    fd = os.open(CONFIG_DIR, _DIR_FLAGS)
    try:
        for part in parts:
            inner = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = inner
    except BaseException:
        os.close(fd)
        raise
    return fd


def _regular_or_missing(fd, name, path):
    """os.stat() of name in the folder fd (not through a symlink); None
    if nothing is there. Raises OSError for anything but a regular file
    (a symlink, a folder, a FIFO, ...): such a target is never written."""
    try:
        st = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode):
        raise OSError(errno.ELOOP, "a symbolic link, not written through", str(path))
    if not stat.S_ISREG(st.st_mode):
        raise OSError(errno.EINVAL, "not a regular file", str(path))
    return st


def import_target(path):
    """The ImportTarget of the file at path (below CONFIG_DIR) as it is
    now, for write_import_file(). Its folder or the file may be missing.
    Raises OSError if it can't be written so: a symlink (also on the way
    from CONFIG_DIR) or no regular file, a folder that can't be opened,
    or a path not below CONFIG_DIR. Changes nothing."""
    path = pathlib.Path(path)
    try:
        fd = _open_import_folder(path.parent)
    except FileNotFoundError:
        return ImportTarget(path, None, None, None)
    try:
        folder = _dir_identity(os.fstat(fd))
        st = _regular_or_missing(fd, path.name, path)
    finally:
        os.close(fd)
    if st is None:
        return ImportTarget(path, folder, None, None)
    return ImportTarget(path, folder, _target_identity(st), stat.S_IMODE(st.st_mode))


def _open_parent(path):
    """A file descriptor of the folder path is in: for CONFIG_DIR the
    folder above it (opened as it is: those above aren't checked)."""
    path = pathlib.Path(path)
    if path == pathlib.Path(CONFIG_DIR):
        return os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    return _open_import_folder(path.parent)


def import_folder(path):
    """The FolderTarget of the folder at path (CONFIG_DIR or below it) as
    it is now, for make_import_folder(). Raises OSError as
    import_target() does, also for something there that is no folder."""
    path = pathlib.Path(path)
    _import_parts(path)
    try:
        fd = _open_parent(path)
    except FileNotFoundError:
        return FolderTarget(path, None, None)
    try:
        parent = _dir_identity(os.fstat(fd))
        try:
            st = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return FolderTarget(path, parent, None)
    finally:
        os.close(fd)
    if not stat.S_ISDIR(st.st_mode):
        raise OSError(errno.ENOTDIR, "not a folder (or a symbolic link)", str(path))
    return FolderTarget(path, parent, _dir_identity(st))


def make_import_folder(target, parent=None):
    """Make the folder of target (import_folder(), found missing) with
    0700, in the folder it was found in (or, if that was missing too, the
    one of identity parent, as make_import_folder() returned it). Returns
    its identity. Raises WriteRefused if nothing was made (the folder
    above changed, or the folder is there now), WriteUnfinished if it was
    made but making it durable or 0700 failed."""
    if not isinstance(target, FolderTarget):
        raise TypeError(f"no FolderTarget: {target!r}")
    if target.seen is not None:
        raise WriteRefused(errno.EEXIST, "is there already", str(target.path))
    expected = target.parent if target.parent is not None else parent
    if expected is None:
        raise WriteRefused(errno.ENOENT, "the folder it is in is missing", str(target.path))
    try:
        fd = _open_parent(target.path)
    except OSError as e:
        raise WriteRefused(e.errno, f"can't be made: {e}", str(target.path)) from e
    try:
        if _dir_identity(os.fstat(fd)) != expected:
            raise WriteRefused(errno.ESTALE, "the folder it is in changed",
                               str(target.path))
        try:
            os.mkdir(target.path.name, 0o700, dir_fd=fd)
        except OSError as e:
            raise WriteRefused(e.errno, f"can't be made: {e}", str(target.path)) from e
        try:
            made = os.open(target.path.name, _DIR_FLAGS, dir_fd=fd)
            try:
                os.fchmod(made, 0o700)      # whatever the umask took away
                identity = _dir_identity(os.fstat(made))
                os.fsync(made)
            finally:
                os.close(made)
            os.fsync(fd)
        except OSError as e:
            raise WriteUnfinished(e.errno, f"made, but then: {e}", str(target.path)) from e
    finally:
        os.close(fd)
    return identity


def _import_temp_name():
    return f".understeer-import-{secrets.token_hex(8)}.part"


def _own_temp(fd, path, *, prefix=None):
    """(name, file descriptor) of a new temporary file of our own (0600)
    in the folder fd: O_EXCL, so a name taken (by anything, also a
    symlink or FIFO) is never opened, only another one tried. The
    descriptor is kept open for as long as the file is used: it is what
    tells the file as ours (_is_own_temp())."""
    for _ in range(IMPORT_TEMP_TRIES):
        name = (_import_temp_name() if prefix is None
                else f"{prefix}{secrets.token_hex(8)}.part")
        if name == path.name:
            continue
        try:
            temp = os.open(name, _TEMP_FLAGS, 0o600, dir_fd=fd)
        except FileExistsError:
            continue
        return name, temp
    raise OSError(errno.EEXIST, "no free name for a temporary file", str(path.parent))


def _is_own_temp(fd, name, temp):
    """Whether name in the folder fd is (not through a symlink) the
    regular file of the file descriptor temp, which must still be open:
    while it is, its file isn't freed, so no other file can have its
    device and inode number (a number freed may be given again at once).
    Raises OSError (FileNotFoundError if nothing is there)."""
    own = os.fstat(temp)
    st = os.stat(name, dir_fd=fd, follow_symlinks=False)
    return stat.S_ISREG(st.st_mode) and (st.st_dev, st.st_ino) == (own.st_dev, own.st_ino)


def _remove_own(fd, name, temp):
    """Delete the temporary file name in the folder fd if it is still our
    own: the file of the file descriptor temp, still open
    (_is_own_temp()). Anything else there is left, also when that can't
    be told. Returns "removed" on a successful unlink, "left" if the
    entry is still observed as our file after a failed unlink, or
    "unknown" if it could have been moved or replaced. Never raises an
    OSError. A change between the check and unlink can go unnoticed."""
    try:
        if not _is_own_temp(fd, name, temp):
            log.warning("Not deleted (not the file made here): %s", name)
            return "unknown"
        os.unlink(name, dir_fd=fd)
    except FileNotFoundError:
        return "unknown"
    except OSError as e:
        log.warning("Could not delete %s: %s", name, e)
        try:
            if _is_own_temp(fd, name, temp):
                return "left"
        except OSError:
            pass
        return "unknown"
    return "removed"


def _close_after_error(fd, what, *, published=None):
    """Close the file descriptor fd while an error is on its way: an
    error closing it is logged, not raised, so it doesn't hide that one
    (and closing isn't tried again). If published is given, report the
    close failure explicitly as occurring after publication."""
    try:
        os.close(fd)
    except OSError as e:
        if published is None:
            log.warning("Could not close %s: %s", what, e)
        else:
            log.warning("Published %s, then could not close %s: %s", published, what, e)


@contextmanager
def _replace_file(path):
    """Yield a binary stream and replace path once the finished file is synced.

    Bind the directory without requiring read access or rejecting directory
    symlinks. Close the stream before replacing, while retaining the fd that
    identifies the file. The directory entry is not synced. Identity checks
    can miss changes between the last check and replace or unlink.
    """
    if not path.name:
        raise ValueError(f"{path} has no file name")
    folder = os.open(path.parent, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    published = None
    try:
        directory = _dir_identity(os.fstat(folder))
        name, temp = _own_temp(folder, path, prefix=".understeer-write-")
        try:
            out = os.fdopen(temp, "wb", closefd=False)
            try:
                yield out
                out.flush()
                os.fsync(temp)
            except BaseException:
                try:
                    out.close()
                except OSError as e:
                    log.warning("Could not close the stream for %s: %s", path, e)
                raise
            out.close()
            if _dir_identity(os.stat(path.parent)) != directory:
                raise OSError(errno.ESTALE, "its folder changed", str(path))
            if not _is_own_temp(folder, name, temp):
                raise OSError(errno.ESTALE, "its temporary file was replaced", str(path))
            os.replace(name, path.name, src_dir_fd=folder, dst_dir_fd=folder)
            published = path
        except BaseException as e:
            # Only the name relative to the original directory is considered.
            remainder = _remove_own(folder, name, temp)
            if remainder == "left":
                try:
                    if _dir_identity(os.stat(path.parent)) == directory:
                        e.part_left = path.parent / name
                    else:
                        remainder = "unknown"
                except OSError:
                    remainder = "unknown"
            if remainder == "unknown":
                e.part_unsure = True
            raise
        finally:
            _close_after_error(temp, name, published=published)
    finally:
        _close_after_error(folder, path.parent, published=published)


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def write_import_file(target, data, folder=None):
    """Write data (bytes or text) to the file of target (import_target()),
    for an import: only if its folder and the file are still as target
    found them (folder: the identity make_import_folder() returned, for a
    folder that was missing), checked again right before the replace.
    Written whole to a temporary file of its own, with the permission
    bits the file had (no setuid, setgid or sticky bit) or 0600 for a new
    one, fsync()ed, put in place, then the folder fsync()ed.

    Raises WriteRefused if the file wasn't changed, WriteUnfinished if it
    was replaced but what followed (closing the temporary file or the
    folder, making it durable) failed (both OSError); an error closing
    a file once another error is on its way is logged, not raised.
    Nothing is undone; no other file is opened, changed or deleted."""
    if not isinstance(target, ImportTarget):
        raise TypeError(f"no ImportTarget: {target!r}")
    path = target.path
    if isinstance(data, str):
        data = data.encode("utf-8")
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError(f"neither bytes nor text: {type(data).__name__}")
    expected = target.folder if target.folder is not None else folder
    if expected is None:
        raise WriteRefused(errno.ENOENT, "its folder is missing", str(path))
    try:
        fd = _open_import_folder(path.parent)
    except OSError as e:
        raise WriteRefused(e.errno, f"not written: {e}", str(path)) from e
    try:
        try:
            if _dir_identity(os.fstat(fd)) != expected:
                raise OSError(errno.ESTALE, "its folder changed since it was checked")
            st = _regular_or_missing(fd, path.name, path)
            if (None if st is None else _target_identity(st)) != target.seen:
                raise OSError(errno.ESTALE, "changed since it was checked")
            name, temp = _own_temp(fd, path)
        except OSError as e:
            raise WriteRefused(e.errno, f"not written: {e}", str(path)) from e
        # temp stays open until the file is put in place or deleted
        try:
            try:
                _write_all(temp, data)
                os.fchmod(temp, 0o600 if target.mode is None
                          else target.mode & 0o777)
                os.fsync(temp)
                # Once more right before the replace, and that the
                # temporary file is still our own
                st = _regular_or_missing(fd, path.name, path)
                if (None if st is None else _target_identity(st)) != target.seen:
                    raise OSError(errno.ESTALE, "changed since it was checked")
                if not _is_own_temp(fd, name, temp):
                    raise OSError(errno.ESTALE, "its temporary file was replaced")
                os.replace(name, path.name, src_dir_fd=fd, dst_dir_fd=fd)
            except OSError as e:
                _remove_own(fd, name, temp)
                raise WriteRefused(e.errno, f"not written: {e}", str(path)) from e
        except BaseException:
            _close_after_error(temp, name)
            raise
        try:
            os.close(temp)
            os.fsync(fd)
        except OSError as e:
            raise WriteUnfinished(e.errno, f"written, but then: {e}", str(path)) from e
    except BaseException:
        _close_after_error(fd, path.parent)
        raise
    try:
        os.close(fd)
    except OSError as e:
        raise WriteUnfinished(e.errno, f"written, but then: {e}", str(path)) from e


def read_import_target(target, limit):
    """The bytes of the file of target (import_target(), there), read
    through its folder without following a symlink and without blocking,
    at most limit bytes: one more raises OSError (EFBIG), as does a file
    or folder no longer as target found them, also once read. Changes
    nothing."""
    if not isinstance(target, ImportTarget) or target.seen is None:
        raise TypeError(f"no ImportTarget of a file there: {target!r}")
    path = target.path
    fd = _open_import_folder(path.parent)
    try:
        if _dir_identity(os.fstat(fd)) != target.folder:
            raise OSError(errno.ESTALE, "its folder changed since it was checked", str(path))
        f = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                    dir_fd=fd)
    finally:
        os.close(fd)
    try:
        st = os.fstat(f)
        if not stat.S_ISREG(st.st_mode) or _target_identity(st) != target.seen:
            raise OSError(errno.ESTALE, "changed since it was checked", str(path))
        chunks, size = [], 0
        while True:
            chunk = os.read(f, min(1 << 16, limit + 1 - size))
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                raise OSError(errno.EFBIG, "too large to make a safety copy of", str(path))
            chunks.append(chunk)
        if _target_identity(os.fstat(f)) != target.seen:
            raise OSError(errno.ESTALE, "changed while it was read", str(path))
        return b"".join(chunks)
    finally:
        os.close(f)


def migrate_config():
    """Take over presets and settings from the old SimPower folder once."""
    if OLD_CONFIG_DIR.is_dir() and not CONFIG_DIR.exists():
        try:
            OLD_CONFIG_DIR.rename(CONFIG_DIR)
        except OSError:
            pass


# In axes.json: {axis key: role it had before it was hidden}, so showing it
# again brings the role back. Not an axis key (those hold a colon); older
# versions skip it, as they only read text values.
BEFORE_HIDDEN_KEY = "before_hidden"


def read_axis_roles():
    """(roles, before_hidden, loaded) from one reading of axes.json:
    {axis key: role} as the user assigned them, {axis key: role} of the
    hidden axes that had a role before, and the state the file was read
    in (MISSING, OK or UNUSABLE), to give save_axis_roles() with them."""
    state, data, _why = _settings_read(AXES_FILE, dict)
    data = data if state == OK else {}
    roles = {k: v for k, v in data.items() if isinstance(v, str)}
    before = data.get(BEFORE_HIDDEN_KEY)
    if not isinstance(before, dict):
        before = {}
    before = {k: v for k, v in before.items()
              if isinstance(k, str) and isinstance(v, str) and v}
    return roles, before, state


def load_axis_roles():
    """{axis key: role} as the user assigned them."""
    return read_axis_roles()[0]


def load_roles_before_hidden():
    """{axis key: role} of the hidden axes that had a role before."""
    return read_axis_roles()[1]


def save_axis_roles(roles, before_hidden=None, loaded=None):
    """Store the roles; whether they were written. loaded: the state
    read_axis_roles() gave with the roles changed here, so roles of a file
    that couldn't be used (or was missing, but is there now) don't replace
    it (_write_settings()); None: only the file as it is now is checked."""
    data = dict(roles)
    if before_hidden:
        data[BEFORE_HIDDEN_KEY] = dict(before_hidden)
    return _write_settings(AXES_FILE, data, loaded=loaded) is None


def load_slot_names(model):
    """{slot number: name} the user gave the slots of this wheelbase model."""
    names = _read_json(SLOT_NAMES_FILE).get(model)
    if not isinstance(names, dict):
        return {}
    return {int(k): v.strip() for k, v in names.items()
            if k.isdecimal() and isinstance(v, str) and v.strip()}


def save_slot_name(model, slot, name):
    """Remember a slot name for this model; an empty name removes it.
    Whether it was written: not if slot_names.json can't be used."""
    state, data, _why = _settings_read(SLOT_NAMES_FILE, dict)
    data = data if state == OK else {}
    names = data.get(model)
    names = names if isinstance(names, dict) else {}
    if name.strip():
        names[str(slot)] = name.strip()
    else:
        names.pop(str(slot), None)
    if names:
        data[model] = names
    else:
        data.pop(model, None)
    return _write_settings(SLOT_NAMES_FILE, data, sort_keys=True,
                           loaded=state) is None


def get_setting(key, default=None):
    """App setting such as "language" or "layout" from settings/app.json."""
    value = _read_json(APP_SETTINGS_FILE).get(key)
    return default if value is None else value


def get_text(key):
    """An app setting that is text, such as "theme"; None if it is unset
    or something else, e.g. in a file changed by hand."""
    value = get_setting(key)
    return value if isinstance(value, str) else None


def set_setting(key, value, automatic=False):
    """Store an app setting; None removes it. Whether it was written: not
    if app.json can't be used (then nothing in it changes), or if writing
    fails. automatic: nobody asked for it (e.g. a time noted by the app),
    for telling a refusal (set_refusal_listener())."""
    return _set_setting(key, value, automatic) is None


def _set_setting(key, value, automatic=False):
    """set_setting(); None if written, else why not."""
    state, data, _why = _settings_read(APP_SETTINGS_FILE, dict)
    data = data if state == OK else {}
    if value is None:
        data.pop(key, None)
    else:
        data[key] = value
    return _write_settings(APP_SETTINGS_FILE, data, sort_keys=True,
                           loaded=state, automatic=automatic)


def _file_name(name):
    """name if it is a plain file name, else None. Keeps a games.json from
    an import pointing outside the folders of presets and pictures."""
    if isinstance(name, str) and name not in ("", ".", "..") and \
            "/" not in name and "\0" not in name:
        return name
    return None


def load_games():
    """Games with their preset, e.g.
    [{"game": "steam:284160", "name": "BeamNG.drive",
      "preset": "BeamNG Drift.json", "auto": true}]
    "preset" is the file name of a preset in CONFIG_DIR, or None.
    "cover" (optional) is the file name of a picture the user chose, in
    CUSTOM_COVER_DIR; "steamgriddb" (optional) the game's SteamGridDB id.
    [] if games.json is missing or can't be used.
    """
    return read_games()[0]


def read_games():
    """(games, loaded): the games as load_games() gives them and the state
    games.json was read in (MISSING, OK or UNUSABLE), to give save_games()
    with them."""
    state, data, _why = _settings_read(GAMES_FILE, list)
    if state != OK:
        return [], state
    games = []
    for g in data:
        if isinstance(g, dict) and isinstance(g.get("game"), str):
            games.append({"game": g["game"],
                          "name": str(g.get("name") or g["game"]),
                          "preset": _file_name(g.get("preset")),
                          "auto": bool(g.get("auto", True))})
            cover = _file_name(g.get("cover"))
            if cover:
                games[-1]["cover"] = cover
            sgdb = g.get("steamgriddb")
            if isinstance(sgdb, int) and not isinstance(sgdb, bool) and sgdb > 0:
                games[-1]["steamgriddb"] = sgdb
    return games, state


def save_games(games, loaded=None, automatic=False):
    """Store the list of games; whether it was written. loaded: the state
    read_games() gave with the games changed here, so games of a file that
    couldn't be used (or was missing, but is there now) don't replace it
    (_write_settings()); None: only the file as it is now is checked.
    automatic: nobody asked for it (e.g. a cover found by itself)."""
    return _write_settings(GAMES_FILE, games, kind=list, loaded=loaded,
                           automatic=automatic) is None


def prepare_games(games):
    """Serialize a games-list change before publishing any companion files."""
    text, why = _settings_text(games)
    if why is not None:
        raise SettingsFileError(why)
    return text.encode("utf-8")


def save_prepared_games(data, loaded):
    """Write the prepared bytes and sync the directory before allowing cleanup."""
    path = pathlib.Path(GAMES_FILE)
    why = _refusal(path, list, loaded)
    error = None
    if why is None:
        try:
            _import_parts(path.parent)
            _ensure_game_directory(path.parent)
            fd = _open_import_folder(path.parent)
            try:
                _named_directory(path.parent, fd)
                write_file(path, data)
                _named_directory(path.parent, fd)
                os.fsync(fd)
                _named_directory(path.parent, fd)
            finally:
                os.close(fd)
        except OSError as e:
            why, error = f"the write could not be confirmed: {e}", e
    if why is not None:
        _refused(path, why, False, error)
        return False
    _written(path)
    return True


def game_cover_path(game):
    """Picture the user chose for a game, or None."""
    name = game.get("cover")
    path = CUSTOM_COVER_DIR / name if name else None
    return path if path is not None and path.is_file() else None


def set_game_cover(game, source):
    """Copy the picture at source for game; returns its path. Raises OSError."""
    suffix = pathlib.Path(source).suffix.lower() or ".img"
    name = hashlib.sha1(game["game"].encode()).hexdigest()[:16] + suffix
    path = CUSTOM_COVER_DIR / name
    old = game_cover_path(game)
    # The old picture goes only once the new one is there
    write_file(path, pathlib.Path(source).read_bytes())
    game["cover"] = name
    if old is not None and old != path:
        try:
            old.unlink()
        except OSError:
            pass
    return path


def remove_game_cover(game):
    """Forget the picture the user chose for a game and delete its copy."""
    path = game_cover_path(game)
    game.pop("cover", None)
    if path is not None:
        try:
            path.unlink()
        except OSError:
            pass


def file_seen(path):
    """What identifies the file at path now (_file_seen()): (device,
    inode, size, modification time), or the kind of error, e.g. once it
    is gone. The same later: as far as can be told, the same file,
    unchanged (no guarantee against a change that keeps all four)."""
    return _file_seen(path)


def write_new_file(path, data):
    """Make the file path with data (bytes), never replacing anything:
    written whole to a temporary *.part file of its own in the same
    folder first, then linked to path, which fails if path is taken.
    Returns file_seen() of what was made, to tell it later from a file
    changed or put there by someone else. Raises OSError; the temporary
    file is removed (one that can't be is logged; backups and the bin
    leave *.part files out)."""
    path = pathlib.Path(path)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".understeer-new-",
                                suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            st = os.fstat(f.fileno())
        os.link(temp, path, follow_symlinks=False)
    finally:
        try:
            os.unlink(temp)
        except OSError as e:
            log.warning("Could not delete %s: %s", temp, e)
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


PRESET_TRASH_SUFFIX = ".preset-trash"


class PublicationState(Enum):
    UNPUBLISHED = auto()
    COLLISION = auto()
    CONFIRMED = auto()
    UNFINISHED = auto()
    UNKNOWN = auto()


class PresetPublication(typing.NamedTuple):
    path: pathlib.Path
    state: PublicationState
    target: typing.Optional[ImportTarget]
    error: typing.Optional[Exception]


def _verified_preset_link(path, fd, temp, data):
    expected = os.fstat(temp)
    target, copied = _read_bound_regular(path, fd)
    if target.seen != _target_identity(expected) or copied != data:
        raise OSError(errno.ESTALE, "the published file could not be verified", str(path))
    return target


def verify_preset_copy(target, data):
    """Check a published preset or envelope again before removing its other copy."""
    if (import_target(target.path) != target
            or read_import_target(target, len(data)) != data
            or import_target(target.path) != target):
        raise OSError(errno.ESTALE, "the published file changed", str(target.path))


def _named_directory(path, fd):
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or not os.path.samestat(st, os.fstat(fd)):
        raise OSError(errno.ESTALE, "the directory changed", str(path))
    return _dir_identity(st)


def _preset_destination(path, fd):
    _named_directory(path.parent, fd)
    try:
        return os.stat(path.name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def publish_preset_bytes(path, data):
    """Publish a preset or trash envelope without replacing anything.

    Keep the temporary inode open across the relative link and unlink.
    A swap of its source name can publish another inode. Verify the linked
    bytes and identity and never compensate by removing the destination.
    """
    path = pathlib.Path(path)
    root = pathlib.Path(CONFIG_DIR)
    if path.parent == root / "trash" and path.suffix == PRESET_TRASH_SUFFIX:
        folder = "trash"
    elif path.parent == root and path.suffix == ".json":
        folder = None
    else:
        folder = False
    return _publish_exclusive(path, data, folder)


def _game_publication_folder(path):
    root = pathlib.Path(CONFIG_DIR)
    name = path.name
    if _file_name(name) is None or any(ord(char) < 32 or ord(char) == 127 for char in name):
        return None
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return None
    if path.parent == root / "trash":
        if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*\.json", name):
            return "trash"
        if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*\.cover(?:\.[^.]+)?", name):
            if path.suffix not in (".json", PRESET_TRASH_SUFFIX):
                return "trash"
    if path.parent == pathlib.Path(CUSTOM_COVER_DIR) and path.parent.parent == root:
        if re.fullmatch(r"[0-9a-f]{16}-[0-9a-f]{8}\.[^.]+", name):
            return path.parent.name
    return None


def _ensure_game_directory(root):
    """Make missing config directories and sync each containing directory."""
    try:
        fd = os.open(root, _DIR_FLAGS)
    except FileNotFoundError:
        _ensure_game_directory(root.parent)
        parent = os.open(root.parent, _DIR_FLAGS)
        try:
            _named_directory(root.parent, parent)
            os.mkdir(root.name, 0o777, dir_fd=parent)
            fd = os.open(root.name, _DIR_FLAGS, dir_fd=parent)
            try:
                _named_directory(root, fd)
                os.fsync(parent)
            finally:
                os.close(fd)
        finally:
            os.close(parent)
    else:
        try:
            _named_directory(root, fd)
        finally:
            os.close(fd)


def publish_game_bytes(path, data):
    """Publish a new game envelope or cover without replacing a name."""
    path = pathlib.Path(path)
    folder = _game_publication_folder(path)
    if folder is None:
        return _publish_exclusive(path, data, False)
    try:
        _ensure_game_directory(pathlib.Path(CONFIG_DIR))
    except (OSError, MemoryError) as e:
        # A directory may have been created, but the file was not published.
        return PresetPublication(path, PublicationState.UNPUBLISHED, None, e)
    return _publish_exclusive(path, data, folder)


def game_cover_destination(game, suffix):
    """Choose one new cover name, without creating a directory or file."""
    stem = hashlib.sha1(game["game"].encode()).hexdigest()[:16]
    name = f"{stem}-{os.urandom(4).hex()}{suffix.lower() or '.img'}"
    return pathlib.Path(CUSTOM_COVER_DIR) / name


def publish_game_cover(game, suffix, data):
    return publish_game_bytes(game_cover_destination(game, suffix), data)


def read_bound_file(path):
    """(ImportTarget, bytes) of the regular file at path (below CONFIG_DIR),
    read through its folder without following a symlink and without
    blocking; OSError if it is no regular file (a symlink, a FIFO, ...) or
    changed while it was read, FileNotFoundError if it or its folder is
    missing. target.seen is what identifies exactly these bytes."""
    path = pathlib.Path(path)
    fd = _open_import_folder(path.parent)
    try:
        return _read_bound_regular(path, fd)
    finally:
        os.close(fd)


def _publish_exclusive(path, data, folder):
    """The common core. folder: the name of the folder below CONFIG_DIR
    that path goes in (made if it is missing), None for CONFIG_DIR itself,
    False for a path that must not be published."""
    state = PublicationState.UNPUBLISHED
    target = failure = fd = parent = temp = None
    path = pathlib.Path(path)
    try:
        root = pathlib.Path(CONFIG_DIR)
        if folder is False:
            raise OSError(errno.EINVAL, "invalid publication path", str(path))
        if folder is None:
            fd = _open_import_folder(root)
        else:
            try:
                fd = _open_import_folder(path.parent)
            except FileNotFoundError:
                parent = _open_import_folder(root)
                _named_directory(root, parent)
                os.mkdir(folder, 0o700, dir_fd=parent)
                fd = os.open(folder, _DIR_FLAGS, dir_fd=parent)
        if _preset_destination(path, fd) is not None:
            state = PublicationState.COLLISION
            raise FileExistsError(errno.EEXIST, "the name is taken", str(path))

        name, temp = _own_temp(fd, path, prefix=".understeer-trash-")
        try:
            os.fchmod(temp, 0o600)
            with os.fdopen(temp, "wb", closefd=False) as out:
                if out.write(data) != len(data):
                    raise OSError(errno.EIO, "short write", str(path))
                out.flush()
                os.fsync(temp)
            _named_directory(path.parent, fd)
            if not _is_own_temp(fd, name, temp):
                raise OSError(errno.ESTALE, "the temporary file was replaced", str(path))
            state = PublicationState.UNKNOWN
            try:
                os.link(name, path.name, src_dir_fd=fd, dst_dir_fd=fd,
                        follow_symlinks=False)
            except OSError as e:
                destination = _preset_destination(path, fd)
                own = os.fstat(temp)
                if destination is None and not isinstance(e, FileExistsError) and own.st_nlink == 1:
                    state = PublicationState.UNPUBLISHED
                elif destination is not None and os.path.samestat(destination, own):
                    target = _verified_preset_link(path, fd, temp, data)
                    state = PublicationState.UNFINISHED
                elif destination is not None and isinstance(e, FileExistsError):
                    state = PublicationState.COLLISION
                raise
            target = _verified_preset_link(path, fd, temp, data)
            state = PublicationState.UNFINISHED
        except (OSError, MemoryError) as e:
            failure = e
        finally:
            cleaned = _remove_own(fd, name, temp) == "removed"
            if not cleaned:
                if state is PublicationState.COLLISION:
                    state = PublicationState.UNPUBLISHED
                failure = OSError(errno.EIO, "the temporary name could not be removed", name)

        if state is PublicationState.UNFINISHED:
            state = PublicationState.UNKNOWN
            target = _verified_preset_link(path, fd, temp, data)
            state = PublicationState.UNFINISHED
        if cleaned:
            os.fsync(fd)
            if parent is not None:
                _named_directory(root, parent)
                os.fsync(parent)
        if state is PublicationState.UNFINISHED and failure is None:
            state = PublicationState.UNKNOWN
            if import_target(path) != target:
                raise OSError(errno.ESTALE, "the published file changed", str(path))
            state = PublicationState.CONFIRMED
        elif state is PublicationState.COLLISION:
            _named_directory(path.parent, fd)
    except (OSError, MemoryError) as e:
        failure = e
        if state is PublicationState.COLLISION and temp is not None:
            state = PublicationState.UNKNOWN
    finally:
        for descriptor in (temp, fd, parent):
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError as e:
                    failure = failure or e
                    if state is PublicationState.CONFIRMED:
                        state = PublicationState.UNFINISHED
                    elif state is PublicationState.COLLISION:
                        state = PublicationState.UNKNOWN
    if state not in (PublicationState.CONFIRMED, PublicationState.UNFINISHED):
        target = None
    return PresetPublication(path, state, target, failure)


def copy_game_cover(game, source):
    """Copy the picture at source for game under a new name of its own
    in CUSTOM_COVER_DIR (write_new_file(): nothing there is replaced);
    returns (its path, file_seen() of it as made). Nothing else changes:
    the game keeps the picture it has until the new name is saved as its
    "cover" (then delete_game_cover() the old one). Raises OSError."""
    source = pathlib.Path(source)
    data = source.read_bytes()
    suffix = source.suffix.lower() or ".img"
    stem = hashlib.sha1(game["game"].encode()).hexdigest()[:16]
    CUSTOM_COVER_DIR.mkdir(parents=True, exist_ok=True)
    path = CUSTOM_COVER_DIR / f"{stem}-{os.urandom(4).hex()}{suffix}"
    return path, write_new_file(path, data)


def delete_game_cover(path, games=(), seen=None):
    """Delete a picture chosen for a game that is wanted no more, e.g. the
    old one once a new one is saved: only a file right in
    CUSTOM_COVER_DIR, and not while one of games (dicts as load_games()
    gives them) still has it as its "cover"; with seen (file_seen() of it
    when it was known), not if it is another file or changed since.
    Whether it is gone; if not, it stays and why is logged."""
    path = pathlib.Path(path)
    if path.parent != CUSTOM_COVER_DIR or _file_name(path.name) is None:
        log.warning("Picture %s not deleted: not one chosen for a game", path)
        return False
    if any(isinstance(g, dict) and g.get("cover") == path.name for g in games):
        log.info("Picture %s kept: a game still has it", path.name)
        return False
    if not os.path.lexists(path):
        return True
    if seen is not None and _file_seen(path) != seen:
        log.warning("Picture %s kept: it isn't the one known (changed or "
                    "put there meanwhile)", path.name)
        return False
    try:
        path.unlink()
    except FileNotFoundError:
        return True
    except OSError as e:
        log.warning("Could not delete picture %s: %s", path, e)
        return False
    return True


def game_preset_path(game):
    """Path of the preset a game uses, or None if unset or deleted."""
    name = game.get("preset")
    path = CONFIG_DIR / name if name else None
    return path if path is not None and path.is_file() else None


# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------
MAX_FOLDER = 80             # longer folder names are cut
MAX_NOTE = 500              # longer notes are cut
MAX_VERSIONS = 10           # earlier versions kept in a preset, the newest ones
KEEP = object()            # write_preset(): the folder stays


def clean_folder(folder):
    """A folder name as stored: one line of printable characters, or None
    for no folder."""
    if not isinstance(folder, str):
        return None
    return one_line(folder, MAX_FOLDER) or None


def clean_note(note):
    """The note of a preset as stored: lines of printable characters, or
    None for no note."""
    if not isinstance(note, str):
        return None
    lines = ("".join(c for c in line.replace("\t", " ") if c.isprintable()).rstrip()
             for line in note.splitlines())
    return "\n".join(lines).strip()[:MAX_NOTE].rstrip() or None


def _scan():
    """[(name, path, folder)] of all presets, sorted by file name."""
    if not CONFIG_DIR.exists():
        return []
    result = []
    for f in sorted(CONFIG_DIR.glob("*.json")):
        data = _listed(f)
        name = data.get("name") if isinstance(data.get("name"), str) else f.stem
        result.append((name, f, clean_folder(data.get("folder"))))
    return result


def _listed(path):
    """The dict of the preset file at path as the list of presets reads
    it (its name and folder), {} if it can't be read as one: damaged, no
    object, or nested deeper than MAX_PRESET_DEPTH (refused the same on
    every Python; within the limit, json.loads() may still give up).
    Such a file is listed by its file name, without a folder, as a
    damaged one always was; applying it still fails (read_preset()).
    Its file keeps the folder stored in it, which shows again once the
    file can be read. Nothing is written."""
    try:
        text = _read_regular(path)[1].decode("utf-8")
        if _nested_deeper(text, MAX_PRESET_DEPTH):
            return {}
        data = json.loads(text)
    except (OSError, ValueError, RecursionError):  # also JSONDecodeError, UnicodeDecodeError
        return {}
    return data if isinstance(data, dict) else {}


def list_presets():
    """[(name, path)] of all presets, sorted by file name."""
    return [(name, path) for name, path, _folder in _scan()]


def _kept_folders():
    """Folders the user made, kept also while empty (setting
    "preset_folders")."""
    return _folder_names(get_setting("preset_folders", []))


def _folder_names(kept):
    if not isinstance(kept, list):
        return []
    names, seen = [], set()
    for folder in map(clean_folder, kept):
        if folder is not None and folder.casefold() not in seen:
            seen.add(folder.casefold())
            names.append(folder)
    return names


def _keep_folders(names, strict=False):
    """Store the folders kept; whether they were written. strict: raise
    SettingsFileError if not (app.json can't be used or written)."""
    why = _set_setting("preset_folders", sorted(names, key=str.casefold) or None)
    if why is not None and strict:
        raise SettingsFileError(f"The folders can't be changed: "
                                f"{APP_SETTINGS_FILE.name} {why}")
    return why is None


def _add_folder(folder, respell=True, strict=False):
    """add_folder(); (its name as stored, whether the folders kept hold it
    now)."""
    folder = existing_folder(folder) if respell else clean_folder(folder)
    if folder is None:
        return None, True
    kept = _kept_folders()
    if folder.casefold() in {k.casefold() for k in kept}:
        return folder, True
    return folder, _keep_folders(kept + [folder], strict)


def add_folder(folder, respell=True, strict=False):
    """Keep folder, also while no preset is in it. Returns its name as
    stored: with respell, an existing folder's spelling. None: no name.
    strict: raises SettingsFileError if it can't be kept (app.json can't
    be used or written); else that is only logged and told
    (set_refusal_listener())."""
    return _add_folder(folder, respell, strict)[0]


def list_presets_by_folder(empty=False):
    """[(folder, [(name, path)])]: first the presets without a folder
    (folder None, left out if there are none), then each folder by name;
    with empty, also the kept folders without presets."""
    groups, spelled = {}, {}        # "BeamNG" and "beamng" are one folder
    for name, path, folder in _scan():
        key = folder.casefold() if folder is not None else None
        spelled.setdefault(key, folder)
        groups.setdefault(key, []).append((name, path))
    if empty:
        for folder in _kept_folders():
            spelled.setdefault(folder.casefold(), folder)
            groups.setdefault(folder.casefold(), [])
    keys = sorted(k for k in groups if k is not None)
    return ([(None, groups[None])] if None in groups else []) + \
        [(spelled[k], groups[k]) for k in keys]


def list_folders():
    """The names of all folders, also empty ones, sorted."""
    return [f for f, _presets in list_presets_by_folder(empty=True)
            if f is not None]


def existing_folder(folder, besides=None):
    """folder cleaned, written as an existing folder of the same name is,
    e.g. "beamng" as "BeamNG"; besides: a folder not to count."""
    folder = clean_folder(folder)
    if folder is None:
        return None
    skip = clean_folder(besides)
    for known in list_folders():
        if known.casefold() == folder.casefold() and (
                skip is None or known.casefold() != skip.casefold()):
            return known
    return folder


def preset_folder(path):
    """The folder of the preset at path, or None."""
    return clean_folder(_listed(path).get("folder"))


def preset_note(path):
    """The user's note on the preset at path, or None."""
    return clean_note(_listed(path).get("note"))


def preset_notes():
    """{path: note} of all presets with a note."""
    if not CONFIG_DIR.exists():
        return {}
    notes = {path: preset_note(path) for path in CONFIG_DIR.glob("*.json")}
    return {path: note for path, note in notes.items() if note is not None}


class PresetVersion(typing.NamedTuple):
    """Values a preset held before others were saved into it."""
    index: int          # its place in the "history" of the file
    replaced: typing.Optional[float]    # time.time() then, None: can't be told
    values: dict        # as the file held them, not checked


def preset_versions(data):
    """The earlier versions in data, the dict of a preset file, the newest
    first. Entries that are none (another program's, damaged) are left out."""
    history = data.get("history")
    versions = []
    for index, entry in enumerate(history if isinstance(history, list) else ()):
        if not isinstance(entry, dict):
            continue
        values, when = entry.get("values"), entry.get("replaced")
        if not isinstance(values, dict) or not values:
            continue
        # Up to the year 9999, the last one a date can be shown of
        if (isinstance(when, bool) or not isinstance(when, (int, float))
                or not 0 < when < 253402300800):
            when = None
        versions.append(PresetVersion(index, when, values))
    return versions


def presets_with_versions():
    """The paths of all presets that hold earlier versions."""
    if not CONFIG_DIR.exists():
        return set()
    return {path for path in CONFIG_DIR.glob("*.json")
            if preset_versions(_listed(path))}


def _with_history(data, old, file_name, without=None):
    """data, what a preset file is to hold instead of old (parse_preset();
    None: no file yet), with the values of old as the newest of its earlier
    versions if data holds others; at most MAX_VERSIONS are kept. without:
    the index of one left out, as data has its values now. Changes neither.

    A "history" that is no list isn't Understeer's: it stays as it is.
    Values nested so deeply that the file couldn't be read any more with
    them further down in it aren't kept. Raises ValueError, with file_name in
    its message, for values that can't be written (_preset_text())."""
    if old is None:
        return data
    data = dict(data)
    history = old.get("history")
    if history is None:
        history = []
    elif not isinstance(history, list):
        data["history"] = history
        return data
    history = [entry for i, entry in enumerate(history) if i != without]
    values = old.get("values", {})
    if values and values != data["values"]:
        entry = {"replaced": int(time.time()), "values": values}
        # The preset and the list are around it
        if not _nested_deeper(_preset_text(entry, file_name), MAX_PRESET_DEPTH - 2):
            history.insert(0, entry)
    if history:
        data["history"] = history[:MAX_VERSIONS]
    else:
        data.pop("history", None)
    return data


def preset_path(name):
    """File for a new preset called name."""
    return CONFIG_DIR / (re.sub(r"[/\\]", "_", name) + ".json")


def read_preset(path):
    """Return (name, values) of a preset file. Raises OSError, or
    ValueError for a file that holds no preset, also for one nested
    deeper than MAX_PRESET_DEPTH (the preset object counted): refused
    before json.loads() reads it, the same on every Python. Otherwise
    read as leniently as ever, not as parse_preset() reads."""
    path = pathlib.Path(path)
    data = _lenient_preset(path.read_text(encoding="utf-8"), path.name)
    name = data.get("name")
    return (name if isinstance(name, str) else path.stem), data.get("values", {})


def _lenient_preset(text, what):
    """The dict of a preset from its text, read as read_preset() reads it:
    leniently (NaN, keys twice), but nested no deeper than
    MAX_PRESET_DEPTH (refused before json.loads() reads it) and an object
    whose "values", if there, is an object. Raises ValueError (also
    json.loads()' own), with what in the message of its own."""
    # Not in the try below: refused before json.loads() is given the text
    if _nested_deeper(text, MAX_PRESET_DEPTH):
        raise ValueError(f"{what} is nested too deeply to be a preset")
    try:
        data = json.loads(text)
    except RecursionError:
        raise ValueError(f"{what} is nested too deeply to be a preset") from None
    if not isinstance(data, dict) or not isinstance(data.get("values", {}), dict):
        raise ValueError(f"{what} holds no preset")
    return data


def check_preset(raw, what="the preset file"):
    """The dict of a preset from its bytes (e.g. one in an export), read
    as read_preset() reads a preset file (_lenient_preset()), not as
    strictly as parse_preset(). Raises ValueError: not UTF-8, damaged,
    nested too deeply, or no preset."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ValueError(f"{what} can't be read as a preset: {e}") from None
    return _lenient_preset(text, what)


def write_preset(path, name, values, folder=KEEP):
    """Write a preset file; raises OSError. folder: the folder to put it
    in, None for none; left out, a preset written again stays in its
    folder. The note of a preset written again stays, it is the user's own,
    and the values it had are kept as an earlier version (_with_history();
    not those of a file that can't be read strictly). Returns whether the
    folders kept hold its folder (False: the preset was written, but a new
    folder couldn't be kept as app.json can't be used or written; it shows
    while a preset is in it)."""
    folder_kept = True
    if folder is KEEP:
        folder = preset_folder(path)
    elif clean_folder(folder):
        # kept once the preset leaves
        folder_kept = _add_folder(folder, respell=False)[1]
    data = {"name": name}
    folder = clean_folder(folder)
    if folder:
        data["folder"] = folder
    data["values"] = values
    note = preset_note(path)
    if note:
        data["note"] = note
    try:
        old = parse_preset(_read_regular(path)[1], pathlib.Path(path).name)
    except (OSError, ValueError):       # also a new preset
        old = None
    data = _with_history(data, old, pathlib.Path(path).name)
    write_file(path, json.dumps(data, indent=2))
    return folder_kept


class SavedPreset(dict):
    """The dict update_preset() wrote. folder_kept: False if the preset was
    written, but its new folder couldn't be added to the folders kept
    (app.json can't be used or written); it shows while a preset is in it."""
    folder_kept = True


# -- saving the current settings into a preset (the window's Save) ------------
# Unlike write_preset(), which writes a preset as given, these keep what a
# preset file holds besides the values saved into it: settings that can't
# be shown here (not supported by this wheelbase, unknown to this version,
# or with values it doesn't take) and fields of other versions. The file
# keeps its data, not its formatting.
NEW_PRESET = object()       # update_preset(): no file may be there yet


class PresetConflict(Exception):
    """The preset file isn't what saving was started with: changed or gone,
    or there already for a new preset. Nothing was written."""


def _no_duplicates(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f"the key {key!r} is in it twice")
        data[key] = value
    return data


def _no_constant(name):
    raise ValueError(f"{name} is no number JSON knows")


def _finite(text):
    """A JSON number with a fraction or exponent, as a float that can be
    written again: not one too big for it, e.g. 1e400."""
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"the number {text} is too big")
    return value


MAX_PRESET_DEPTH = 64   # lists and objects in each other in a preset file


def parse_preset(raw, what="the preset file"):
    """The dict of a preset file from its bytes, read strictly: UTF-8,
    JSON without keys given twice (in any object), NaN, Infinity or
    numbers too big for a float (1e400), an object whose "values", if
    there, is an object. Raises ValueError, with what (e.g. the file
    name) in its message. Numbers with a fraction are read as floats: the
    data is kept, not how a number was written or digits beyond a float's
    precision. Lists and objects nested deeper than MAX_PRESET_DEPTH (the
    preset object counted) are refused before json.loads() reads them,
    the same on every Python (_nested_deeper()); text within the limit
    can still be refused by json.loads() itself."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ValueError(f"{what} can't be read as a preset: {e}") from None
    # Not in the try below, which would take it for an error of json
    if _nested_deeper(text, MAX_PRESET_DEPTH):
        raise ValueError(f"{what} is nested too deeply to be a preset")
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicates,
                          parse_constant=_no_constant, parse_float=_finite)
    except RecursionError:
        raise ValueError(f"{what} is nested too deeply to be a preset") from None
    except ValueError as e:     # also JSONDecodeError
        raise ValueError(f"{what} can't be read as a preset: {e}") from None
    if not isinstance(data, dict) or not isinstance(data.get("values", {}), dict):
        raise ValueError(f"{what} holds no preset")
    return data


def read_preset_file(path):
    """(raw bytes, dict) of the preset file at path, for saving into it:
    the bytes it holds now and parse_preset() of them. Raises OSError,
    or ValueError for a file that can't be read as a preset."""
    path = pathlib.Path(path)
    raw = path.read_bytes()
    return raw, parse_preset(raw, path.name)


def merged_preset(old, name, values, folder=KEEP):
    """What a preset file holds once values are saved into it; changes
    nothing. old: the dict the file holds (parse_preset()), None for a new
    file, which gets the form write_preset() writes. values replace the
    entries of their ids only; the file's other entries and fields stay.
    name is set; folder as at write_preset(): left out, the folder the file
    has stays (cleaned), None takes it out of any."""
    if folder is KEEP:
        folder = old.get("folder") if old is not None else None
    folder = clean_folder(folder)
    if old is None:
        data = {"name": name}
        if folder:
            data["folder"] = folder
        data["values"] = dict(values)
        return data
    data = dict(old)
    data["name"] = name
    if folder:
        data["folder"] = folder
    else:
        data.pop("folder", None)
    merged = dict(old.get("values", {}))
    merged.update(values)
    data["values"] = merged
    return data


def update_preset(path, name, values, expected, folder=KEEP):
    """Save values into the preset file at path, keeping all else it holds
    (merged_preset()) and the values it had until now as an earlier version
    (_with_history()), completely or not at all (write_file()). Returns the
    dict written (a SavedPreset: its folder_kept False if the preset was
    written, but its folder couldn't be added to the folders kept).

    expected says what the file is to hold, there is no default:
    NEW_PRESET for a new preset, no file may be there; else the bytes it
    was read as when saving was started (read_preset_file()), the file
    must hold them still. Otherwise PresetConflict, nothing written.

    The file is compared once, then read, merged, turned into text and
    written to a .part file before it replaces the file: no atomic
    compare-and-swap. A file changed, made or removed by someone else in
    that time (however long it takes) is replaced or made all the same,
    and one put back with the same bytes counts as unchanged.

    Raises PresetConflict, ValueError (a file that can't be read or
    written as a preset: left as it is, nothing written) or OSError."""
    path = pathlib.Path(path)
    if expected is NEW_PRESET:
        if os.path.lexists(path):
            raise PresetConflict(f"{path.name} is there already")
        old = None
    elif isinstance(expected, bytes):
        old = _read_expected(path, expected)
    else:
        raise TypeError("expected: NEW_PRESET or the bytes the file was read as")
    data = SavedPreset(_with_history(merged_preset(old, name, values, folder),
                                     old, path.name))
    # All of the text first: if it can't be made, nothing is written
    text = _preset_text(data, path.name)
    write_file(path, text)
    if folder is not KEEP and clean_folder(folder):
        # kept once the preset leaves
        data.folder_kept = _add_folder(folder, respell=False)[1]
    return data


def _read_expected(path, expected):
    """The dict of the preset file at path, which must hold the bytes
    expected still: else PresetConflict. Raises ValueError or OSError too."""
    try:
        current = path.read_bytes()
    except FileNotFoundError:
        raise PresetConflict(f"{path.name} is gone") from None
    if current != expected:
        raise PresetConflict(f"{path.name} was changed")
    return parse_preset(current, path.name)


def restore_preset_version(path, expected, version):
    """Give the preset at path back exactly the values of version, an earlier
    one (PresetVersion), also entries unknown here. The values it had until
    now take its place among the earlier versions, if it is still there;
    name, folder, note and all else stay. expected: the bytes the file was
    read as, compared as at update_preset(). Returns the dict written.
    Raises PresetConflict, ValueError or OSError, with nothing written."""
    path = pathlib.Path(path)
    old = _read_expected(path, expected)
    index = next((v.index for v in preset_versions(old)
                  if v[1:] == version[1:]), None)
    data = _with_history({**old, "values": version.values}, old, path.name,
                         without=index)
    write_file(path, _preset_text(data, path.name))
    return data


def _preset_text(data, file_name):
    """The text of a preset file holding data (a dict), all of it, before
    anything is written. Raises ValueError, with file_name in its message,
    for data that can't be written as JSON (e.g. nested too deeply)."""
    try:
        return json.dumps(data, indent=2, allow_nan=False)
    except RecursionError:
        raise ValueError(f"{file_name} is nested too deeply to be written "
                         f"as a preset") from None
    except ValueError as e:
        raise ValueError(f"{file_name} can't be written as a preset: {e}") from None


class FolderChangeIncomplete(OSError):
    """The folder list was published before the operation stopped."""

    def __init__(self, moved, total, error):
        super().__init__(str(error))
        self.moved = moved
        self.total = total


def _plan_preset_folder(path, folder, listed=KEEP):
    """Bind the edited document to the regular file it was read from."""
    target = import_target(path)
    if target.seen is None:
        raise FileNotFoundError(errno.ENOENT, "preset is missing", str(path))
    data = check_preset(read_import_target(target, target.seen[2]), target.path.name)
    if listed is not KEEP and clean_folder(data.get("folder")) != listed:
        raise OSError(errno.ESTALE, "preset folder changed since it was listed",
                      str(path))
    if folder is None:
        data.pop("folder", None)
    else:
        data["folder"] = folder
    return target, json.dumps(data, indent=2)


def _check_preset_folder_target(target):
    if import_target(target.path) != target:
        raise OSError(errno.ESTALE, "preset changed since it was checked",
                      str(target.path))
    if not os.access(target.path.parent, os.W_OK | os.X_OK):
        raise PermissionError(errno.EACCES, "folder is not writable",
                              str(target.path.parent))


def set_preset_note(path, note):
    """Give the preset at path a note (None or empty: take it away),
    keeping all else its file holds. Raises OSError, or ValueError for a
    file that can't be read as a preset, if the note wasn't written
    (WriteUnfinished: if what followed writing it failed)."""
    target = import_target(path)
    if target.seen is None:
        raise FileNotFoundError(errno.ENOENT, "preset is missing", str(path))
    data = parse_preset(read_import_target(target, target.seen[2]), target.path.name)
    note = clean_note(note)
    if note is None:
        data.pop("note", None)
    else:
        data["note"] = note
    text = _preset_text(data, target.path.name)
    _check_preset_folder_target(target)
    write_import_file(target, text)


def _plan_folder_list(change):
    """Prepare app.json from the same settings snapshot as its folder list."""
    def merge(old, _new):
        data = {} if old is None else old
        names = change(_folder_names(data.get("preset_folders")))
        if names:
            data["preset_folders"] = sorted(names, key=str.casefold)
        else:
            data.pop("preset_folders", None)
        return data

    path = APP_SETTINGS_FILE
    why = _refusal(path)
    if why is not None:
        _refused(path, why, False)
        raise SettingsFileError(f"{path.name} {why}")
    try:
        target = import_target(path)
        plan = plan_settings(path, {}, merge, sort_keys=True)
        if import_target(path) != target:
            raise OSError(errno.ESTALE, "changed while it was read")
        missing = []
        if target.folder is None:
            for directory in (CONFIG_DIR, path.parent):
                entry = import_folder(directory)
                if entry.seen is None:
                    missing.append(entry)
        parent = missing[0].path.parent if missing else path.parent
        if not os.access(parent, os.W_OK | os.X_OK):
            raise PermissionError(errno.EACCES, "folder is not writable", str(parent))
    except OSError as e:
        _refused(path, str(e), False)
        raise SettingsFileError(f"{path.name}: {e}") from e
    return plan, target, missing


def _write_folder_list(plan, target, missing):
    """Publish the planned folder list and keep the settings refusal notices."""
    folder = None
    try:
        if missing:
            check_planned(plan)
        for directory in missing:
            try:
                folder = make_import_folder(directory, folder)
            except WriteUnfinished as e:
                # Only a directory was created; app.json wasn't published.
                raise OSError(str(e)) from e
        write_planned(plan, target, folder)
    except WriteUnfinished:
        raise
    except OSError as e:
        _refused(plan.path, str(e), False)
        raise SettingsFileError(f"{plan.path.name}: {e}") from e


def _with_folder(names, folder):
    if folder is not None and folder.casefold() not in {n.casefold() for n in names}:
        return names + [folder]
    return names


def set_preset_folder(path, folder):
    """Move one preset, keeping its other fields, then keep a new folder in
    app.json too. In this order nothing is left of a new folder if the
    preset can't be written: it is only shown while a preset is in it.
    Returns whether the folders kept hold it (False: the preset was moved
    all the same, as with a preset saved into an unkept folder). Raises
    OSError or ValueError if the preset wasn't moved (WriteUnfinished: if
    what followed writing it failed)."""
    folder = existing_folder(folder)
    target, text = _plan_preset_folder(path, folder)
    _check_preset_folder_target(target)
    write_import_file(target, text)

    def kept():
        return folder is None or folder.casefold() in {
            name.casefold() for name in _kept_folders()}

    if kept():
        return True
    try:
        _write_folder_list(*_plan_folder_list(
            lambda names: _with_folder(names, folder)))
    except SettingsFileError:
        return False
    except WriteUnfinished as e:
        log.warning("Folder %r: %s", folder, e)
        return kept()
    return True


def rename_folder(old, new):
    """Give a folder a new name (also another spelling, e.g. "beamng" to
    "BeamNG"), or merge it into another one (new None: the presets leave
    the folder, which is gone then). Prepare the settings and every
    visible affected preset first. Returns how many presets moved;
    raises FolderChangeIncomplete if the folder list was published but
    a subsequent step failed. No retry or rollback."""
    old, new = clean_folder(old), existing_folder(new, besides=old)
    if old is None:
        return 0
    old_key = old.casefold()
    moves = [_plan_preset_folder(path, new, listed=folder)
             for _name, path, folder in _scan()
             if folder is not None and folder.casefold() == old_key and folder != new]

    def change(names):
        kept = [name for name in names if name.casefold() != old_key]
        return _with_folder(kept, new)

    settings = _plan_folder_list(change)
    for target, _text in moves:
        _check_preset_folder_target(target)
    try:
        _write_folder_list(*settings)
    except WriteUnfinished as e:
        raise FolderChangeIncomplete(0, len(moves), e) from e
    moved = 0
    for target, text in moves:
        try:
            write_import_file(target, text)
        except WriteUnfinished as e:
            raise FolderChangeIncomplete(moved + 1, len(moves), e) from e
        except OSError as e:
            raise FolderChangeIncomplete(moved, len(moves), e) from e
        moved += 1
    return moved


def delete_folder(folder):
    """Remove a folder; its presets stay, without a folder. Returns how
    many presets moved; the same errors as rename_folder()."""
    return rename_folder(folder, None)


def _preset_folder_is_empty(folder, fd):
    directory = pathlib.Path(CONFIG_DIR)
    _named_directory(directory, fd)
    names = {name for name in os.listdir(fd) if name.endswith(".json")}
    observed = []
    for name in sorted(names):
        try:
            target, data = _read_bound_regular(directory / name, fd)
            record = check_preset(data, name)
        except (OSError, ValueError):
            return False
        stored = record.get("folder")
        member = clean_folder(stored)
        if stored is not None and not isinstance(stored, str):
            return False
        if member is not None and member.casefold() == folder.casefold():
            return False
        observed.append(target)
    return (all(_bound_target(target.path, fd) == target for target in observed)
            and names == {name for name in os.listdir(fd) if name.endswith(".json")})


def forget_empty_preset_folder(folder):
    """Remove only a kept folder name if every current preset can be ruled out."""
    folder = clean_folder(folder)
    if folder is None:
        return False
    fd = _open_import_folder(CONFIG_DIR)
    try:
        if not _preset_folder_is_empty(folder, fd):
            return False

        changed = False

        def without_folder(names):
            nonlocal changed
            kept = [name for name in names if name.casefold() != folder.casefold()]
            changed = kept != names
            return kept

        settings = _plan_folder_list(without_folder)
        if changed:
            if not _preset_folder_is_empty(folder, fd):
                return False
            _write_folder_list(*settings)
        return True
    finally:
        os.close(fd)


# -- renaming a preset ----------------------------------------------------------
# Its file gets the new name; all it holds besides "name" stays, and so do
# the games that use it (games.json). Nothing is replaced that is there:
# the new file is made beside the old one first and published with a hard
# link, which never replaces anything. Every file is checked again before
# the next step; a change seen stops it there, with the files as they are.
# Not atomic: between a check and the step after it another program can
# still change a file (no compare-and-swap), and one put back with the
# same bytes counts as unchanged. The new file, then games.json are made
# durable (fsync) before the old file is removed: after a power failure at
# least one of the two is there whole. No journal: it can leave both.
_UNKNOWN = object()     # a file that is there, but can't be read as a file


class GamesFileError(ValueError):
    """games.json can't be read as a list of games, so the games that use a
    preset can't be told. Nothing was changed."""


class PresetRenameIncomplete(Exception):
    """Renaming a preset stopped after it changed files. What is known of
    them, as seen last (each only as far as it could be checked):

    new_file: the file made for the new name (new_path):
        "none" none was made; "removed" made and taken away again;
        "ours" there as made; "gone" not there any more; "other" another
        file there now or the one made changed; "unknown" can't be told.
    games: what renaming itself did to games.json: "unchanged" it didn't
        replace it (not written, or writing it failed, which write_file()
        does before replacing anything); "updated" it was written. Only
        what was done, not what it holds now: see games_seen.
    games_seen: what games.json holds now, as seen last: "as_read" as when
        renaming started (also still not there); "as_written" what renaming
        wrote into it; "other" something else (also there now, not before);
        "missing" not there any more; "unreadable" can't be read as a file.
    old_file: the preset file renamed: "kept" there as before; "changed";
        "gone"; "unknown".
    temp_left: a temporary file of renaming left behind, or None.
    part_left: a temporary file still identified after a failed games.json
        write and cleanup, or None.
    part_unsure: the temporary file's fate after a failed games.json write
        could not be verified.
    notes: what else went wrong after the error (e.g. taking the new file
        away again), for the log.
    """

    def __init__(self, reason, new_path, new_file, games, old_file,
                 temp_left=None, notes=(), *, games_seen, part_left=None,
                 part_unsure=False):
        super().__init__(reason)
        self.reason = reason
        self.new_path = new_path
        self.new_file = new_file
        self.games = games
        self.games_seen = games_seen
        self.old_file = old_file
        self.temp_left = temp_left
        self.part_left = part_left
        self.part_unsure = part_unsure
        self.notes = tuple(notes)

    @property
    def games_as_expected(self):
        """Whether games.json is seen to hold what renaming left it with:
        what it wrote, or else what it held when renaming started."""
        return self.games_seen == ("as_written" if self.games == "updated"
                                   else "as_read")

    @property
    def undone(self):
        """Whether all renaming changed was taken back, as checked: the new
        file gone again (or never made), games.json neither written nor
        seen otherwise, the old file as before, nothing left behind."""
        return (self.new_file in ("none", "removed") and self.games == "unchanged"
                and self.games_seen == "as_read" and self.old_file == "kept"
                and self.temp_left is None and self.part_left is None
                and not self.part_unsure)


def _read_regular(path, follow=True, *, dir_fd=None):
    """(stat, bytes) of the regular file at path, read through one file
    descriptor, opened without blocking (a FIFO put there can't hang it);
    follow=False: not through a symlink at path. Raises
    FileNotFoundError if nothing is there, else OSError, also for a
    file that isn't a regular one."""
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
    if not follow:
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags) if dir_fd is None else os.open(path, flags, dir_fd=dir_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        chunks = []
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
        return st, b"".join(chunks)
    finally:
        os.close(fd)


def _bound_target(path, fd):
    """Observe a regular file through its directory, still at the named path."""
    directory = _named_directory(path.parent, fd)
    st = _regular_or_missing(fd, path.name, path)
    if st is None:
        return ImportTarget(path, directory, None, None)
    return ImportTarget(path, directory, _target_identity(st),
                        stat.S_IMODE(st.st_mode))


def _read_bound_regular(path, fd):
    """Read the whole regular file and check that its identity still matches."""
    st, data = _read_regular(path.name, follow=False, dir_fd=fd)
    target = _bound_target(path, fd)
    if target.seen != _target_identity(st) or len(data) != st.st_size:
        raise OSError(errno.ESTALE, "the file changed while it was read", str(path))
    return target, data


def _snapshot(path):
    """The bytes of the file at path now; None if nothing is there,
    _UNKNOWN if it can't be read (never equal to bytes or None)."""
    try:
        return _read_regular(path)[1]
    except FileNotFoundError:
        return None
    except OSError:
        return _UNKNOWN


MAX_GAMES_DEPTH = 64    # lists and objects in each other in games.json


def _nested_deeper(text, limit):
    """Whether the JSON text nests lists and objects deeper than limit:
    the outermost one is at depth 1, each one in it a level deeper.
    Brackets in strings don't count. One pass, no recursion; stops at the
    first bracket too deep. No check of the syntax: json.loads() does
    that (broken text within the limit is left to it)."""
    depth = 0
    in_string = escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False         # any escaped character: \" \\ \u...
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch == "[" or ch == "{":
            depth += 1
            if depth > limit:
                return True
        elif ch == "]" or ch == "}":
            depth = max(depth - 1, 0)   # closing too many hides no depth
    return False


def _games_parse(raw):
    """The list games.json holds, from its bytes, read strictly as
    parse_preset() reads a preset: b"" or anything else that isn't a list
    raises GamesFileError. Lists and objects nested deeper than
    MAX_GAMES_DEPTH are refused before json.loads() reads them, the same
    on every Python (where it gives up depends on the stack)."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise GamesFileError(f"{GAMES_FILE.name} can't be read: {e}") from None
    # Not in the try below: GamesFileError is a ValueError
    if _nested_deeper(text, MAX_GAMES_DEPTH):
        raise GamesFileError(f"{GAMES_FILE.name} is nested too deeply")
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicates,
                          parse_constant=_no_constant, parse_float=_finite)
    except RecursionError:
        raise GamesFileError(f"{GAMES_FILE.name} is nested too deeply") from None
    except ValueError as e:     # also JSONDecodeError
        raise GamesFileError(f"{GAMES_FILE.name} can't be read: {e}") from None
    if not isinstance(data, list):
        raise GamesFileError(f"{GAMES_FILE.name} holds no list of games")
    return data


def _uses(game, file_name):
    """Whether an entry of games.json is a game using the preset file
    file_name, as load_games() reads it: an object with a text "game";
    its "preset" counts only as the plain file name it is."""
    return (isinstance(game, dict) and isinstance(game.get("game"), str)
            and game.get("preset") == file_name)


def _retarget(games, old, new):
    """The text of games.json with the games using preset file old using
    new; None if no game uses it. Every other entry and field stays as
    it is, in its place. Raises GamesFileError if it can't be written."""
    if not any(_uses(g, old) for g in games):
        return None
    games = [dict(g, preset=new) if _uses(g, old) else g for g in games]
    try:
        return json.dumps(games, indent=2, allow_nan=False)
    except RecursionError:
        raise GamesFileError(f"{GAMES_FILE.name} is nested too deeply") from None
    except ValueError as e:
        raise GamesFileError(f"{GAMES_FILE.name} can't be written: {e}") from None


def _target_state(path, ident, data):
    """What is at path now, compared with the file made (its st_dev,
    st_ino ident and bytes data): "ours", "gone", "other" (a symlink,
    a file that isn't regular, another file, or other bytes) or
    "unknown". Not through a symlink, without blocking on a FIFO, the
    bytes through the descriptor checked."""
    try:
        st, now = _read_regular(path, follow=False)
    except FileNotFoundError:
        return "gone"
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.EINVAL, errno.ENXIO):
            return "other"  # a symlink, a FIFO or another special file
        return "unknown"
    if (st.st_dev, st.st_ino) != ident or now != data:
        return "other"
    return "ours"


def _still_at(path, ident):
    """Whether path is still the regular file ident (st_dev, st_ino),
    right before it is removed; looks only."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and (st.st_dev, st.st_ino) == ident


class _Rename:
    """One renaming of a preset file to another file (rename_preset())."""

    def __init__(self, path, new_path, raw, body, games_raw, games_text):
        self.path, self.new_path = path, new_path
        self.raw, self.body = raw, body     # the old file, the new one as bytes
        self.games_raw = games_raw          # games.json then, None: not there
        self.games_text = games_text        # to write, None: no game uses it
        self.games_after = (games_text.encode("utf-8") if games_text is not None
                            else games_raw)
        self.ident = self.temp = None
        self.new_file = "none"
        self.games_written = False
        self.temp_left = None
        self.part_left, self.part_unsure = None, False
        self.notes = []

    def run(self):
        self._publish()
        self.new_file = _target_state(self.new_path, self.ident, self.body)   # V1
        if self.new_file != "ours":
            self._drop_temp()
            raise self._incomplete(f"{self.new_path.name} isn't the file made")
        error = self._drop_temp()
        if error is not None:   # E3: no other step, at most taken back
            self._compensate()
            raise self._incomplete(error)
        try:
            sync_folder(self.new_path.parent)
        except OSError as e:
            self._compensate()
            raise self._incomplete(str(e)) from e
        if self.games_text is not None:
            problem = self._changed(self.games_raw)                         # V2
            if problem:
                self._compensate()
                raise self._incomplete(problem)
            try:
                write_file(GAMES_FILE, self.games_text)
            except OSError as e:
                self.part_left = getattr(e, "part_left", None)
                self.part_unsure = getattr(e, "part_unsure", False)
                self._compensate()
                raise self._incomplete(str(e)) from e
            self.games_written = True
            try:
                sync_folder(GAMES_FILE.parent)
            except OSError as e:    # the old file stays: games may still use it
                raise self._incomplete(str(e)) from e
        problem = self._changed(self.games_after)                           # V3
        if problem:
            raise self._incomplete(problem)
        try:
            self.path.unlink()
        except FileNotFoundError:
            raise self._incomplete(f"{self.path.name} is gone") from None
        except OSError as e:
            raise self._incomplete(str(e)) from e
        return self.new_path

    def _publish(self):
        """Make the new file: all of it written to a temporary file of its
        own in the same folder, fsync()ed, then linked to the new name,
        which never replaces a file there. Raises OSError with nothing left,
        or PresetRenameIncomplete if the temporary file is left."""
        fd, temp = tempfile.mkstemp(dir=self.new_path.parent,
                                    prefix=".understeer-rename-", suffix=".tmp")
        self.temp = pathlib.Path(temp)
        error = None
        try:
            st = os.fstat(fd)
            self.ident = (st.st_dev, st.st_ino)
            view = memoryview(self.body)
            while view:
                written = os.write(fd, view)
                if written <= 0:    # never "nothing written" for ever
                    raise OSError(errno.EIO, "writing made no progress",
                                  str(self.temp))
                view = view[written:]
            os.fsync(fd)
        except OSError as e:
            error = e
        try:
            os.close(fd)
        except OSError as e:
            error = error or e
        if error is None:
            try:
                os.link(self.temp, self.new_path, follow_symlinks=False)
                return
            except OSError as e:
                error = e
        left = self._drop_temp()
        if left is not None:
            raise self._incomplete(str(error)) from error
        raise error

    def _drop_temp(self):
        """Remove the temporary file if it is still the one made; None
        once it isn't there, else what went wrong (it stays then). One
        that isn't ours (any more) is left as it is."""
        if self.ident is None:      # can't be told as ours: left
            self.temp_left = self.temp
            return f"{self.temp.name} can't be checked"
        try:
            st = os.lstat(self.temp)
        except FileNotFoundError:
            return None
        except OSError as e:
            self.temp_left = self.temp
            return str(e)
        if not (stat.S_ISREG(st.st_mode) and (st.st_dev, st.st_ino) == self.ident):
            log.warning("%s isn't the temporary file made any more, left as it is",
                        self.temp)
            return None
        try:
            self.temp.unlink()
            return None
        except FileNotFoundError:
            return None
        except OSError as e:
            self.temp_left = self.temp
            log.warning("Could not remove %s: %s", self.temp, e)
            return str(e)

    def _changed(self, games):
        """What isn't as it must be before the next step, or None: the old
        file as read, the new one as made, games.json holding games (bytes,
        None: not there)."""
        old = _snapshot(self.path)
        if old is None:
            return f"{self.path.name} is gone"
        if old != self.raw:
            return f"{self.path.name} was changed"
        if _target_state(self.new_path, self.ident, self.body) != "ours":
            return f"{self.new_path.name} was changed"
        now = _snapshot(GAMES_FILE)
        if now is _UNKNOWN:
            return f"{GAMES_FILE.name} can't be read"
        if now != games:
            return f"{GAMES_FILE.name} was changed"
        return None

    def _compensate(self):
        """Take the new file away again, once, only if all is checked to be
        as before but for it (V4): the old file still there as read, the
        new one as made, games.json as it was then, with no game using the
        new file, and nothing written to it. Else both files stay; nothing
        else is tried. games.json is never put back."""
        why = None
        old = _snapshot(self.path)
        games = _snapshot(GAMES_FILE)
        if self.games_written:
            why = f"{GAMES_FILE.name} was written"
        elif old != self.raw:
            why = f"{self.path.name} isn't as it was"
        elif _target_state(self.new_path, self.ident, self.body) != "ours":
            why = f"{self.new_path.name} isn't the file made"
        elif games is _UNKNOWN or games != self.games_raw:
            why = f"{GAMES_FILE.name} isn't as it was"
        else:
            try:
                used = games is not None and any(
                    _uses(g, self.new_path.name) for g in _games_parse(games))
            except GamesFileError:
                used = True
            if used:
                why = f"a game uses {self.new_path.name}"
            elif not _still_at(self.new_path, self.ident):
                why = f"{self.new_path.name} isn't the file made"
            else:
                try:
                    self.new_path.unlink()
                    self.new_file = "removed"
                    return
                except OSError as e:
                    why = f"it can't be removed: {e}"
        self.notes.append(f"{self.new_path.name} not taken away again: {why}")
        log.warning("Renaming %s: %s not taken away again: %s",
                    self.path.name, self.new_path.name, why)

    def _incomplete(self, reason):
        """PresetRenameIncomplete for reason, with the files as seen now."""
        new_file = self.new_file
        if new_file not in ("none", "removed"):
            new_file = _target_state(self.new_path, self.ident, self.body)
        old = _snapshot(self.path)
        old_file = ("gone" if old is None else "unknown" if old is _UNKNOWN
                    else "kept" if old == self.raw else "changed")
        # What renaming did to games.json, and apart from that what it holds
        games = "updated" if self.games_written else "unchanged"
        now = _snapshot(GAMES_FILE)
        if now is _UNKNOWN:
            seen = "unreadable"
        elif now == self.games_raw:
            seen = "as_read"
        elif now is None:
            seen = "missing"
        elif self.games_text is not None and now == self.games_after:
            seen = "as_written"
        else:
            seen = "other"
        log.warning("Renaming %s to %s stopped: %s (new file %s, games %s, seen "
                    "%s, old file %s%s%s)", self.path.name, self.new_path.name,
                    reason, new_file, games, seen, old_file,
                    f", {self.temp_left} left" if self.temp_left else "",
                    f", {self.part_left} left" if self.part_left else "")
        return PresetRenameIncomplete(
            reason, self.new_path, new_file, games, old_file, self.temp_left,
            self.notes, games_seen=seen, part_left=self.part_left,
            part_unsure=self.part_unsure)


def _changed_meanwhile(path, now):
    """PresetConflict for the preset file path, read as now (_snapshot())
    after it was read before; preset_changed tells it is the file itself
    that isn't as read any more (not games.json)."""
    error = PresetConflict(f"{path.name} is gone" if now is None
                           else f"{path.name} was changed")
    error.preset_changed = True
    return error


def rename_preset(path, new_name):
    """Give a preset a new name; its file is renamed to match. Returns the
    new path, once all is done: the new file there, the games that used
    the old one using it (games.json), the old file gone.

    All the file holds stays but its name, as read (strictly, see
    parse_preset()); only the games using it change in games.json. A file
    that stays the same (the same name, or one only spelled otherwise,
    e.g. "A/B" for "A_B.json") is written over, if needed; games.json
    isn't read then.

    Raises before anything is changed: FileExistsError if another file
    has the new file name; PresetConflict if the file or games.json
    changed while renaming; GamesFileError if games.json can't be read
    as a list; ValueError for a file that can't be read or written as a
    preset; OSError. PresetRenameIncomplete once files were changed:
    renaming stopped there, with what is known of them."""
    path = pathlib.Path(path)
    raw, data = read_preset_file(path)
    new_path = preset_path(new_name)
    renamed = dict(data)
    renamed["name"] = new_name
    if new_path == path:
        if data.get("name") == new_name:
            return path         # nothing to change
        text = _preset_text(renamed, path.name)
        now = _snapshot(path)
        if now != raw:
            raise _changed_meanwhile(path, now)
        write_file(path, text)
        return path
    if os.path.lexists(new_path):
        raise FileExistsError(new_path.name)
    body = _preset_text(renamed, new_path.name).encode("utf-8")
    try:
        games_raw = _read_regular(GAMES_FILE)[1]
    except FileNotFoundError:
        games_raw = None
    except OSError as e:
        raise GamesFileError(f"{GAMES_FILE.name} can't be read: {e}") from None
    games_text = None
    if games_raw is not None:
        games_text = _retarget(_games_parse(games_raw), path.name, new_path.name)
    # V0: nothing changed meanwhile, before the first file is made
    now = _snapshot(path)
    if now != raw:
        raise _changed_meanwhile(path, now)
    if _snapshot(GAMES_FILE) != games_raw:
        raise PresetConflict(f"{GAMES_FILE.name} was changed")
    return _Rename(path, new_path, raw, body, games_raw, games_text).run()
