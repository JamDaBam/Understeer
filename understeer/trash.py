"""Understeer's own bin for deleted presets and games, without GTK.

Deleting moves a preset or game here instead of removing it, so it can be
put back: right away with Undo, or later from the Trash button on
the Presets or Games page. After
KEEP_DAYS days it is gone for good (expire(), at start).

Each item is a JSON file in CONFIG_DIR/trash: the preset file's text, or
the game with its preset and settings; a picture the user chose for a
game is kept next to it. The folder is below CONFIG_DIR, where only
*.json directly in it count as presets.
"""
import json
import logging
import os
import pathlib
import time

from . import config
from .names import free_name

KEEP_DAYS = 30

log = logging.getLogger("understeer.trash")


class Error(Exception):
    """An item could not be put back; the message can be shown."""


def _folder():
    return config.CONFIG_DIR / "trash"


def _new_id():
    return f"{time.time_ns()}-{os.urandom(3).hex()}"


def _store(item_id, data):
    config.write_file(_folder() / f"{item_id}.json",
                      json.dumps(data, indent=2, ensure_ascii=False))


def put_preset(path):
    """Move the preset file at path into the bin; returns the item's id.
    Raises OSError."""
    path = pathlib.Path(path)
    # A file that is no UTF-8 holds no preset, but must go all the same
    content = path.read_text(encoding="utf-8", errors="replace")
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        data = {}
    data = data if isinstance(data, dict) else {}
    name = data.get("name") if isinstance(data.get("name"), str) else path.stem
    item_id = _new_id()
    _store(item_id, {"kind": "preset", "name": name, "deleted": time.time(),
                     "folder": config.clean_folder(data.get("folder")),
                     "file": path.name, "content": content})
    path.unlink()
    log.info("Preset %s put in the bin", path.name)
    return item_id


def put_game(game, keep_cover=False, made=None):
    """Put a game (a dict of config.load_games()) into the bin, with the
    picture the user chose for it; returns the item's id. The caller
    removes it from its games. The picture is copied into the bin first
    (under the item's own name, replacing nothing), then the item is
    written (a new file, replacing nothing); only then the picture leaves
    its folder, and only if it is still the one copied. keep_cover: it
    stays there, for the caller to delete once the game is gone for sure
    (config.delete_game_cover()). made: a dict, given the item's files as
    made ({path: config.file_seen() of it}, as GameItem.seen holds them),
    to tell later whether read_game() reads them unchanged. Raises
    OSError, with nothing of the item left as far as it can be removed
    (else logged) and the picture where it was."""
    item_id = _new_id()
    entry = {"kind": "game", "name": game.get("name") or game.get("game"),
             "deleted": time.time(), "game": dict(game)}
    cover = config.game_cover_path(game)
    kept = None
    if cover is not None:
        seen = config.file_seen(cover)
        data = cover.read_bytes()
        if config.file_seen(cover) != seen:
            raise OSError(f"{cover.name} changed while it was copied")
        kept = _folder() / f"{item_id}.cover{cover.suffix}"
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept_seen = config.write_new_file(kept, data)
        entry["cover"] = kept.name
    path = _folder() / f"{item_id}.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path_seen = config.write_new_file(path, json.dumps(
            entry, indent=2, ensure_ascii=False).encode("utf-8"))
    except OSError:
        if kept is not None:
            _drop_own(kept, kept_seen)
        raise
    if made is not None:
        made[path] = path_seen
        if kept is not None:
            made[kept] = kept_seen
    if cover is not None and not keep_cover:
        config.delete_game_cover(cover, seen=seen)
    log.info("Game %s put in the bin", game.get("game"))
    return item_id


def _drop_own(path, seen):
    """Delete a file this module just made (seen: config.file_seen() of
    it as made); one that changed since, or is another, stays. Whether it
    is gone; why not is logged."""
    if config.file_seen(path) != seen:
        log.warning("%s left in the bin: it isn't the one made", path.name)
        return False
    try:
        path.unlink()
    except FileNotFoundError:
        return True
    except OSError as e:
        log.warning("Could not delete %s: %s", path, e)
        return False
    return True


def items(kind=None):
    """The items in the bin, newest first, only those of kind if given:
    dicts with "id", "kind" ("preset" or "game"), "name", "deleted" (a
    time.time()) and, for a preset, "folder"."""
    found = []
    for path in _folder().glob("*.json") if _folder().is_dir() else []:
        data = config.load_json(path)
        if not isinstance(data, dict) or data.get("kind") not in ("preset", "game") \
                or kind not in (None, data["kind"]):
            continue
        deleted = data.get("deleted")
        found.append({"id": path.stem, "kind": data["kind"],
                      "name": str(data.get("name") or path.stem),
                      "deleted": deleted if isinstance(deleted, (int, float)) else 0,
                      "folder": config.clean_folder(data.get("folder"))})
    return sorted(found, key=lambda i: i["deleted"], reverse=True)


def _read(item_id):
    path = _folder() / f"{item_id}.json"
    if "/" in item_id or not path.is_file():
        raise Error("not in the bin")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
        raise Error(str(e)) from e
    if not isinstance(data, dict):
        raise Error("not in the bin")
    return data


def restore_preset(item_id):
    """Put a preset back; returns its path. Under another name if one
    with its file name came meanwhile, e.g. "Drift (2)". Raises Error or
    OSError."""
    data = _read(item_id)
    if data.get("kind") != "preset" or not isinstance(data.get("content"), str):
        raise Error("not a preset")
    content, name = data["content"], data.get("name") or "Preset"
    file_name = config._file_name(data.get("file"))
    path = config.CONFIG_DIR / file_name if file_name else config.preset_path(name)
    if path.exists():
        name = free_name(name, lambda n: config.preset_path(n).exists())
        path = config.preset_path(name)
        try:
            stored = json.loads(content)
            stored["name"] = name
            content = json.dumps(stored, indent=2)
        except (json.JSONDecodeError, TypeError):
            pass
    if data.get("folder"):
        config.add_folder(data["folder"], respell=False)
    config.write_file(path, content)
    remove(item_id)
    log.info("Preset %s put back from the bin", path.name)
    return path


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


def restore_game(item_id, games):
    """The game of an item, with its chosen picture back in place, for
    the caller to add to games (its list of games). Raises Error if a game
    with that id is there already, or OSError; a picture there with the
    name of the one in the bin is never replaced (OSError then, all left
    as it was). Takes it out of the bin before the caller can save the
    games: the window uses read_game() and drop() instead."""
    data = _read(item_id)
    game = _game_data(data, games)
    cover = data.get("cover")
    if cover and config._file_name(cover) and config._file_name(game.get("cover")):
        source = _folder() / cover
        if source.is_file():
            config.CUSTOM_COVER_DIR.mkdir(parents=True, exist_ok=True)
            # A link fails if the name is taken: nothing is replaced
            os.link(source, config.CUSTOM_COVER_DIR / game["cover"],
                    follow_symlinks=False)
            source.unlink()
        else:
            game.pop("cover", None)
    else:
        game.pop("cover", None)
    remove(item_id)
    log.info("Game %s put back from the bin", game["game"])
    return game


class GameItem:
    """A game in the bin as read_game() read it: item_id; game, a copy,
    its "cover" left out unless its picture is in the bin; cover, the path
    of that picture in the bin (to copy, it stays there), or None; seen,
    config.file_seen() of the item's files when read, so that drop()
    leaves them alone once they changed."""

    def __init__(self, item_id, game, cover, seen):
        self.item_id, self.game, self.cover, self.seen = item_id, game, cover, seen


def read_game(item_id, games):
    """The game of an item (a GameItem), nothing changed: to put it back,
    the caller copies its picture (config.copy_game_cover()), saves the
    games with it and only then drop()s the item. Raises Error (also if a
    game with its id is in games already or the item changed while it was
    read) or OSError."""
    path = _folder() / f"{item_id}.json"
    seen = {path: config.file_seen(path)}
    data = _read(item_id)
    if config.file_seen(path) != seen[path]:
        raise Error("it changed while it was read")
    game = _game_data(data, games)
    cover = None
    name = config._file_name(data.get("cover"))
    if name and name.startswith(f"{item_id}.cover") \
            and config._file_name(game.get("cover")):
        source = _folder() / name
        if source.is_file() and not source.is_symlink():
            cover = source
            seen[source] = config.file_seen(source)
    if cover is None:
        game.pop("cover", None)
    return GameItem(item_id, game, cover, seen)


def drop(item):
    """Take an item read by read_game() out of the bin for good, once its
    game is back: its picture first, then the item. Nothing is deleted if
    one of them changed (or went) since it was read; whether all is gone,
    why not is logged (what is left stays in the bin, and expires as
    usual)."""
    files = ([item.cover] if item.cover is not None else []) \
        + [_folder() / f"{item.item_id}.json"]
    for path in files:
        if config.file_seen(path) != item.seen[path]:
            log.warning("%s left in the bin: it changed since it was read",
                        path.name)
            return False
    for path in files:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            log.warning("Could not delete %s: %s", path, e)
            return False
    log.info("Game %s taken out of the bin", item.game["game"])
    return True


def remove(item_id):
    """Delete an item for good."""
    for path in _folder().glob(f"{item_id}.*") if _folder().is_dir() else []:
        if path.name == f"{item_id}.json" or path.name.startswith(f"{item_id}.cover"):
            try:
                path.unlink()
            except OSError as e:
                log.warning("Could not delete %s: %s", path, e)


def empty(kind=None):
    """Delete everything in the bin for good, or only what is of kind."""
    for item in items(kind):
        remove(item["id"])


def expire(now=None, days=KEEP_DAYS):
    """Delete items older than days for good; returns how many."""
    now = time.time() if now is None else now
    old = [i for i in items() if now - i["deleted"] > days * 86400]
    for item in old:
        remove(item["id"])
    if old:
        log.info("%d items older than %d days deleted from the bin", len(old), days)
    return len(old)
