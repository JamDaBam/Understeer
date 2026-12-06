import json
import pathlib

import pytest

from understeer import config, trash


@pytest.fixture
def home(tmp_path, monkeypatch):
    cfg = tmp_path / ".config" / "Understeer"
    monkeypatch.setattr(config, "CONFIG_DIR", cfg)
    monkeypatch.setattr(config, "APP_SETTINGS_FILE", cfg / "settings" / "app.json")
    monkeypatch.setattr(config, "GAMES_FILE", cfg / "settings" / "games.json")
    monkeypatch.setattr(config, "CUSTOM_COVER_DIR", cfg / "covers")
    return cfg


def test_preset_out_and_back(home):
    path = config.preset_path("Drift")
    config.write_preset(path, "Drift", {"FF": 55}, "BeamNG")
    before = path.read_bytes()
    item = trash.put_preset(path)
    assert not path.exists()
    assert config.list_presets() == []               # the bin is no preset
    [entry] = trash.items()
    assert (entry["id"], entry["kind"], entry["name"], entry["folder"]) == \
        (item, "preset", "Drift", "BeamNG")
    config.delete_folder("BeamNG")
    assert trash.restore_preset(item) == path
    assert path.read_bytes() == before and trash.items() == []
    assert config.list_folders() == ["BeamNG"]       # its folder is back


def test_preset_back_under_a_free_name(home):
    path = config.preset_path("Drift")
    config.write_preset(path, "Drift", {"FF": 55})
    item = trash.put_preset(path)
    config.write_preset(path, "Drift", {"FF": 90})   # a new one meanwhile
    back = trash.restore_preset(item)
    assert back == config.preset_path("Drift (2)")
    assert config.read_preset(back) == ("Drift (2)", {"FF": 55})
    assert config.read_preset(path) == ("Drift", {"FF": 90})


def test_game_out_and_back_with_its_picture(home, tmp_path):
    picture = tmp_path / "pic.png"
    picture.write_bytes(b"png")
    game = {"game": "steam:1", "name": "BeamNG.drive", "preset": "Drift.json",
            "auto": False}
    config.set_game_cover(game, picture)
    cover = config.game_cover_path(game)
    item = trash.put_game(game)
    assert not cover.exists()
    assert [(i["kind"], i["name"]) for i in trash.items()] == [("game", "BeamNG.drive")]
    back = trash.restore_game(item, [])
    assert back == game and cover.read_bytes() == b"png"
    assert trash.items() == []


def test_game_there_already(home):
    game = {"game": "steam:1", "name": "BeamNG.drive", "preset": None, "auto": True}
    item = trash.put_game(game)
    with pytest.raises(trash.Error):
        trash.restore_game(item, [dict(game)])
    assert len(trash.items()) == 1                   # still in the bin


def test_expire_remove_and_empty(home):
    paths = [config.preset_path(n) for n in ("A", "B", "C")]
    for p in paths:
        config.write_preset(p, p.stem, {"FF": 50})
    old, new, other = (trash.put_preset(p) for p in paths)
    data = json.loads((home / "trash" / f"{old}.json").read_text())
    data["deleted"] -= 31 * 86400
    (home / "trash" / f"{old}.json").write_text(json.dumps(data))
    assert trash.expire() == 1
    assert {i["id"] for i in trash.items()} == {new, other}
    trash.remove(new)
    assert [i["id"] for i in trash.items()] == [other]
    trash.empty()
    assert trash.items() == []
    with pytest.raises(trash.Error):
        trash.restore_preset(other)


def test_broken_items_are_skipped(home):
    (home / "trash").mkdir(parents=True)
    (home / "trash" / "x.json").write_text("{nope")
    (home / "trash" / "y.json").write_text(json.dumps({"kind": "other"}))
    assert trash.items() == []


def test_file_that_is_no_utf8_can_be_deleted(home):
    """It holds no preset, but shows up as one and must go like one."""
    path = home / "Latin.json"
    home.mkdir(parents=True)
    path.write_bytes('{"name": "N\xfcrburgring", "values": {"FF": 50}}'.encode("latin-1"))
    item = trash.put_preset(path)
    assert not path.exists()
    assert [entry["id"] for entry in trash.items()] == [item]


# -- games: the bin keeps a game until it is safely somewhere else (JSON-3b.2c.3)
def _files(folder):
    """(name, bytes) of every entry in folder, [] if it isn't there."""
    return sorted((p.name, p.read_bytes()) for p in folder.iterdir()) \
        if folder.is_dir() else []


def _game_with_picture(tmp_path, game_id="steam:1"):
    picture = tmp_path / f"{game_id.replace(':', '-')}.png"
    picture.write_bytes(b"png of " + game_id.encode())
    game = {"game": game_id, "name": "BeamNG.drive", "preset": None, "auto": True}
    config.set_game_cover(game, picture)
    return game, config.game_cover_path(game)


def test_a_game_keeping_its_picture_goes_to_the_bin_with_a_copy(home, tmp_path):
    """keep_cover: the picture stays where it is; the bin holds a copy of
    the same bytes."""
    game, cover = _game_with_picture(tmp_path)
    covers = _files(home / "covers")
    item = trash.put_game(game, keep_cover=True)
    assert _files(home / "covers") == covers
    assert [b for n, b in _files(home / "trash") if n.startswith(f"{item}.cover")] \
        == [cover.read_bytes()]


def test_a_game_the_bin_cant_take_leaves_all_as_it_was(home, tmp_path, monkeypatch):
    """The item can't be written: OSError; the picture where it was, as
    it was; nothing of the item left in the bin."""
    game, _cover = _game_with_picture(tmp_path)
    covers = _files(home / "covers")
    real_write = config.write_new_file

    def full(path, data):
        if path.parent == home / "trash" and path.suffix == ".json":
            raise OSError(28, "test: no space left")
        return real_write(path, data)
    monkeypatch.setattr(config, "write_new_file", full)
    made = {}
    with pytest.raises(OSError):
        trash.put_game(game, made=made)
    assert _files(home / "covers") == covers and _files(home / "trash") == []
    assert made == {}


def test_a_picture_changing_while_copied_stops_putting_a_game_away(
        home, tmp_path, monkeypatch):
    game, _cover = _game_with_picture(tmp_path)
    covers = _files(home / "covers")
    seen = [("before",), ("after",)]
    monkeypatch.setattr(config, "file_seen", lambda _path: seen.pop(0))
    with pytest.raises(OSError):
        trash.put_game(game)
    assert _files(home / "covers") == covers and _files(home / "trash") == []


def test_reading_a_game_in_the_bin_changes_nothing(home, tmp_path):
    """read_game(): the game, its picture's path in the bin; no file
    changes; a game there already is refused."""
    game, cover = _game_with_picture(tmp_path)
    picture = cover.read_bytes()
    item = trash.put_game(game)
    in_bin, covers = _files(home / "trash"), _files(home / "covers")
    found = trash.read_game(item, [])
    assert found.item_id == item and found.game == game
    assert found.cover.read_bytes() == picture
    assert _files(home / "trash") == in_bin and _files(home / "covers") == covers
    with pytest.raises(trash.Error):
        trash.read_game(item, [dict(game)])


def test_a_game_whose_picture_left_the_bin_is_read_without_one(home, tmp_path):
    game, _cover = _game_with_picture(tmp_path)
    item = trash.put_game(game)
    next((home / "trash").glob(f"{item}.cover*")).unlink()
    found = trash.read_game(item, [])
    assert found.cover is None and "cover" not in found.game


def test_a_game_back_with_a_copy_of_its_picture_leaves_the_bin_last(home, tmp_path):
    """The picture copied back under a new name, the bin as it was until
    drop(), which takes the item and its picture out."""
    game, cover = _game_with_picture(tmp_path)
    picture = cover.read_bytes()
    item = trash.put_game(game)
    in_bin = _files(home / "trash")
    found = trash.read_game(item, [])
    path, _seen = config.copy_game_cover(found.game, found.cover)
    assert path.read_bytes() == picture and path.name != game["cover"]
    assert _files(home / "trash") == in_bin
    assert trash.drop(found) is True
    assert _files(home / "trash") == [] and trash.items() == []


def test_an_item_changed_since_it_was_read_isnt_dropped(home, tmp_path):
    game, _cover = _game_with_picture(tmp_path)
    item = trash.put_game(game)
    found = trash.read_game(item, [])
    entry = home / "trash" / f"{item}.json"
    entry.write_text(entry.read_text() + "\n\n")
    in_bin = _files(home / "trash")
    assert trash.drop(found) is False
    assert _files(home / "trash") == in_bin
    assert trash.drop(trash.read_game(item, [])) is True
    assert _files(home / "trash") == []


def test_a_game_put_in_the_bin_is_known_as_made(home, tmp_path):
    """made: the item's file and its copy of the picture as made, the
    same read_game() finds while nothing changed; without a picture only
    the item. Without made: the same id, nothing told."""
    game, _cover = _game_with_picture(tmp_path)
    made = {}
    item = trash.put_game(game, keep_cover=True, made=made)
    [kept] = (home / "trash").glob(f"{item}.cover*")
    assert set(made) == {home / "trash" / f"{item}.json", kept}
    assert trash.read_game(item, []).seen == made
    plain, plain_made = {"game": "steam:2", "name": "Plain", "preset": None,
                         "auto": True}, {}
    other = trash.put_game(plain, made=plain_made)
    assert list(plain_made) == [home / "trash" / f"{other}.json"]
    assert trash.read_game(other, []).seen == plain_made
    assert isinstance(trash.put_game(dict(plain, game="steam:3")), str)


def test_an_item_changed_since_it_was_made_isnt_the_one_made(home, tmp_path):
    """Changed or replaced (the same text, another file) after put_game():
    read_game() reads it as it is now, which isn't what was made."""
    game, _cover = _game_with_picture(tmp_path)
    made = {}
    item = trash.put_game(game, keep_cover=True, made=made)
    entry = home / "trash" / f"{item}.json"
    entry.write_text(entry.read_text() + "\n\n")
    assert trash.read_game(item, []).seen != made
    other_made = {}
    other = trash.put_game(dict(game, game="steam:2"), keep_cover=True,
                           made=other_made)
    entry = home / "trash" / f"{other}.json"
    config.write_file(entry, entry.read_text())
    assert trash.read_game(other, []).seen != other_made


def test_a_picture_copy_changed_since_it_was_made_isnt_the_one_made(home, tmp_path):
    game, _cover = _game_with_picture(tmp_path)
    made = {}
    item = trash.put_game(game, keep_cover=True, made=made)
    [kept] = (home / "trash").glob(f"{item}.cover*")
    kept.write_bytes(b"changed meanwhile")
    found = trash.read_game(item, [])
    assert found.cover == kept and found.seen != made


def test_an_item_that_cant_be_deleted_stays(home, tmp_path, monkeypatch):
    game, _cover = _game_with_picture(tmp_path)
    item = trash.put_game(game)
    found = trash.read_game(item, [])

    def fails(self, *_args, **_kwargs):
        raise PermissionError(13, "test: can't be deleted")
    monkeypatch.setattr(pathlib.Path, "unlink", fails)
    assert trash.drop(found) is False
    assert (home / "trash" / f"{item}.json").is_file()


def test_putting_a_game_back_replaces_no_picture(home, tmp_path):
    """restore_game() with a file where its picture goes: OSError; that
    file and the item in the bin as they were."""
    game, cover = _game_with_picture(tmp_path)
    item = trash.put_game(game)
    cover.write_bytes(b"someone else's")
    in_bin = _files(home / "trash")
    with pytest.raises(OSError):
        trash.restore_game(item, [])
    assert cover.read_bytes() == b"someone else's"
    assert _files(home / "trash") == in_bin
