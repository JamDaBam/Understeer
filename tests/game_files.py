"""Games with pictures, in the bin and back, as short calls for the tests.
The app does the same in steps of its own (ui/games_page.py)."""
import errno
import hashlib
import pathlib

from understeer import config, safe_files, trash


def set_game_cover(game, source):
    """Copy the picture at source for game; returns its path. Raises OSError."""
    suffix = pathlib.Path(source).suffix.lower() or ".img"
    name = hashlib.sha1(game["game"].encode()).hexdigest()[:16] + suffix
    path = config.CUSTOM_COVER_DIR / name
    old = config.game_cover_path(game)
    # The old picture goes only once the new one is there
    safe_files.write_file(path, pathlib.Path(source).read_bytes())
    game["cover"] = name
    if old is not None and old != path:
        try:
            old.unlink()
        except OSError:
            pass
    return path


def put_game(game, made=None):
    """Return the published entry ID. Always keep the original cover.

    made, if given, receives the published stat tuples.
    """
    copy = trash.bin_game(game)
    if copy.state is not trash.GameState.COPIED:
        error = copy.error
        if copy.left:
            paths = ", ".join(str(path) for path in copy.left)
            raise OSError(errno.EIO, f"{error}. Copies may remain at {paths}")
        raise error if isinstance(error, OSError) else OSError(
            errno.EINVAL, str(error or "the game could not be put in the bin"))
    if made is not None:
        made.update(copy.made)
    return copy.item_id


def restore_game(item_id, games):
    """Return the game and, when available, publish a new confirmed cover.

    The copy in the bin stays, and no list of games is saved.
    """
    found = trash.read_game(item_id, games)
    if found.cover is not None:
        back = trash.copy_cover_back(found)
        found.game["cover"] = back.path.name
    return found.game
