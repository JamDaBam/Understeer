"""Presets and app settings in ~/.config/Understeer, without depending on GTK.

Every *.json directly in CONFIG_DIR is a preset:
    {"name": "BeamNG Drift", "folder": "BeamNG", "values": {"FF": 55, ...}}
"folder" is optional: presets can be grouped in folders, one level deep.
The folder is only a field in the file, so games keep their presets by
file name and older versions just show all presets without folders.
"""
import errno
import hashlib
import json
import logging
import math
import os
import pathlib
import re
import stat
import tempfile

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
    """Write text or bytes to path completely or not at all; raises OSError.

    The data goes to a .part file first, which then replaces the old file,
    so a crash or a full disk never leaves a half-written file behind.
    """
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    try:
        if isinstance(data, str):
            tmp.write_text(data, encoding="utf-8")
        else:
            tmp.write_bytes(data)
        tmp.replace(path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


def load_json(path, default=None):
    """What the JSON file at path holds (read as UTF-8, as written), or
    default if it is missing or damaged."""
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):       # also JSONDecodeError, UnicodeDecodeError
        return default


def _read_json(path):
    """The dict in the JSON file at path, or {}."""
    data = load_json(path)
    return data if isinstance(data, dict) else {}


def _save_json(path, data, sort_keys=False):
    """Store data as JSON; a failure is logged, the app goes on."""
    try:
        write_file(path, json.dumps(data, indent=2, sort_keys=sort_keys))
    except OSError as e:
        log.warning("Could not save %s: %s", path, e)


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


def load_axis_roles():
    """{axis key: role} as the user assigned them."""
    return {k: v for k, v in _read_json(AXES_FILE).items() if isinstance(v, str)}


def load_roles_before_hidden():
    """{axis key: role} of the hidden axes that had a role before."""
    data = _read_json(AXES_FILE).get(BEFORE_HIDDEN_KEY)
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items()
            if isinstance(k, str) and isinstance(v, str) and v}


def save_axis_roles(roles, before_hidden=None):
    data = dict(roles)
    if before_hidden:
        data[BEFORE_HIDDEN_KEY] = dict(before_hidden)
    _save_json(AXES_FILE, data)


def load_slot_names(model):
    """{slot number: name} the user gave the slots of this wheelbase model."""
    names = _read_json(SLOT_NAMES_FILE).get(model)
    if not isinstance(names, dict):
        return {}
    return {int(k): v.strip() for k, v in names.items()
            if k.isdecimal() and isinstance(v, str) and v.strip()}


def save_slot_name(model, slot, name):
    """Remember a slot name for this model; an empty name removes it."""
    data = _read_json(SLOT_NAMES_FILE)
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
    _save_json(SLOT_NAMES_FILE, data, sort_keys=True)


def get_setting(key, default=None):
    """App setting such as "language" or "layout" from settings/app.json."""
    value = _read_json(APP_SETTINGS_FILE).get(key)
    return default if value is None else value


def get_text(key):
    """An app setting that is text, such as "theme"; None if it is unset
    or something else, e.g. in a file changed by hand."""
    value = get_setting(key)
    return value if isinstance(value, str) else None


def set_setting(key, value):
    """Store an app setting; None removes it."""
    data = _read_json(APP_SETTINGS_FILE)
    if value is None:
        data.pop(key, None)
    else:
        data[key] = value
    _save_json(APP_SETTINGS_FILE, data, sort_keys=True)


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
    """
    data = load_json(GAMES_FILE)
    if not isinstance(data, list):
        return []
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
    return games


def save_games(games):
    _save_json(GAMES_FILE, games)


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


def game_preset_path(game):
    """Path of the preset a game uses, or None if unset or deleted."""
    name = game.get("preset")
    path = CONFIG_DIR / name if name else None
    return path if path is not None and path.is_file() else None


# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------
MAX_FOLDER = 80             # longer folder names are cut
KEEP = object()            # write_preset(): the folder stays


def clean_folder(folder):
    """A folder name as stored: one line of printable characters, or None
    for no folder."""
    if not isinstance(folder, str):
        return None
    return one_line(folder, MAX_FOLDER) or None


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
        text = pathlib.Path(path).read_text(encoding="utf-8")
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
    kept = get_setting("preset_folders", [])
    if not isinstance(kept, list):
        return []
    names, seen = [], set()
    for folder in map(clean_folder, kept):
        if folder is not None and folder.casefold() not in seen:
            seen.add(folder.casefold())
            names.append(folder)
    return names


def _keep_folders(names):
    set_setting("preset_folders", sorted(names, key=str.casefold) or None)


def add_folder(folder, respell=True):
    """Keep folder, also while no preset is in it. Returns its name as
    stored: with respell, an existing folder's spelling. None: no name."""
    folder = existing_folder(folder) if respell else clean_folder(folder)
    if folder is not None:
        kept = _kept_folders()
        if folder.casefold() not in {k.casefold() for k in kept}:
            _keep_folders(kept + [folder])
    return folder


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
    text = path.read_text(encoding="utf-8")
    # Not in the try below: refused before json.loads() is given the text
    if _nested_deeper(text, MAX_PRESET_DEPTH):
        raise ValueError(f"{path.name} is nested too deeply to be a preset")
    try:
        data = json.loads(text)
    except RecursionError:
        raise ValueError(f"{path.name} is nested too deeply to be a preset") from None
    if not isinstance(data, dict) or not isinstance(data.get("values", {}), dict):
        raise ValueError(f"{path.name} holds no preset")
    name = data.get("name")
    return (name if isinstance(name, str) else path.stem), data.get("values", {})


def write_preset(path, name, values, folder=KEEP):
    """Write a preset file; raises OSError. folder: the folder to put it
    in, None for none; left out, a preset written again stays in its
    folder."""
    if folder is KEEP:
        folder = preset_folder(path)
    elif clean_folder(folder):
        add_folder(folder, respell=False)   # kept once the preset leaves
    data = {"name": name}
    folder = clean_folder(folder)
    if folder:
        data["folder"] = folder
    data["values"] = values
    write_file(path, json.dumps(data, indent=2))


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
    (merged_preset()), completely or not at all (write_file()). Returns the
    dict written.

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
        try:
            current = path.read_bytes()
        except FileNotFoundError:
            raise PresetConflict(f"{path.name} is gone") from None
        if current != expected:
            raise PresetConflict(f"{path.name} was changed")
        old = parse_preset(current, path.name)
    else:
        raise TypeError("expected: NEW_PRESET or the bytes the file was read as")
    data = merged_preset(old, name, values, folder)
    # All of the text first: if it can't be made, nothing is written
    text = _preset_text(data, path.name)
    write_file(path, text)
    if folder is not KEEP and clean_folder(folder):
        add_folder(folder, respell=False)   # kept once the preset leaves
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


def set_preset_folder(path, folder):
    """Put a preset into folder (None: into no folder); raises OSError
    or ValueError (bad file)."""
    name, values = read_preset(path)
    write_preset(path, name, values, existing_folder(folder))


def rename_folder(old, new):
    """Give a folder a new name (also another spelling, e.g. "beamng" to
    "BeamNG"), or merge it into another one (new None: the presets leave
    the folder, which is gone then). Returns how many presets moved;
    raises OSError."""
    old, new = clean_folder(old), existing_folder(new, besides=old)
    if old is None:
        return 0
    kept = [k for k in _kept_folders() if k.casefold() != old.casefold()]
    if new is not None and new.casefold() not in {k.casefold() for k in kept}:
        kept.append(new)
    _keep_folders(kept)
    moved = 0
    for name, path, folder in _scan():
        if folder is not None and folder.casefold() == old.casefold() \
                and folder != new:
            _name, values = read_preset(path)
            write_preset(path, name, values, new)
            moved += 1
    return moved


def delete_folder(folder):
    """Remove a folder; its presets stay, without a folder. Returns how
    many presets were in it; raises OSError."""
    return rename_folder(folder, None)


# -- renaming a preset ----------------------------------------------------------
# Its file gets the new name; all it holds besides "name" stays, and so do
# the games that use it (games.json). Nothing is replaced that is there:
# the new file is made beside the old one first and published with a hard
# link, which never replaces anything. Every file is checked again before
# the next step; a change seen stops it there, with the files as they are.
# Not atomic: between a check and the step after it another program can
# still change a file (no compare-and-swap), and one put back with the
# same bytes counts as unchanged. No fsync, no journal.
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
    part_left: games.json.part, if writing games.json failed and left it
        there (it wasn't there before), else None.
    part_unsure: a games.json.part was there before writing games.json
        failed: written over or removed by it, or not; can't be told.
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


def _read_regular(path, follow=True):
    """(stat, bytes) of the regular file at path, read through one file
    descriptor, opened without blocking (a FIFO put there can't hang it);
    follow=False: not through a symlink at path. Raises
    FileNotFoundError if nothing is there, else OSError, also for a
    file that isn't a regular one."""
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
    if not follow:
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags)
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
        if self.games_text is not None:
            problem = self._changed(self.games_raw)                         # V2
            if problem:
                self._compensate()
                raise self._incomplete(problem)
            part = GAMES_FILE.with_name(GAMES_FILE.name + ".part")
            part_before = os.path.lexists(part)
            try:
                write_file(GAMES_FILE, self.games_text)
            except OSError as e:
                # Failing to clean up after it, write_file() raises that
                # error, the first one in its context: told as the cause
                first = e.__context__ if isinstance(e.__context__, OSError) else e
                if first is not e:
                    self.notes.append(f"{part.name} not cleaned up: {e}")
                if part_before:
                    self.part_unsure = True     # not known to be ours
                elif os.path.lexists(part):
                    self.part_left = part
                self._compensate()
                raise self._incomplete(str(first)) from e
            self.games_written = True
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
        own in the same folder, then linked to the new name, which never
        replaces a file there. Raises OSError with nothing left, or
        PresetRenameIncomplete if the temporary file is left."""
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
