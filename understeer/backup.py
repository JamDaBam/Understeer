"""Export and import everything Understeer keeps, as one ZIP file.

For moving to another computer: presets, games with their pictures, and
the settings in settings/ (slot names, axes, language).
Downloaded Steam covers are left out, they are fetched again.

Inside the file:
    understeer-backup.json      {"format": 1, "version": "1.4.2"}
    presets/<name>.json
    settings/<name>.json
    covers/<picture>

Importing adds to what is there: presets and games with the same name
are replaced, everything else is kept. Settings are taken over key by
key; the preset folders kept (app.json) are joined, slot names
(slot_names.json) are taken over slot by slot, and an axis (axes.json)
the export gives a role takes it with what it had before it was hidden.
Works without GTK.

slot_counts.json of older versions is neither exported nor imported any
more: an entry of it in an older export is skipped as any file unknown
here, whatever it holds (after the checks every entry gets), and the
file on this computer is left as it is.

Before an import writes anything, plan_import() checks every settings
file it changes: one here that can't be used (damaged, no object or
list, nested too deeply, not a file) is never written over, the whole
import is refused (Refused) instead. An import that stops once it began
writing says so (Incomplete). Neither is a transaction: a file changed
between the last check and its write is still written over.

No import without a safety copy of its own (safety_copy()): the bytes
of every file it writes as they are before, which are missing and which
folders it makes, with restore.json and README.txt for putting it back
by hand. Made in the private folder before-import/ next to the log,
under a name of its own (never replacing one), checked once written and
again right before the import, which then writes only as planned
(config.write_import_file()). Nothing restores, rotates or deletes them.

What belongs to this installation only (LOCAL_ONLY_SETTINGS in app.json:
whether to look for new versions and test versions, what GitHub answered
and when, which test versions were told about, the version last run) is
left out of an export and ignored in an import, also in older exports
that have it: a backup from elsewhere can't switch looking for updates
on, nor bring update data that would name a file to install.

What is personal (PRIVATE_SETTINGS in app.json: the SteamGridDB API key)
is left out of an export too, so it can be passed on. An older export
that has it still brings it, as before.
"""
import datetime
import errno
import functools
import hashlib
import io
import json
import logging
import os
import pathlib
import re
import secrets
import stat
import struct
import time
import weakref
import zipfile
import zlib

from . import config

FORMAT = 1
MANIFEST = "understeer-backup.json"
# slot_counts.json, of older versions only, isn't one of them (see above)
SETTINGS = ("app.json", "axes.json", "games.json", "slot_names.json")
# What each holds
SETTINGS_KIND = {name: list if name == "games.json" else dict for name in SETTINGS}
# Settings in app.json that stay on this computer, see above
LOCAL_ONLY_SETTINGS = frozenset({
    "update_check",
    "update_latest",
    "update_checked",
    "beta_notify",
    "beta_latest",
    "beta_checked",
    "beta_handled",
    "beta_notified",
    "last_version",
})
# Settings in app.json never exported, but taken from an older export
PRIVATE_SETTINGS = frozenset({"steamgriddb_key"})
MAX_FILE = 20 * 1024 * 1024         # a cover picture at most
MAX_TOTAL = 200 * 1024 * 1024
MAX_ENTRIES = 10_000                # entries in an export, folders counted
# How entries may be packed: as an export packs them (and a ZIP tool may)
_PACKED = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
# What opening a file that isn't a ZIP file we can read may raise (an
# OSError of the file itself is left to the caller)
_OPEN_ERRORS = (zipfile.BadZipFile, NotImplementedError, ValueError, EOFError)
# What reading a stored or deflated entry that is damaged may raise
_READ_ERRORS = (zipfile.BadZipFile, ValueError, RuntimeError, NotImplementedError,
                EOFError, zlib.error)
_SAFE_NAME = re.compile(r"[^/\\\0]+")

log = logging.getLogger("understeer.backup")


class Error(Exception):
    """Not an Understeer export, or a damaged one."""


class Refused(OSError):
    """The import can't be made, and it wrote nothing: a settings file it
    would change can't be used, what it would write can't be written, a
    file changed since it was checked, or its plan doesn't fit.

    verified: the path of the safety copy import_() checked (unchanged
    since it was made) before it refused, else None (refused before any
    copy was checked: by plan_import(), or by safety_copy() as a plan
    that can't be used)."""
    verified = None


class CopyFailed(Refused):
    """No safety copy could be made (safety_copy()): nothing imported.
    made: the path of one published but then not verified (it stays;
    no safety copy to rely on), else None."""
    made = None


class CopyUnusable(Refused):
    """The safety copy given import_() can't be used: none made for this
    import, used already, or no longer there as it was made (checked
    before anything else). Nothing written; verified stays None. path:
    that copy, if one made by safety_copy() (else None)."""
    path = None


class Incomplete(OSError):
    """The import stopped once it began writing (a write failed, or was
    refused): part of it may be written, the rest is not.

    verified: the path of the safety copy checked right before the first
    write (so always one)."""
    verified = None


def _error(kind, message, **noted):
    """kind(message) (an OSError) with the attributes noted."""
    error = kind(message)
    for name, value in noted.items():
        setattr(error, name, value)
    return error


def _folders():
    return (config.CONFIG_DIR, config.CONFIG_DIR / "settings",
            config.CONFIG_DIR / "covers")


def export(dest):
    """Write the export to dest. Returns {"presets", "games", "covers"} counts.

    Raises OSError.
    """
    from . import log as session_log
    presets_dir, settings_dir, covers_dir = _folders()
    dest = pathlib.Path(dest)
    counts = {"presets": 0, "games": len(config.load_games()), "covers": 0}
    with config._replace_file(dest) as out:
        z = zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED)
        try:
            z.writestr(MANIFEST, json.dumps(
                {"format": FORMAT, "version": session_log.version()}, indent=2))
            for _name, path in config.list_presets():
                z.write(path, "presets/" + path.name)
                counts["presets"] += 1
            for name in SETTINGS:
                if name == "app.json":
                    app = _portable_app_settings(settings_dir / name)
                    if app is not None:
                        z.writestr("settings/" + name, app)
                    elif (settings_dir / name).is_file():
                        log.warning("Export: settings/app.json is damaged, left out")
                elif (settings_dir / name).is_file():
                    z.write(settings_dir / name, "settings/" + name)
            if covers_dir.is_dir():
                for path in sorted(covers_dir.iterdir()):
                    if path.is_file() and not path.name.endswith(".part"):
                        z.write(path, "covers/" + path.name)
                        counts["covers"] += 1
        except BaseException:
            try:
                z.close()
            except OSError as e:
                log.warning("Could not finalize the failed export to %s: %s", dest, e)
            raise
        z.close()
    log.info("Exported to %s: %s", dest, counts)
    return counts


def _portable_app_settings(path):
    """app.json without LOCAL_ONLY_SETTINGS and PRIVATE_SETTINGS, as JSON
    text; None if there is none or it holds no settings (a damaged file
    isn't exported: an import would refuse the whole file for it)."""
    app = config.load_json(path)
    if not isinstance(app, dict):
        return None
    return json.dumps({k: v for k, v in app.items()
                       if k not in LOCAL_ONLY_SETTINGS | PRIVATE_SETTINGS},
                      indent=2, sort_keys=True)


def read(source):
    """Check an export and return what it holds:

    {"presets": {file name: (name, raw bytes)}, "settings": {name: data},
     "covers": {file name: bytes}, "version": str}
    Raises Error, or OSError if it can't be read.

    Before anything is unpacked: at most MAX_ENTRIES entries; no entry
    imported (the manifest, a preset, a settings file, a picture) twice;
    no entry encrypted or packed other than stored or deflated (_PACKED),
    also of those skipped, which are read as ever. JSON is read nested
    no deeper than its limit, checked before it is parsed: settings as
    this computer's settings files are read (config.parse_settings()),
    presets as preset files are (config.check_preset()).
    """
    try:
        z = zipfile.ZipFile(source)
    except _OPEN_ERRORS as e:
        raise Error("not a ZIP file") from e
    with z:
        infos = [info for info in z.infolist() if not info.is_dir()]
        if len(z.infolist()) > MAX_ENTRIES:
            raise Error("too many files in it")
        # What each entry is imported as, before any is unpacked
        targets, seen = [], set()
        for info in infos:
            target = None if _nul_in_name(info) else _target(info.filename)
            if target is not None:
                if target in seen:
                    raise Error(f"{info.filename} is in it twice")
                seen.add(target)
            targets.append(target)
        if (MANIFEST, MANIFEST) not in seen:
            raise Error("not an Understeer export")
        total = 0
        for info in infos:
            if info.file_size > MAX_FILE:
                raise Error(f"{info.filename} is too large")
            total += info.file_size
            if total > MAX_TOTAL:
                raise Error("export too large")
            if info.flag_bits & 0x1:
                raise Error(f"{info.filename} is encrypted")
            if info.compress_type not in _PACKED:
                raise Error(f"{info.filename} is packed in a way not read here")
        entries = []
        for info, target in zip(infos, targets):
            try:
                entries.append((target, info.filename, z.read(info)))
            except _READ_ERRORS as e:
                raise Error(f"{info.filename} is damaged") from e
    raw = next(data for target, _path, data in entries if target == (MANIFEST, MANIFEST))
    try:
        manifest = config.parse_settings(raw, dict, MANIFEST)
    except ValueError as e:
        raise Error(f"not an Understeer export: {e}") from e
    if not isinstance(manifest.get("format"), int):
        raise Error("not an Understeer export")
    if manifest["format"] > FORMAT:
        raise Error("made by a newer Understeer")

    found = {"presets": {}, "settings": {}, "covers": {},
             "version": str(manifest.get("version") or "?")}
    for target, path, data in entries:
        if target is None:
            log.info("Import: skipping %s", path)
            continue
        folder, name = target
        if folder == "presets":
            try:
                preset = config.check_preset(data, path)
            except ValueError as e:
                raise Error(f"{path} is not a preset: {e}") from e
            found["presets"][name] = (str(preset.get("name") or name[:-5]), _bytes(data))
        elif folder == "settings":
            try:
                found["settings"][name] = config.parse_settings(
                    data, SETTINGS_KIND[name], path)
            except ValueError as e:
                raise Error(f"{path} is damaged: {e}") from e
        elif folder == "covers":
            found["covers"][name] = _bytes(data)
    return found


def _target(path):
    """What the entry at path in an export is imported as: (MANIFEST,
    MANIFEST) for the manifest, ("presets" or "settings" or "covers",
    file name), or None for one skipped (an unsafe name, a file unknown
    here), as read() always took them."""
    if path == MANIFEST:
        return (MANIFEST, MANIFEST)
    folder, _, name = path.partition("/")
    if folder == "settings" and _plain_name(name) and name in SETTINGS:
        return (folder, name)
    if folder in ("presets", "covers") and _entry_name(folder, name):
        return (folder, name)
    return None


def _nul_in_name(info):
    """Whether the name of the entry info held a NUL, which zipfile cuts
    it at (info.filename is then shorter than the name in the file): in
    its name (orig_filename) or in a Unicode path field (0x7075), whose
    name zipfile takes instead. Such an entry is never one imported."""
    if "\0" in info.orig_filename or "\0" in info.filename:
        return True
    extra = info.extra
    while len(extra) >= 4:
        kind, size = struct.unpack("<HH", extra[:4])
        if kind == 0x7075 and b"\0" in extra[4:4 + size][5:]:
            return True
        extra = extra[4 + size:]
    return False


def _plain_name(name):
    """Whether name is a plain file name: text, not empty, "." or "..",
    without a path separator (also no backslash) or NUL; so never an
    absolute path or one leading out of its folder."""
    return isinstance(name, str) and bool(_SAFE_NAME.fullmatch(name)) \
        and name not in (".", "..")


def _entry_name(folder, name):
    """Whether name may be the file of an entry in folder ("presets" or
    "covers"), in read() and plan_import() alike: a plain file name
    (_plain_name()); a preset's ending in .json, a picture's not in .part
    (a file half written)."""
    if not _plain_name(name):
        return False
    if folder == "presets":
        return name.endswith(".json")
    return folder == "covers" and not name.endswith(".part")


def summary(found):
    """{"presets", "games", "covers"} counts of what read() found."""
    games = found["settings"].get("games.json")
    return {"presets": len(found["presets"]),
            "games": len(games) if isinstance(games, list) else 0,
            "covers": len(found["covers"])}


def _merge(name, old, new):
    """Settings file contents after importing new over old: games by id,
    the export's replacing those here; other settings key by key, the
    export's value replacing the one here (LOCAL_ONLY_SETTINGS of app.json
    kept), but for the preset folders kept (_merged_folders()), the
    names of a model's slots (_merged_slot_names()) and the axes
    (_merged_axes())."""
    if name == "games.json":
        if not isinstance(new, list):
            return old
        new = [g for g in new if isinstance(g, dict) and isinstance(g.get("game"), str)]
        ids = {g["game"] for g in new}
        old = old if isinstance(old, list) else []
        return [g for g in old if isinstance(g, dict) and g.get("game") not in ids] + new
    if not isinstance(new, dict):
        return old
    if name == "app.json":
        skipped = sorted(k for k in new if k in LOCAL_ONLY_SETTINGS)
        if skipped:
            log.info("Import: kept this computer's %s", ", ".join(skipped))
        new = {k: v for k, v in new.items() if k not in LOCAL_ONLY_SETTINGS}
    merged = dict(old) if isinstance(old, dict) else {}
    if name == "axes.json":
        return _merged_axes(merged, new)
    if name == "app.json" and FOLDERS_SETTING in new:
        new = {**new, FOLDERS_SETTING: _merged_folders(
            merged.get(FOLDERS_SETTING), new[FOLDERS_SETTING])}
    elif name == "slot_names.json":
        new = {model: _merged_slot_names(merged.get(model), names)
               for model, names in new.items()}
    merged.update(new)
    return merged


# The preset folders kept also while empty, in app.json (see config)
FOLDERS_SETTING = "preset_folders"


def _merged_folders(here, there):
    """The preset folders kept after an import: those here, as they are and
    in their order, then those of the export not here yet, in its order.
    The same folder is one config takes for the same (clean_folder(), case
    ignored); an entry config doesn't take for a folder only if it is
    equal. Nothing else is changed. Only lists are joined: with none here
    the export's value is taken, as ever; with none in the export the one
    here stays."""
    if not isinstance(here, list):
        return there
    if not isinstance(there, list):
        return here
    merged = list(here)
    seen = {key for key in map(_folder_key, here) if key is not None}
    for folder in there:
        key = _folder_key(folder)
        if key is None:
            if folder in merged:
                continue
        elif key in seen:
            continue
        else:
            seen.add(key)
        merged.append(folder)
    return merged


def _folder_key(folder):
    """What tells folder apart as config reads it; None if it reads none."""
    folder = config.clean_folder(folder)
    return folder.casefold() if folder is not None else None


def _merged_slot_names(here, there):
    """The names of one model's slots after an import: those here, each
    slot the export names in place of the same one here or added. Only a
    name (text) is taken, "" too, which leaves the slot without a name
    (config reads it as none); a slot the export gives anything else
    stays as it is here, or missing, also of a model new here. Only
    mappings are joined: with none here the export's names are taken;
    with none in the export what is here stays (with none either, the
    export's value, as ever)."""
    if not isinstance(there, dict):
        return here if isinstance(here, dict) else there
    merged = dict(here) if isinstance(here, dict) else {}
    merged.update((slot, name) for slot, name in there.items()
                  if isinstance(name, str))
    return merged


def _merged_axes(here, there):
    """axes.json after an import of there over here (a dict, empty if the
    file is missing): {axis key: role, BEFORE_HIDDEN_KEY: {axis key: role
    before it was hidden}}, as config.read_axis_roles() reads it. An axis
    the export gives a role (text, "" too: shown, no role) takes it, and
    with it what the export says it had before it was hidden: none if it
    isn't hidden; if it is, the export's role before (text not empty),
    none if the export has none for it ("" or no entry, or no
    BEFORE_HIDDEN_KEY at all). What can't be read as such (an entry that
    isn't text, a BEFORE_HIDDEN_KEY that isn't a mapping) changes nothing
    of the axis's role before here. Anything else of the export (a role
    that isn't text, a role before of an axis it gives none) is left out;
    any other axis stays as it is here. BEFORE_HIDDEN_KEY is never an
    axis; it is left as it is unless the import changes it, and removed
    if that leaves it empty."""
    key = config.BEFORE_HIDDEN_KEY
    merged = dict(here)
    container = there.get(key, {})
    entries = container if isinstance(container, dict) else None
    before = merged.get(key)
    before = dict(before) if isinstance(before, dict) else None
    changed = False
    for axis, role in there.items():
        if axis == key or not isinstance(role, str):
            continue
        merged[axis] = role
        if role == "hidden":
            if entries is None:
                continue                        # unreadable: kept
            old = entries.get(axis, "")
            if not isinstance(old, str):
                continue                        # unreadable: kept
            if old:
                before = {} if before is None else before
                before[axis] = old
                changed = True
                continue
        if before is not None and axis in before:
            del before[axis]
            changed = True
    if changed:
        if before:
            merged[key] = before
        else:
            merged.pop(key, None)
    return merged


class ImportPlan:
    """What import_() writes for one read() result, checked before
    anything is written: made by plan_import() for that very result and
    the folders of this computer then, used once."""

    def __init__(self, found, folders, contents, presets, settings, covers):
        self.found = found          # that very object
        self.folders = folders      # _folders() then
        self.contents = contents    # _contents(found) then
        self.presets = presets      # ((path, bytes), ...)
        self.settings = settings    # (config.SettingsPlan, ...)
        self.covers = covers        # ((path, bytes), ...)


# Plans made and not used yet -> what each held when it was made, kept
# apart from it: a plan changed since then doesn't fit
_planned = weakref.WeakKeyDictionary()


def _contents(found):
    """What found holds now, to tell whether it changed since it was
    planned: ((file name, name, bytes) of each preset, (file name, JSON
    text) of each settings file, (file name, bytes) of each picture).
    Raises KeyError, TypeError, ValueError, AttributeError or
    RecursionError for something that is no read() result."""
    return (tuple((name, str(title), _bytes(data))
                  for name, (title, data) in found["presets"].items()),
            tuple((name, json.dumps(data, sort_keys=True))
                  for name, data in found["settings"].items()),
            tuple((name, _bytes(data)) for name, data in found["covers"].items()))


def _bytes(data):
    """data as bytes (a copy of a bytearray, so it can't change later);
    TypeError for anything else."""
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError(f"not bytes: {type(data).__name__}")
    return bytes(data)


_NO_RESULT = (KeyError, TypeError, ValueError, AttributeError, RecursionError)


def plan_import(found):
    """Check what import_(found) would write, before anything is: every
    settings file it changes (config.plan_settings()), the settings it
    brings of the kind their file holds, all of it as it will be written.
    Returns the ImportPlan to give import_(). Raises Refused (an OSError)
    if the import can't be made. Writes nothing."""
    folders = presets_dir, settings_dir, covers_dir = _folders()
    try:
        contents = _contents(found)
    except _NO_RESULT as e:
        raise Refused(f"what is to be imported can't be used: {e!r}") from e
    for folder, entries in (("presets", contents[0]), ("covers", contents[2])):
        for name, *_rest in entries:
            if not _entry_name(folder, name):
                raise Refused(f"{folder}/{name!r} can't be imported: "
                              "no file name such a file may have")
    for name, _title, data in contents[0]:      # as read() checks them
        try:
            config.check_preset(data, f"presets/{name}")
        except ValueError as e:
            raise Refused(f"presets/{name!r} can't be imported: {e}") from e
    settings = []
    for name, data in found["settings"].items():
        kind = SETTINGS_KIND.get(name)
        if kind is None:
            raise Refused(f"settings/{name} isn't a settings file Understeer imports")
        try:
            settings.append(config.plan_settings(
                settings_dir / name, data, functools.partial(_merge, name),
                kind=kind, sort_keys=name != "games.json"))
        except config.SettingsFileError as e:
            raise Refused(str(e)) from e
    plan = ImportPlan(
        found, folders, contents,
        presets=tuple((presets_dir / name, data) for name, _t, data in contents[0]),
        settings=tuple(settings),
        covers=tuple((covers_dir / name, data) for name, data in contents[2]))
    _planned[plan] = _held(plan)
    return plan


def _held(plan):
    return (plan.folders, plan.contents, plan.presets, plan.settings, plan.covers)


# -- the safety copy made before an import ------------------------------------
SAFETY_FOLDER = "before-import"     # in the folder of the log, 0700
SAFETY_FORMAT = "understeer-safety-copy"
SAFETY_VERSION = 1
SAFETY_TRIES = 100                  # names tried, for the copy and its temporary file
MAX_SAFETY_ARCHIVE = MAX_TOTAL + 10 * 1024 * 1024
RESTORE = "restore.json"
README = "README.txt"
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_NEW_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


class SafetyCopy:
    """A safety copy safety_copy() made and published for one plan; what
    import_() needs of it is kept apart from it (_copies), used once."""

    def __init__(self, path):
        self.path = path            # where it is, for telling


# Copies made and not used yet -> (plan, what the plan held (_held()), path,
# identity, size, SHA-256, ((path, config.ImportTarget), ...) of the files,
# (config.FolderTarget, ...) of the folders, (dev, ino) of the log folder
# and of the folder of the copies), kept apart from the copy
_copies = weakref.WeakKeyDictionary()


def _fits(plan, found, held):
    """Raise Refused unless plan, held (_held()) when it was made, is
    unchanged since, one for found, for the folders of this computer now,
    with found unchanged since and the plan whole."""
    if _held(plan) != held:
        raise Refused("the plan doesn't fit what is to be imported")
    if plan.found is not found:
        raise Refused("the plan is one of another import")
    folders = presets_dir, settings_dir, covers_dir = _folders()
    if plan.folders != folders:
        raise Refused("the plan is one for other folders")
    try:
        contents = _contents(found)
    except _NO_RESULT:
        contents = None
    if contents != plan.contents:
        raise Refused("what is to be imported changed since it was planned")
    if (plan.presets != tuple((presets_dir / name, data)
                              for name, _t, data in contents[0])
            or plan.covers != tuple((covers_dir / name, data)
                                    for name, data in contents[2])
            or not all(isinstance(p, config.SettingsPlan) for p in plan.settings)
            or tuple((p.path, p.kind) for p in plan.settings)
            != tuple((settings_dir / name, SETTINGS_KIND.get(name))
                     for name, _text in contents[1])):
        raise Refused("the plan doesn't fit what is to be imported")


def safety_copy(plan):
    """Make the safety copy of what the import of plan (plan_import(),
    not used yet) changes and return it (SafetyCopy), for import_().
    Every file it writes (config.import_target(): a symlink or anything
    but a regular file there, also a folder on the way, refuses it) as it
    is now, read at most MAX_FILE each and MAX_TOTAL in all, at most
    MAX_ENTRIES of them; the missing ones and the folders to make noted.
    Raises Refused (an OSError) if the plan can't be used (no copy made),
    CopyFailed (a Refused) if no copy could be made: either way nothing
    of the import is written. A copy already published stays, also if
    checking it failed (CopyFailed.made). Changes nothing else."""
    held = _planned.get(plan) if isinstance(plan, ImportPlan) else None
    if held is None:
        raise Refused("the import wasn't planned (plan_import()), "
                      "or its plan was used already")
    _fits(plan, plan.found, held)
    try:
        files, folders = _safety_targets(held)
        archive, manifest = _safety_archive(held[0][0], files, folders)
        path, identity, digest, places = _publish(archive, manifest)
    except OSError as e:
        raise _error(CopyFailed, f"no safety copy could be made: {e}",
                     made=getattr(e, "made", None)) from e
    copy = SafetyCopy(path)
    _copies[copy] = (plan, held, path, identity, len(archive), digest, files, folders,
                     places)
    return copy


def _safety_targets(held):
    """(((path, config.ImportTarget), ...) of every file the import of
    held (_held()) writes, (config.FolderTarget, ...) of the folders they
    are in, the outermost first). Raises OSError."""
    (config_dir, settings_dir, covers_dir), _contents, presets, settings, covers = held
    paths = ([path for path, _data in presets] + [plan.path for plan in settings]
             + [path for path, _data in covers])
    if len(paths) != len(set(paths)):
        raise OSError(errno.EINVAL, "a file would be written twice")
    if len(paths) > MAX_ENTRIES:
        raise OSError(errno.EFBIG, "too many files to make a safety copy of")
    needed = (([config_dir] if paths else []) + ([settings_dir] if settings else [])
              + ([covers_dir] if covers else []))
    folders = tuple(config.import_folder(folder) for folder in needed)
    files = tuple((path, config.import_target(path)) for path in paths)
    return files, folders


def _safety_archive(config_dir, files, folders):
    """(bytes of the ZIP file, the dict of its restore.json): each file
    there as it is (files/<its path in config_dir>), read one at a time
    within the limits. Raises OSError."""
    from . import log as session_log
    buffer, total, entries = io.BytesIO(), 0, []
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for path, target in files:
            relative = path.relative_to(config_dir).as_posix()
            entry = {"path": str(path), "relative": relative}
            if target.seen is None:
                entries.append({**entry, "state": "missing"})
                continue
            data = config.read_import_target(target, min(MAX_FILE, MAX_TOTAL - total))
            total += len(data)
            z.writestr("files/" + relative, data)
            entries.append({**entry, "state": "file", "entry": "files/" + relative,
                            "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                            "mode": f"{target.mode:04o}"})
            del data
        manifest = {
            "format": SAFETY_FORMAT, "version": SAFETY_VERSION,
            "made": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "understeer": session_log.version(), "config_dir": str(config_dir),
            "files": entries,
            "folders": [{"path": str(f.path), "state": "missing-folder"}
                        for f in folders if f.seen is None]}
        z.writestr(RESTORE, json.dumps(manifest, indent=2, ensure_ascii=False))
        z.writestr(README, _readme(manifest))
    # bytes, no view on the buffer: io.BytesIO(archive) then needs no copy
    # of it (_check_archive(); CPython shares a bytes object it is given)
    archive = buffer.getvalue()
    del buffer
    if len(archive) > MAX_SAFETY_ARCHIVE:
        raise OSError(errno.EFBIG, "the safety copy would be too large")
    return archive, manifest


def _readme(manifest):
    """README.txt of a safety copy: what it is, that it is private, and
    how to put back by hand what it holds."""
    lines = [
        "Understeer safety copy",
        "======================",
        "",
        f"Made {manifest['made']} by Understeer {manifest['understeer']}, right",
        "before an import, of every file that import was going to write.",
        "Nothing restores or deletes it: keep it as long as you want, then",
        "delete it yourself.",
        "",
        "Private: it holds your settings as they were, also those that stay",
        "on this computer only (e.g. update checks), and your pictures. Don't",
        "share it. It is no export: Understeer can't import it.",
        "",
        "To put back the state before the import, close Understeer, then:",
        "",
    ]
    for entry in manifest["files"]:
        if entry["state"] == "file":
            lines.append(f"- copy {entry['entry']} to {entry['path']}")
        else:
            lines.append(f"- delete {entry['path']} (it wasn't there before)")
    for folder in reversed(manifest["folders"]):
        lines.append(f"- delete the folder {folder['path']} once it is empty "
                     "(it wasn't there before)")
    lines += ["", f"{RESTORE} lists the same, with the size and SHA-256 of each file.", ""]
    return "\n".join(lines)


def _fsync_folder(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _make_log_folder(top):
    """Make the log folder top (0700) and the folders above it that are
    missing (as pathlib's mkdir(parents=True) does), the entry of each
    fsync()ed in the folder it is in, also when made meanwhile by someone
    else. Raises OSError."""
    missing, path = [], top
    while path.parent != path and not os.path.lexists(path):
        missing.append(path)
        path = path.parent
    for folder in reversed(missing):
        try:
            os.mkdir(folder, 0o700 if folder == top else 0o777)
        except FileExistsError:
            pass
        _fsync_folder(folder.parent)


def _check_folder(st, path, private):
    """Raise OSError unless st (os.fstat()) is of a folder of this user,
    if private one closed to others."""
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise OSError(errno.EPERM, "not a folder of this user", str(path))
    if private and stat.S_IMODE(st.st_mode) & 0o077:
        raise OSError(errno.EPERM, "not a private folder of this user (0700)", str(path))


def _safety_folder():
    """(file descriptor, path, ((dev, ino) of the log folder, of it)) of
    the private folder for safety copies, made with 0700 if missing, the
    log folder too (_make_log_folder()); each entry made fsync()ed.
    Refuses (OSError), and never changes, a folder (also the log folder)
    that is a symlink, isn't ours, or (that one) is open to others; nor
    one there instead of the one made, unless it can't be told from it
    (empty, ours, closed to others)."""
    from . import log as session_log
    top = pathlib.Path(session_log.LOG_DIR)
    _make_log_folder(top)
    seen = os.lstat(top)
    _check_folder(seen, top, private=False)
    top_fd = os.open(top, _DIR_FLAGS)
    try:
        st = os.fstat(top_fd)
        _check_folder(st, top, private=False)
        if (st.st_dev, st.st_ino) != (seen.st_dev, seen.st_ino):
            raise OSError(errno.ESTALE, "changed while it was opened", str(top))
        top_identity = (st.st_dev, st.st_ino)
        made = False
        try:
            os.mkdir(SAFETY_FOLDER, 0o700, dir_fd=top_fd)
            made = True
            os.fsync(top_fd)
        except FileExistsError:
            pass
        fd = os.open(SAFETY_FOLDER, _DIR_FLAGS, dir_fd=top_fd)
    finally:
        os.close(top_fd)
    path = top / SAFETY_FOLDER
    try:
        st = os.fstat(fd)
        if made:
            # Changed only if it is as the one made: no other folder chmod()ed
            if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid()
                    or stat.S_IMODE(st.st_mode) & 0o077 or os.listdir(fd)):
                raise OSError(errno.EPERM, "not the folder made", str(path))
            if stat.S_IMODE(st.st_mode) != 0o700:
                os.fchmod(fd, 0o700)    # whatever the umask took away
                st = os.fstat(fd)
        _check_folder(st, path, private=True)
    except BaseException:
        os.close(fd)
        raise
    return fd, path, (top_identity, (st.st_dev, st.st_ino))


def _stamp():
    return time.strftime("%Y%m%d-%H%M%S")


def _publish(archive, manifest):
    """Publish archive in the folder for safety copies under a name of
    its own, never replacing one: written whole to a temporary file of
    its own, fsync()ed, linked to its name, the folder fsync()ed; then
    read back and checked (_check_published()). The temporary file's
    descriptor stays open until then: it tells the file as ours
    (config._is_own_temp()). Returns (path, identity, SHA-256, folder
    identities (_safety_folder())). Raises OSError; once published,
    naming the copy (also as its attribute made), which stays; an error
    closing a file once another error is on its way is logged, not
    raised."""
    digest = hashlib.sha256(archive).hexdigest()
    fd, folder, places = _safety_folder()
    name = None
    try:
        try:
            temp, temp_fd = _new_temp(fd, folder)
            try:
                try:
                    view = memoryview(archive)
                    while view:
                        view = view[os.write(temp_fd, view):]
                    os.fchmod(temp_fd, 0o600)
                    os.fsync(temp_fd)
                    if not config._is_own_temp(fd, temp, temp_fd):
                        raise OSError(errno.ESTALE, "its temporary file was replaced")
                    name = _link_free(fd, temp, folder)
                finally:
                    config._remove_own(fd, temp, temp_fd)
                os.fsync(fd)
                identity = _check_published(fd, name, temp_fd, archive, digest, manifest)
            except BaseException:
                config._close_after_error(temp_fd, temp)
                raise
            os.close(temp_fd)
        except BaseException:
            config._close_after_error(fd, folder)
            raise
        os.close(fd)
    except OSError as e:
        if name is None:
            raise
        failed = OSError(e.errno, f"{folder / name} was made, but then: {e}")
        failed.made = folder / name
        raise failed from e
    return folder / name, identity, digest, places


def _new_temp(fd, folder):
    """(name, file descriptor) of a new temporary file of our own (O_EXCL:
    none there already is opened) in the folder fd."""
    for _ in range(SAFETY_TRIES):
        name = f".understeer-safety-{secrets.token_hex(8)}.part"
        try:
            temp = os.open(name, _NEW_FLAGS, 0o600, dir_fd=fd)
        except FileExistsError:
            continue
        return name, temp
    raise OSError(errno.EEXIST, "no free name for a temporary file", str(folder))


def _link_free(fd, temp, folder):
    """Link temp to the first free name before-import-<time>[-n].zip in
    the folder fd (never replacing anything); returns the name."""
    stamp = _stamp()
    for n in range(1, SAFETY_TRIES + 1):
        name = f"before-import-{stamp}.zip" if n == 1 else f"before-import-{stamp}-{n}.zip"
        try:
            os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        except FileExistsError:
            continue
        return name
    raise OSError(errno.EEXIST, "no free name for the safety copy", str(folder))


def _read_hashed(read, size):
    """(bytes read, SHA-256) of what read(n) gives, in pieces, at most
    size + 1 bytes: more than size is told by size + 1 read."""
    h, n = hashlib.sha256(), 0
    while n <= size:
        chunk = read(min(1 << 16, size + 1 - n))
        if not chunk:
            break
        h.update(chunk)
        n += len(chunk)
    return n, h.hexdigest()


def _check_held(read, size, digest, what):
    """Raise OSError unless read(n) gives size bytes of SHA-256 digest,
    reading at most one byte more."""
    n, got = _read_hashed(read, size)
    if n > size:
        raise OSError(errno.EFBIG, f"is larger than {what}")
    if (n, got) != (size, digest):
        raise OSError(errno.EIO, f"doesn't hold {what}")


def _check_file(f, what):
    """os.fstat() of the file descriptor f; raises OSError unless a
    regular file of this user closed to others."""
    st = os.fstat(f)
    if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
            or stat.S_IMODE(st.st_mode) & 0o077):
        raise OSError(errno.EPERM, f"isn't a private file of this user (0600) as {what}")
    return st


def _check_published(fd, name, temp_fd, archive, digest, manifest):
    """Read the copy name in the folder fd back: still the file written
    (temp_fd: its file descriptor, still open), private, of the size and
    SHA-256 of archive (read in pieces, at most one byte more), unchanged
    while read; then archive, so the file, a ZIP file with exactly its
    entries, its restore.json the manifest and each file in it as noted
    (_check_archive()). Returns its identity. Raises OSError."""
    f = os.open(name, _READ_FLAGS, dir_fd=fd)
    try:
        st = _check_file(f, "written")
        own = os.fstat(temp_fd)
        if (st.st_dev, st.st_ino) != (own.st_dev, own.st_ino):
            raise OSError(errno.ESTALE, "isn't the file written")
        identity = config._target_identity(st)
        _check_held(lambda n: os.read(f, n), len(archive), digest, "what was written")
        if config._target_identity(os.fstat(f)) != identity:
            raise OSError(errno.ESTALE, "changed while it was read back")
    finally:
        os.close(f)
    _check_archive(archive, manifest)
    return identity


def _check_archive(archive, manifest):
    """Raise OSError unless archive (the bytes the copy holds, as read
    back: the bytes object _safety_archive() made, read in place) is a ZIP file with exactly the entries of manifest, its
    restore.json the manifest and each file in it as noted; each read in
    pieces, at most one byte more than noted."""
    files = [e for e in manifest["files"] if e["state"] == "file"]
    written = json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8")
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            if sorted(z.namelist()) != sorted([e["entry"] for e in files] + [RESTORE, README]):
                raise OSError(errno.EIO, "doesn't hold the files noted")
            with z.open(RESTORE) as part:
                if part.read(len(written) + 1) != written:
                    raise OSError(errno.EIO, f"its {RESTORE} isn't the one written")
            for entry in files:
                with z.open(entry["entry"]) as part:
                    _check_held(part.read, entry["size"], entry["sha256"],
                                f"the file noted as {entry['entry']}")
    except _READ_ERRORS as e:
        raise OSError(errno.EIO, f"can't be read as written: {e}") from e


def _copy_unchanged(path, places, identity, size, digest):
    """Raise OSError unless the copy at path is still there as published:
    its folder and the log folder above it the same folders (places:
    their dev, ino), of this user, its folder still private, neither
    reached through a symlink; the same file (identity), private, of
    size and SHA-256 (read in pieces, at most one byte more), unchanged
    while read."""
    top_identity, folder_identity = places
    top = os.open(path.parent.parent, _DIR_FLAGS)
    try:
        st = os.fstat(top)
        _check_folder(st, path.parent.parent, private=False)
        if (st.st_dev, st.st_ino) != top_identity:
            raise OSError(errno.ESTALE, "isn't the folder it was made in",
                          str(path.parent.parent))
        fd = os.open(path.parent.name, _DIR_FLAGS, dir_fd=top)
    finally:
        os.close(top)
    try:
        st = os.fstat(fd)
        _check_folder(st, path.parent, private=True)
        if (st.st_dev, st.st_ino) != folder_identity:
            raise OSError(errno.ESTALE, "isn't the folder it was made in", str(path.parent))
        f = os.open(path.name, _READ_FLAGS, dir_fd=fd)
    finally:
        os.close(fd)
    try:
        if config._target_identity(_check_file(f, "published")) != identity:
            raise OSError(errno.ESTALE, "isn't the file published")
        _check_held(lambda n: os.read(f, n), size, digest, "what was published")
        if config._target_identity(os.fstat(f)) != identity:
            raise OSError(errno.ESTALE, "changed while it was read")
    finally:
        os.close(f)


# The order an import writes the settings files in (after the pictures and
# presets): app.json, the settings of the whole app, last
SETTINGS_WRITE_ORDER = ("slot_names.json", "axes.json", "games.json", "app.json")


def _write_order(settings):
    """Where the settings file of the plan settings is written by an
    import: by SETTINGS_WRITE_ORDER (any other, never planned, after)."""
    name = settings.path.name
    if name in SETTINGS_WRITE_ORDER:
        return SETTINGS_WRITE_ORDER.index(name)
    return len(SETTINGS_WRITE_ORDER)


def import_(found, copy):
    """Add what read() found to this computer, as the plan of copy (its
    safety_copy(), of plan_import(found), neither used yet) has it.
    Right before the first write, first of all: the copy is still there
    unchanged (_copy_unchanged()); then the plan fits (not used yet,
    unchanged since, for found and the folders of this computer now),
    every file and folder it writes is still as copied, and every
    settings file is checked again (config.check_planned(); once more
    right before it is written, config.write_planned()). Then, only as
    planned and in this order whatever the order in the export: the
    folders missing are made, the pictures written, the presets, then
    the settings files in SETTINGS_WRITE_ORDER, app.json last
    (config.write_import_file()); so a games.json written finds its
    pictures and presets, and the settings of the whole app change last.
    The pictures and the presets each in the order of the export. The
    copy and its plan are used by the first call, whatever follows.

    Raises Refused if nothing was changed: CopyUnusable if the copy
    can't be used (none checked), otherwise one naming the copy checked
    (verified). Incomplete once something was changed (part of the
    import may be written; a folder made counts), naming the copy too.
    All OSError. None tells the refusal listener of config: the caller
    tells."""
    sealed = _copies.pop(copy, None) if isinstance(copy, SafetyCopy) else None
    if sealed is None:
        raise CopyUnusable("no safety copy made for this import (safety_copy()), "
                           "or it was used already")
    plan, held_then, path, identity, size, digest, files, folders, places = sealed
    held = _planned.pop(plan, None)     # the plan used now too, as the copy
    try:
        _copy_unchanged(path, places, identity, size, digest)
    except OSError as e:
        raise _error(CopyUnusable, f"the safety copy {path} can't be used: {e}",
                     path=path) from e

    def refused(message):               # from here on: the copy checked
        return _error(Refused, message, verified=path)
    if held is None:
        raise refused("the import wasn't planned (plan_import()), "
                      "or its plan was used already")
    try:
        _fits(plan, found, held)
    except Refused as e:
        raise refused(str(e)) from e
    if held != held_then:
        raise refused("the plan changed since the safety copy was made")
    try:
        changed = ([p for p, target in files if config.import_target(p) != target]
                   + [f.path for f in folders if config.import_folder(f.path) != f])
    except OSError as e:
        raise refused(f"can't be imported: {e}") from e
    if changed:
        raise refused(f"{changed[0]} changed since the safety copy was made")
    # From here on only what was checked: the plan itself may change
    _folders_then, _contents_then, presets, planned, covers = held
    for settings in planned:
        try:
            config.check_planned(settings)
        except config.SettingsFileError as e:
            raise refused(str(e)) from e
    targets, made = dict(files), {}
    begun = False       # whether anything was (or may have been) changed

    def step(write):
        nonlocal begun
        try:
            write()
        except (config.WriteRefused, config.SettingsFileError):
            raise                   # this one changed nothing
        except OSError:
            begun = True            # this one may have
            raise
        begun = True
    try:
        for folder in folders:
            if folder.seen is None:
                step(lambda: made.__setitem__(folder.path, config.make_import_folder(
                    folder, made.get(folder.path.parent))))
        for p, data in covers:
            step(lambda: config.write_import_file(targets[p], data, made.get(p.parent)))
        for p, data in presets:
            step(lambda: config.write_import_file(targets[p], data, made.get(p.parent)))
        for settings in sorted(planned, key=_write_order):
            step(lambda: config.write_planned(settings, targets[settings.path],
                                              made.get(settings.path.parent)))
    except OSError as e:
        if begun:
            raise _error(Incomplete, f"stopped after it began writing: {e}",
                         verified=path) from e
        raise refused(str(e)) from e
    log.info("Imported: %s", summary(found))
