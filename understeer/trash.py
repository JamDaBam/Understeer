"""Understeer's own bin for deleted presets and games, without GTK.

Deleting moves a preset or game here instead of removing it, so it can be
put back: right away with Undo, or later from the Trash button on
the Presets or Games page. After
KEEP_DAYS days it is gone for good (expire(), at start).

New preset entries hold original bytes in .preset-trash envelopes. Games
and older preset entries use .json. The bin is below CONFIG_DIR, where
only *.json directly in it count as presets.
"""
import base64
import binascii
import errno
import hashlib
import json
import logging
import os
import pathlib
import time
from enum import Enum, auto
from itertools import chain
from typing import NamedTuple, Optional

from . import config

KEEP_DAYS = 30

log = logging.getLogger("understeer.trash")


class Error(Exception):
    """An item could not be put back; the message can be shown."""


class _Missing(Error):
    """The item no longer exists."""


class _CleanupUnconfirmed(Error):
    """The state after an attempted unlink could not be established."""


class Removal(Enum):
    REMOVED = auto()
    KEPT = auto()
    PARTIAL = auto()


def _folder():
    return config.CONFIG_DIR / "trash"


def _new_id():
    return f"{time.time_ns()}-{os.urandom(3).hex()}"


class DeleteState(Enum):
    FAILED = auto()
    COPIED = auto()
    DELETED = auto()
    UNKNOWN = auto()


class PresetDeletion(NamedTuple):
    path: pathlib.Path
    name: str
    state: DeleteState
    source_kept: Optional[bool]
    publication: Optional[config.PresetPublication] = None
    error: Optional[Exception] = None

    @property
    def entry(self):
        return self.publication.target if self.state is DeleteState.DELETED else None


def _preset_filename(name):
    return (config._file_name(name) is not None and _displayable(name)
            and name.isprintable() and len(name) > 5 and name.endswith(".json"))


def _preset_source(path):
    if path.parent != config.CONFIG_DIR or not _preset_filename(path.name):
        raise Error("unsafe preset file name")
    os.fsencode(path.name)
    return path


def observe_preset(path):
    """Keep the source identity shown in a folder deletion confirmation."""
    path = _preset_source(pathlib.Path(path))
    target = config.import_target(path)
    if target.seen is None:
        raise FileNotFoundError(errno.ENOENT, "preset is missing", str(path))
    return target


def _preset_annotations(data, path):
    try:
        record = config.check_preset(data, path.name)
    except ValueError:
        return path.stem, None
    name = record.get("name")
    if not _displayable(name) or not name or not name.isprintable():
        name = path.stem
    return name, config.clean_folder(record.get("folder"))


def _pack_preset(path, name, folder, data):
    return json.dumps({
        "kind": "preset-bytes", "version": 1, "encoding": "base64",
        "file": path.name, "name": name, "folder": folder, "deleted": time.time(),
        "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
        "payload": base64.b64encode(data).decode("ascii"),
    }, ensure_ascii=False).encode("utf-8")


def _still_here(target, fd):
    try:
        current = config._bound_target(target.path, fd)
    except OSError:
        return None
    if current.seen is None:
        return False
    return True if current == target else None


def _put_preset(path, fd, expected, folder):
    name = path.stem
    publication = source = None
    try:
        source, data = config._read_bound_regular(path, fd)
        if expected is not None and source != expected:
            # Nothing was published or removed: the source just read is kept
            # if it is still the file seen, else it cannot be told.
            present = _still_here(source, fd)
            return PresetDeletion(path, name,
                                  DeleteState.FAILED if present else DeleteState.UNKNOWN,
                                  present if present else None,
                                  error=Error("the preset changed since confirmation"))
        name, stored_folder = _preset_annotations(data, path)
        if folder is not None and (stored_folder is None
                                  or stored_folder.casefold() != folder.casefold()):
            raise Error("the preset folder changed since confirmation")
        envelope = _pack_preset(path, name, stored_folder, data)
        item = _folder() / (_new_id() + config.PRESET_TRASH_SUFFIX)
        publication = config.publish_preset_bytes(item, envelope)
        present = _still_here(source, fd)
        state = publication.state
        if state is not config.PublicationState.CONFIRMED:
            if present and state in (config.PublicationState.UNPUBLISHED,
                                     config.PublicationState.COLLISION):
                outcome = DeleteState.FAILED
            elif (present and state is config.PublicationState.UNFINISHED
                  and _preset_copy_present(publication, envelope)):
                outcome = DeleteState.COPIED
            else:
                outcome = DeleteState.UNKNOWN
            return PresetDeletion(path, name, outcome, present, publication, publication.error)

        config.verify_preset_copy(publication.target, envelope)
        if not _still_here(source, fd):
            raise Error("the preset changed before removal")
        try:
            os.unlink(path.name, dir_fd=fd)
        except OSError as e:
            config.verify_preset_copy(publication.target, envelope)
            present = _still_here(source, fd)
            return PresetDeletion(path, name, DeleteState.COPIED if present else DeleteState.UNKNOWN,
                                  present, publication, e)
        if _still_here(source, fd) is not False:
            raise Error("the preset name could not be verified after removal")
        config.verify_preset_copy(publication.target, envelope)
    except (Error, OSError, ValueError, OverflowError, MemoryError) as e:
        present = _still_here(source, fd) if source is not None else None
        state = (DeleteState.FAILED if publication is None and (expected is None or present)
                 else DeleteState.UNKNOWN)
        return PresetDeletion(path, name, state, present, publication, e)

    log.info("Preset %s put in the bin", path.name)
    return PresetDeletion(path, name, DeleteState.DELETED, False, publication)


def put_preset(path, *, expected=None, folder=None):
    """Put the source's original bytes in the bin before removing its name."""
    path = pathlib.Path(path)
    try:
        _preset_source(path)
        fd = config._open_import_folder(path.parent)
    except (Error, OSError, ValueError, MemoryError) as e:
        state = DeleteState.FAILED if expected is None else DeleteState.UNKNOWN
        return PresetDeletion(path, path.stem, state, None, error=e)
    try:
        return _put_preset(path, fd, expected, folder)
    finally:
        config._close_after_error(fd, path.parent)


class GameState(Enum):
    FAILED = auto()     # envelope definitely not published
    COPIED = auto()     # envelope and required cover confirmed
    UNKNOWN = auto()    # a publication or its readback is uncertain


class CoverError(Error):
    """The first cover observation cannot be used safely."""


class FileObservation(NamedTuple):
    """A bound file (or an observed absence) and its process-local digest."""
    target: config.ImportTarget
    digest: Optional[bytes]

    @classmethod
    def from_bytes(cls, target, data):
        return cls(target, hashlib.sha256(data).digest())

    @property
    def path(self):
        return self.target.path

    def _check(self, target, data):
        if FileObservation.from_bytes(target, data) != self:
            raise OSError(errno.ESTALE, "the observed file changed", str(self.path))

    def verify(self):
        if self.digest is None:
            if config.import_target(self.path) != self.target:
                raise OSError(errno.ESTALE, "the missing file changed", str(self.path))
        else:
            self._check(*config.read_bound_file(self.path))

    def remove(self):
        fd = config._open_import_folder(self.path.parent)
        try:
            self._check(*config._read_bound_regular(self.path, fd))
            os.unlink(self.path.name, dir_fd=fd)
        finally:
            config._close_after_error(fd, self.path.parent)


def _observe_file(path):
    first = config.import_target(path)
    if first.seen is None:
        return FileObservation(first, None), None
    target, data = config.read_bound_file(path)
    if target != first or config.import_target(path) != first:
        raise OSError(errno.ESTALE, "the file changed while it was read", str(path))
    return FileObservation.from_bytes(target, data), data


class GameReference(NamedTuple):
    """The envelope and the cover as observed together."""
    item_id: str
    envelope: FileObservation
    cover: Optional[FileObservation]
    cover_missing: bool

    @property
    def seen(self):
        # The older test-facing APIs also expose the original stat tuples.
        return {f.path: f.target.seen[:4] for f in (self.envelope, self.cover)
                if f is not None and f.digest is not None}

    def verify(self):
        self.envelope.verify()
        if self.cover is not None:
            self.cover.verify()


class PreparedGame(NamedTuple):
    item_id: str
    envelope_bytes: bytes
    original: Optional[FileObservation]
    cover_bytes: Optional[bytes]
    cover_destination: Optional[pathlib.Path]

    def verify_source(self):
        if self.original is not None:
            self.original.verify()


class GameCopy(NamedTuple):
    """A game publication, including every file that may have been made."""
    state: GameState
    item_id: Optional[str] = None
    reference: Optional[GameReference] = None
    original: Optional[FileObservation] = None
    left: tuple = ()
    error: Optional[Exception] = None

    @property
    def made(self):
        return self.reference.seen if self.reference is not None else None

    @property
    def cover(self):
        return (self.original.path if self.original is not None
                and self.original.digest is not None else None)

    def verify(self):
        if self.state is not GameState.COPIED:
            raise OSError(errno.EINVAL, "no confirmed copy in the bin")
        self.reference.verify()

    def original_unchanged(self):
        try:
            if self.original is not None:
                self.original.verify()
        except OSError:
            return False
        return True


def check_game(game):
    """Check the fields a games list or its trash envelope must preserve."""
    if (not isinstance(game, dict) or not _game_is_removable(game)):
        raise Error("the game's data is incomplete or can't be stored")
    return dict(game)


def _read_cover(game):
    name = game.get("cover")
    if name is None:
        return None, None
    path = pathlib.Path(config.CUSTOM_COVER_DIR) / name
    try:
        return _observe_file(path)
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.EINVAL):
            raise CoverError(f"the picture {name} is a link or no regular file; "
                             "the game was kept") from e
        raise CoverError(f"the picture {name} changed or could not be read: {e}") from e


def _free_item_id(reserved=()):
    """Check the namespaces of both formats, including dangling links."""
    for _ in range(20):
        item_id = _new_id()
        if item_id in reserved:
            continue
        try:
            names = os.listdir(_folder())
        except FileNotFoundError:
            return item_id
        if not any(name.startswith(item_id + ".") for name in names):
            return item_id
    raise Error("no free name in the bin")


def _game_envelope(item_id, game, cover):
    entry = {"kind": "game", "name": game["name"],
             "deleted": time.time(), "game": game}
    if cover is not None:
        entry["cover"] = cover.name
    try:
        raw = json.dumps(entry, indent=2, ensure_ascii=False,
                         allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, OverflowError, RecursionError) as e:
        raise Error(f"the game can't be stored: {e}") from e
    _parse_legacy(item_id, raw)
    return raw


def prepare_game(game, reserved=()):
    """Read and serialize everything needed for a game publication."""
    stored = check_game(game)
    original, data = _read_cover(stored)
    item_id = _free_item_id(reserved) if reserved else _free_item_id()
    destination = (_folder() / f"{item_id}.cover{original.path.suffix}"
                   if data is not None else None)
    if destination is not None and config._game_publication_folder(destination) is None:
        raise CoverError("the picture name is not supported in the trash")
    if config._game_publication_folder(_folder() / f"{item_id}.json") is None:
        raise Error("the trash entry name is invalid")
    return PreparedGame(item_id, _game_envelope(item_id, stored, destination),
                        original, data, destination)


def publish_game(plan):
    """Publish a prepared pair. Preserve every published or uncertain copy."""
    covered = []
    cover = None
    for path, data in ((plan.cover_destination, plan.cover_bytes),
                       (_folder() / f"{plan.item_id}.json", plan.envelope_bytes)):
        if path is None:
            continue
        try:
            plan.verify_source()
        except (OSError, MemoryError) as e:
            return GameCopy(GameState.FAILED, plan.item_id, left=tuple(covered), error=e)
        publication = config.publish_game_bytes(path, data)
        if publication.state is not config.PublicationState.CONFIRMED:
            known = publication.state in (config.PublicationState.UNPUBLISHED,
                                          config.PublicationState.COLLISION)
            return GameCopy(GameState.FAILED if known else GameState.UNKNOWN,
                            plan.item_id, left=tuple(covered if known else [*covered, path]),
                            error=publication.error)
        covered.append(path)
        observed = FileObservation.from_bytes(publication.target, data)
        if path == plan.cover_destination:
            cover = observed
    reference = GameReference(plan.item_id, observed, cover,
                              plan.original is not None and cover is None)
    copy = GameCopy(GameState.COPIED, plan.item_id, reference, plan.original)
    try:
        copy.verify()
        plan.verify_source()
    except (OSError, MemoryError) as e:
        return copy._replace(state=GameState.UNKNOWN, error=e,
                             left=tuple(covered))
    return copy


def bin_game(game):
    """Prepare and publish one game without touching any original."""
    try:
        plan = prepare_game(game)
    except (Error, OSError, ValueError, TypeError, OverflowError,
            RecursionError, MemoryError) as e:
        return GameCopy(GameState.FAILED, error=e)
    return publish_game(plan)


def put_game(game, keep_cover=False, made=None):
    """Return the published entry ID. Always keep the original cover.

    The legacy caller supplies no verified games-list change, even when
    keep_cover is False. made, if given, receives the published stat tuples.
    """
    copy = bin_game(game)
    if copy.state is not GameState.COPIED:
        error = copy.error
        if copy.left:
            paths = ", ".join(str(path) for path in copy.left)
            raise OSError(errno.EIO, f"{error}. Copies may remain at {paths}")
        raise error if isinstance(error, OSError) else OSError(
            errno.EINVAL, str(error or "the game could not be put in the bin"))
    if made is not None:
        made.update(copy.made)
    return copy.item_id


def _entries(kind):
    folder = _folder()
    if not folder.is_dir():
        return
    paths = folder.glob("*.json")
    if kind != "game":
        paths = chain(paths, folder.glob("*" + config.PRESET_TRASH_SUFFIX))
    for path in paths:
        item_id = path.name[:-len(path.suffix)] if path.suffix else ""
        try:
            if path.suffix == config.PRESET_TRASH_SUFFIX:
                data, reference = _read_new(path)
                seen = reference.seen[:4]
            else:
                data, seen, reference = _read(item_id, identify=True)
            if kind is None or data["kind"] == kind:
                yield item_id, path, data, seen, reference
        except (_Missing, FileNotFoundError):
            continue
        except (Error, OSError, ValueError, RecursionError, MemoryError) as e:
            log.warning("Ignoring unusable trash entry %s: %s", path.name, e)


def _preset_payload(data, path):
    if path.suffix == config.PRESET_TRASH_SUFFIX:
        return data["payload"]
    try:
        return data["content"].encode("utf-8")
    except UnicodeEncodeError as e:
        raise Error("the preset text cannot be written as UTF-8") from e


def _item(item_id, path, data, seen, reference):
    files = {path: seen}
    if data["kind"] == "preset":
        # An intact envelope can be the only copy of a damaged preset.
        try:
            config.check_preset(_preset_payload(data, path), path.name)
        except (Error, ValueError, MemoryError):
            files = None
    elif reference is None or reference.cover_missing:
        files = None
    else:
        files = reference.seen
    item = {"id": item_id, "kind": data["kind"],
            "name": data.get("name") or item_id,
            "deleted": data["deleted"],
            "folder": config.clean_folder(data.get("folder")),
            "files": files}
    if reference is not None:
        item["reference"] = reference
    return item


def items(kind=None):
    """The items in the bin, newest first, only those of kind if given:
    dicts with "id", "kind" ("preset" or "game"), "name", "deleted" (a
    time.time()) and, for a preset, "folder". "files" holds the observed
    files eligible for permanent removal, or None. Changes nothing."""
    found = [_item(*entry) for entry in _entries(kind)]
    return sorted(found, key=lambda i: i["deleted"], reverse=True)


def _valid_date(value):
    # Keep one day inside the supported years (1 to 9999) for local time.
    return (type(value) in (int, float)
            and -62135596800 + 86400 <= value < 253402300800 - 86400)


def _displayable(text):
    if not isinstance(text, str) or "\0" in text:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _valid_envelope(item_id, data):
    name = data.get("name", "")
    if not _valid_date(data.get("deleted")) or not isinstance(name, str) \
            or not _displayable(name or item_id):
        return False
    if data.get("kind") == "preset":
        if "file" in data:
            name = config._file_name(data["file"])
            if name is None or not _displayable(name) or not name.endswith(".json"):
                return False
        folder = data.get("folder")
        return isinstance(data.get("content"), str) and (folder is None or _displayable(folder))
    game = data.get("game")
    if data.get("kind") != "game" or not isinstance(game, dict) \
            or not isinstance(game.get("game"), str):
        return False
    if "cover" not in data:
        return True
    name = config._file_name(game.get("cover"))
    if name is None or not _displayable(name):
        return False
    return data["cover"] == f"{item_id}.cover{pathlib.Path(name).suffix}"


def _game_is_removable(game):
    if (not _displayable(game.get("game")) or not game["game"]
            or not _displayable(game.get("name")) or not game["name"]
            or type(game.get("auto")) is not bool or "preset" not in game):
        return False
    for name in (game["preset"], game.get("cover")):
        if name is not None and (not _displayable(name) or config._file_name(name) is None):
            return False
    sgdb = game.get("steamgriddb")
    return sgdb is None or (type(sgdb) is int and sgdb > 0)


def _identity(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def _parse_legacy(item_id, raw):
    data, why = config._settings_parse(raw)
    if why is not None:
        raise Error(why)
    if not _valid_envelope(item_id, data):
        raise Error("invalid trash entry")
    return data


def _unique_pairs(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise Error("duplicate trash envelope key")
        data[key] = value
    return data


def _parse_preset_bytes(raw):
    text = raw.decode("utf-8")
    if config._nested_deeper(text, config.MAX_SETTINGS_DEPTH):
        raise Error("the trash envelope is nested too deeply")
    data = json.loads(text, object_pairs_hook=_unique_pairs)
    keys = {"kind", "version", "encoding", "file", "name", "folder",
            "deleted", "size", "sha256", "payload"}
    if (not isinstance(data, dict) or data.keys() != keys
            or data["kind"] != "preset-bytes"
            or type(data["version"]) is not int or data["version"] != 1
            or data["encoding"] != "base64"
            or not _preset_filename(data["file"])
            or not _displayable(data["name"]) or not data["name"].isprintable()
            or (data["folder"] is not None
                and (not _displayable(data["folder"]) or not data["folder"].isprintable()))
            or not _valid_date(data["deleted"])
            or type(data["size"]) is not int or data["size"] < 0
            or not isinstance(data["sha256"], str)
            or not isinstance(data["payload"], str)):
        raise Error("invalid preset trash envelope")
    encoded = data["payload"].encode("ascii")
    try:
        payload = base64.b64decode(encoded, validate=True)
    except binascii.Error as e:
        raise Error("invalid base64 in preset trash envelope") from e
    if (base64.b64encode(payload) != encoded or len(payload) != data["size"]
            or hashlib.sha256(payload).hexdigest() != data["sha256"]):
        raise Error("preset trash payload does not match its envelope")
    data["kind"], data["payload"] = "preset", payload
    return data


def _open_preset_entry(path):
    if (path.parent != _folder() or path.suffix not in (".json", config.PRESET_TRASH_SUFFIX)
            or not _displayable(path.name) or config._file_name(path.stem) is None):
        raise Error("invalid preset trash reference")
    return os.open(path.parent, config._DIR_FLAGS)


def _read_new(path):
    fd = _open_preset_entry(path)
    try:
        reference, raw = config._read_bound_regular(path, fd)
        return _parse_preset_bytes(raw), reference
    finally:
        os.close(fd)


def _read(item_id, *, identify=False):
    if config._file_name(item_id) is None:
        raise Error("not in the bin")
    path = _folder() / f"{item_id}.json"
    try:
        st, raw = config._read_regular(path, follow=False)
    except FileNotFoundError as e:
        raise _Missing("not in the bin") from e
    except (OSError, UnicodeEncodeError) as e:
        raise Error(str(e)) from e
    seen = _identity(st)
    if config.file_seen(path) != seen:
        raise Error("it changed while it was read")
    data = _parse_legacy(item_id, raw)
    if not identify:
        return data, seen
    reference = None
    if data["kind"] == "preset":
        fd = _open_preset_entry(path)
        try:
            reference = config._bound_target(path, fd)
            if reference.seen != config._target_identity(st):
                raise Error("it changed while it was read")
        finally:
            os.close(fd)
    elif data["kind"] == "game":
        try:
            target, current = config.read_bound_file(path)
            if target.seen != config._target_identity(st) or current != raw:
                raise Error("it changed while it was read")
            reference, _cover_bytes = _game_reference(item_id, data, target, raw)
        except (Error, OSError, MemoryError) as e:
            log.warning("Game %s is not safe to restore or remove: %s", item_id, e)
    return data, seen, reference


class RestoreFolder(Enum):
    SKIPPED = auto()
    KEPT = auto()
    FAILED = auto()


class PresetRestore(NamedTuple):
    entry: Optional[pathlib.Path]
    publication: Optional[config.PresetPublication] = None
    folder: RestoreFolder = RestoreFolder.SKIPPED
    cleanup: Optional[Removal] = None
    entry_kept: Optional[bool] = None
    target_kept: Optional[bool] = None
    error: Optional[Exception] = None

    @property
    def restored(self):
        return self.cleanup is Removal.REMOVED and self.error is None

    @property
    def path(self):
        return self.publication.path if self.publication is not None else None


def _check_preset_entry(reference, fd):
    if config._bound_target(reference.path, fd) != reference:
        raise Error("the trash entry changed since it was selected")


def _remove_observed_preset(reference, fd):
    _check_preset_entry(reference, fd)
    try:
        os.unlink(reference.path.name, dir_fd=fd)
    except OSError as e:
        if _still_here(reference, fd) is True:
            raise
        raise _CleanupUnconfirmed("the trash entry removal could not be verified") from e
    if _still_here(reference, fd) is not False:
        raise _CleanupUnconfirmed("the trash entry removal could not be verified")


def _legacy_selection(item_id):
    if config._file_name(item_id) is None:
        raise Error("not in the bin")
    other = _folder() / (item_id + config.PRESET_TRASH_SUFFIX)
    try:
        other.lstat()
    except FileNotFoundError:
        return _read(item_id, identify=True)
    raise Error("select a concrete trash entry")


def _restore_names(filename):
    if not _preset_filename(filename):
        raise Error("unsafe preset file name")
    size = os.pathconf(config.CONFIG_DIR, "PC_NAME_MAX")
    stem = filename[:-5]
    for number in range(1, 101):
        suffix = ".json" if number == 1 else f" ({number}).json"
        limit = size - len(os.fsencode(suffix)) if size >= 0 else len(os.fsencode(stem))
        prefix = stem[:max(0, limit)]
        while len(os.fsencode(prefix)) > limit and prefix:
            prefix = prefix[:-1]
        if not prefix:
            raise Error("the preset file name cannot fit")
        yield config.CONFIG_DIR / (prefix + suffix)


def _preset_copy_present(publication, data):
    if publication is None or publication.target is None:
        return None
    try:
        config.verify_preset_copy(publication.target, data)
    except (OSError, MemoryError):
        return None
    return True


def _restore_preset(reference, fd):
    publication = data = None
    folder_result = RestoreFolder.SKIPPED
    cleanup = None
    path = reference.path
    try:
        current, raw = config._read_bound_regular(path, fd)
        if current != reference:
            raise Error("the trash entry changed since it was selected")
        record = (_parse_preset_bytes(raw) if path.suffix == config.PRESET_TRASH_SUFFIX
                  else _parse_legacy(path.stem, raw))
        if record["kind"] != "preset":
            raise Error("not a preset")
        data = _preset_payload(record, path)
        filename = record.get("file") or config.preset_path(record.get("name") or "Preset").name
        for destination in _restore_names(filename):
            _check_preset_entry(reference, fd)
            publication = config.publish_preset_bytes(destination, data)
            if publication.state is not config.PublicationState.COLLISION:
                break
        if publication.state is not config.PublicationState.CONFIRMED:
            return PresetRestore(path, publication, entry_kept=_still_here(reference, fd),
                                 target_kept=_preset_copy_present(publication, data),
                                 error=publication.error)
        folder = config.clean_folder(record.get("folder"))
        if folder is not None:
            folder_result = RestoreFolder.FAILED
            config.add_folder(folder, respell=False, strict=True)
            folder_result = RestoreFolder.KEPT
        config.verify_preset_copy(publication.target, data)
        cleanup = Removal.KEPT
        _remove_observed_preset(reference, fd)
    except (Error, OSError, ValueError, RecursionError, MemoryError) as e:
        entry_kept = _still_here(reference, fd)
        if cleanup is Removal.KEPT and entry_kept is not True:
            cleanup = Removal.PARTIAL
        return PresetRestore(path, publication, folder_result, cleanup,
                             entry_kept, _preset_copy_present(publication, data), e)
    log.info("Preset %s put back from the bin", publication.path.name)
    return PresetRestore(path, publication, folder_result, Removal.REMOVED, False, True)


def restore_preset(reference):
    """Restore a concrete observed entry. Bare IDs resolve only legacy entries."""
    path = None
    try:
        if isinstance(reference, str):
            path = _folder() / f"{reference}.json"
            _data, _seen, reference = _legacy_selection(reference)
        if not isinstance(reference, config.ImportTarget) or reference.seen is None:
            raise Error("not a preset trash reference")
        path = reference.path
        fd = _open_preset_entry(path)
    except (Error, OSError, ValueError, MemoryError) as e:
        return PresetRestore(path, error=e)
    try:
        return _restore_preset(reference, fd)
    finally:
        config._close_after_error(fd, path.parent)


def _game_data(data, games):
    """The game (a copy) of an item's data; raises Error if it holds
    none or a game with its id is in games (a list of games) already."""
    game = data.get("game")
    if data.get("kind") != "game" or not isinstance(game, dict) \
            or not isinstance(game.get("game"), str):
        raise Error("not a game")
    if any(g.get("game") == game["game"] for g in games):
        raise Error("the game is there already")
    return dict(game)


def _restorable_game(game):
    """The game of an item as the games hold one (a new dict of the fields
    config.read_games() gives), checked; Error if one is missing or of
    the wrong kind. Unknown keys are not carried over."""
    if not _game_is_removable(game) or not game["name"]:
        raise Error("the stored game is incomplete")
    stored = {"game": game["game"], "name": game["name"],
              "preset": game["preset"], "auto": game["auto"]}
    cover = game.get("cover")
    if cover is not None:
        if config._file_name(cover) is None or not _displayable(cover):
            raise Error("the name of the stored picture is invalid")
        stored["cover"] = cover
    sgdb = game.get("steamgriddb")
    if sgdb is not None:
        if type(sgdb) is not int or sgdb <= 0:
            raise Error("the stored SteamGridDB id is invalid")
        stored["steamgriddb"] = sgdb
    return stored


def restore_game(item_id, games):
    """Return the game and, when available, publish a new confirmed cover.

    The caller owns persistence. The trash stays because this interface
    cannot confirm the caller's saved games list.
    """
    found = read_game(item_id, games)
    if found.cover_missing:
        log.warning("Game %s put back without its picture: it was missing "
                    "in the bin", found.game["game"])
    if found.cover is not None:
        back = copy_cover_back(found)
        found.game["cover"] = back.path.name
    return found.game


class GameItem(NamedTuple):
    game: dict
    reference: GameReference
    cover_bytes: Optional[bytes]

    @property
    def item_id(self):
        return self.reference.item_id

    @property
    def seen(self):
        return self.reference.seen

    @property
    def cover(self):
        return self.reference.cover.path if self.cover_bytes is not None else None

    @property
    def cover_missing(self):
        return self.reference.cover_missing


def _game_reference(item_id, data, target, raw):
    _restorable_game(data["game"])
    envelope = FileObservation.from_bytes(target, raw)
    cover, cover_bytes = None, None
    if "cover" in data:
        cover, cover_bytes = _observe_file(_folder() / data["cover"])
        if cover.target.folder != target.folder:
            raise Error("the trash folder changed while the picture was read")
    envelope.verify()
    missing = data["game"].get("cover") is not None and cover_bytes is None
    return GameReference(item_id, envelope, cover, missing), cover_bytes


def read_game(selection, games):
    """Read a game, optionally requiring exactly the previously observed pair."""
    expected = selection if isinstance(selection, GameReference) else None
    item_id = expected.item_id if expected is not None else selection
    if config._file_name(item_id) is None:
        raise Error("no usable game selection in the trash")
    path = _folder() / f"{item_id}.json"
    try:
        target, raw = config.read_bound_file(path)
        if expected is not None and FileObservation.from_bytes(target, raw) != expected.envelope:
            raise Error("the observed trash entry or its picture changed")
        data = _parse_legacy(item_id, raw)
        game = _restorable_game(_game_data(data, games))
        reference, cover_bytes = _game_reference(item_id, data, target, raw)
    except OSError as e:
        raise Error(f"the entry or its picture could not be read: {e}") from e
    if expected is not None and reference != expected:
        raise Error("the observed trash entry or its picture changed")
    if cover_bytes is None:
        game.pop("cover", None)
    return GameItem(game, reference, cover_bytes)


class CoverUnconfirmed(OSError):
    """The published cover may exist despite a failed confirmation."""

    def __init__(self, message, path):
        super().__init__(errno.EIO, message, str(path))
        self.path = path


class CoverBack(NamedTuple):
    path: pathlib.Path
    target: config.ImportTarget
    data: bytes

    def verify(self):
        config.verify_preset_copy(self.target, self.data)

    @property
    def seen(self):
        return self.target.seen[:4]


def cover_restore_destination(found):
    if found.cover is None:
        return None
    suffix = pathlib.Path(found.game["cover"]).suffix
    return config.game_cover_destination(found.game, suffix)


def copy_cover_back(found, destination=None):
    """Publish the bytes from the concrete cover observation."""
    if found.cover is None:
        raise Error("the game has no picture in the bin")
    try:
        found.reference.verify()
    except OSError as e:
        raise Error("the entry or its picture changed since it was read") from e
    if destination is None:
        suffix = pathlib.Path(found.game["cover"]).suffix
        pub = config.publish_game_cover(found.game, suffix, found.cover_bytes)
    else:
        pub = config.publish_game_bytes(destination, found.cover_bytes)
    if pub.state is config.PublicationState.CONFIRMED:
        return CoverBack(pub.path, pub.target, found.cover_bytes)
    if pub.state in (config.PublicationState.UNPUBLISHED,
                     config.PublicationState.COLLISION):
        raise pub.error or OSError(errno.EIO, "the picture was not copied",
                                   str(pub.path))
    raise CoverUnconfirmed("the copy of the picture could not be confirmed", pub.path)


def _remove_game_reference(reference):
    """Leave every observed file alone on a failed precheck."""
    try:
        reference.verify()
    except (OSError, MemoryError) as e:
        log.warning("Game %s left in the bin: %s", reference.item_id, e)
        return Removal.KEPT
    result = Removal.KEPT
    try:
        if reference.cover is not None and reference.cover.digest is not None:
            reference.cover.remove()
            result = Removal.PARTIAL
        reference.envelope.remove()
    except (OSError, MemoryError) as e:
        log.warning("Could not finish removing game %s: %s", reference.item_id, e)
        return result
    return Removal.REMOVED


def drop_item(item):
    """Remove only the bound pair after the caller confirmed restoration."""
    return _remove_game_reference(item.reference)


def drop(item):
    """Whether both cleanup steps completed."""
    return drop_item(item) is Removal.REMOVED


def remove(item_id, *, selected=None):
    """Permanently remove the concrete selection, or an unambiguous legacy ID."""
    try:
        if selected is None:
            data, seen, reference = _legacy_selection(item_id)
            selected = _item(item_id, _folder() / f"{item_id}.json", data, seen, reference)
        if selected["id"] != item_id or not selected["files"]:
            raise Error("no usable selection")
        if selected["kind"] == "preset":
            reference = selected.get("reference")
            if reference is None or reference.path.stem != item_id:
                raise Error("no matching preset reference")
            fd = _open_preset_entry(reference.path)
            try:
                _remove_observed_preset(reference, fd)
            finally:
                config._close_after_error(fd, reference.path.parent)
            return Removal.REMOVED
    except _CleanupUnconfirmed as e:
        log.warning("Trash entry %s: %s", item_id, e)
        return Removal.PARTIAL
    except (Error, OSError, ValueError, MemoryError) as e:
        log.warning("Trash entry %s not removed: %s", item_id, e)
        return Removal.KEPT
    reference = selected.get("reference")
    if not isinstance(reference, GameReference) or reference.item_id != item_id:
        return Removal.KEPT
    return _remove_game_reference(reference)


def empty(kind=None, *, selected=None):
    """Remove selected items, or list them now. Return counts by outcome."""
    counts = dict.fromkeys(Removal, 0)
    for item in items(kind) if selected is None else selected:
        if kind is None or item["kind"] == kind:
            counts[remove(item["id"], selected=item)] += 1
    return counts


def expire(now=None, days=KEEP_DAYS):
    """Delete items older than days for good; returns how many."""
    now = time.time() if now is None else now
    old = [i for i in items() if i["files"] is not None
           and now - i["deleted"] > days * 86400]
    removed = empty(selected=old)[Removal.REMOVED]
    if removed:
        log.info("%d items older than %d days deleted from the bin", removed, days)
    return removed
