import base64
import errno
import hashlib
import json
import os
import pathlib
import stat

import pytest

from game_files import put_game, restore_game, set_game_cover
from understeer import config, safe_files, trash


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
    deleted = trash.put_preset(path)
    assert deleted.state is trash.DeleteState.DELETED and not path.exists()
    assert config.list_presets() == []               # the bin is no preset
    [entry] = trash.items()
    assert (entry["reference"], entry["kind"], entry["name"], entry["folder"]) == \
        (deleted.entry, "preset", "Drift", "BeamNG")
    config.delete_folder("BeamNG")
    restored = trash.restore_preset(entry["reference"])
    assert restored.restored and restored.path == path
    assert path.read_bytes() == before and trash.items() == []
    assert config.list_folders() == ["BeamNG"]       # its folder is back


def test_preset_back_under_a_free_name(home):
    path = config.preset_path("Drift")
    config.write_preset(path, "Drift", {"FF": 55})
    before = path.read_bytes()
    item = trash.put_preset(path)
    config.write_preset(path, "Drift", {"FF": 90})   # a new one meanwhile
    occupied = path.read_bytes()
    back = trash.restore_preset(item.entry)
    assert back.restored and back.path == config.preset_path("Drift (2)")
    assert back.path.read_bytes() == before and path.read_bytes() == occupied
    assert config.read_preset(back.path) == ("Drift", {"FF": 55})
    assert config.read_preset(path) == ("Drift", {"FF": 90})


def test_game_out_and_back_with_its_picture(home, tmp_path):
    picture = tmp_path / "pic.png"
    picture.write_bytes(b"png")
    game = {"game": "steam:1", "name": "BeamNG.drive", "preset": "Drift.json",
            "auto": False}
    set_game_cover(game, picture)
    cover = config.game_cover_path(game)
    item = put_game(game)
    original = cover.read_bytes(), config.import_target(cover)
    assert original[0] == b"png"
    assert [(i["kind"], i["name"]) for i in trash.items()] == [("game", "BeamNG.drive")]
    held = _files(home / "trash")
    back = restore_game(item, [])
    restored = config.game_cover_path(back)
    assert back == dict(game, cover=restored.name)
    assert restored != cover and restored.read_bytes() == original[0]
    assert not restored.samefile(cover)
    assert (cover.read_bytes(), config.import_target(cover)) == original
    assert _files(home / "trash") == held


def test_game_there_already(home):
    game = {"game": "steam:1", "name": "BeamNG.drive", "preset": None, "auto": True}
    item = put_game(game)
    with pytest.raises(trash.Error):
        restore_game(item, [dict(game)])
    assert len(trash.items()) == 1                   # still in the bin


def test_expire_remove_and_empty(home):
    paths = [config.preset_path(n) for n in ("A", "B", "C")]
    for p in paths:
        config.write_preset(p, p.stem, {"FF": 50})
    old, new, other = (trash.put_preset(p).entry for p in paths)
    data = json.loads(old.path.read_text())
    data["deleted"] -= 31 * 86400
    old.path.write_text(json.dumps(data))
    assert trash.expire() == 1
    assert {i["reference"] for i in trash.items()} == {new, other}
    selected = next(i for i in trash.items() if i["reference"] == new)
    assert trash.remove(selected["id"], selected=selected) is trash.Removal.REMOVED
    assert [i["reference"] for i in trash.items()] == [other]
    trash.empty()
    assert trash.items() == []
    assert not trash.restore_preset(other).restored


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
    before = path.read_bytes()
    deleted = trash.put_preset(path)
    assert deleted.state is trash.DeleteState.DELETED and not path.exists()
    assert [(entry["reference"], entry["name"]) for entry in trash.items()] == [
        (deleted.entry, "Latin")]
    assert trash.restore_preset(deleted.entry).restored
    assert path.read_bytes() == before


# -- games: the bin keeps a game until it is safely somewhere else (JSON-3b.2c.3)
def _files(folder):
    """(name, bytes) of every entry in folder, [] if it isn't there."""
    return sorted((p.name, p.read_bytes()) for p in folder.iterdir()) \
        if folder.is_dir() else []


def _game_with_picture(tmp_path, game_id="steam:1"):
    picture = tmp_path / f"{game_id.replace(':', '-')}.png"
    picture.write_bytes(b"png of " + game_id.encode())
    game = {"game": game_id, "name": "BeamNG.drive", "preset": None, "auto": True}
    set_game_cover(game, picture)
    return game, config.game_cover_path(game)


def test_a_game_keeping_its_picture_goes_to_the_bin_with_a_copy(home, tmp_path):
    """The picture stays where it is; the bin holds a copy of
    the same bytes."""
    game, cover = _game_with_picture(tmp_path)
    covers = _files(home / "covers")
    item = put_game(game)
    assert _files(home / "covers") == covers
    assert [b for n, b in _files(home / "trash") if n.startswith(f"{item}.cover")] \
        == [cover.read_bytes()]


def test_a_game_the_bin_cant_take_keeps_the_published_picture(home, tmp_path, monkeypatch):
    game, cover = _game_with_picture(tmp_path)
    original = cover.read_bytes(), config.import_target(cover)
    real_publish = config.publish_game_bytes

    def full(path, data):
        if path.parent == home / "trash" and path.suffix == ".json":
            return config.PresetPublication(
                path, config.PublicationState.UNPUBLISHED, None,
                OSError(28, "test: no space left"))
        return real_publish(path, data)

    made = {}
    with monkeypatch.context() as m:
        m.setattr(config, "publish_game_bytes", full)
        m.setattr(trash, "_new_id", lambda: "orphan")
        with pytest.raises(OSError, match="orphan.cover.png"):
            put_game(game, made=made)
    assert made == {}
    assert (cover.read_bytes(), config.import_target(cover)) == original
    assert _files(home / "trash") == [("orphan.cover.png", original[0])]


def test_a_picture_changing_while_copied_stops_putting_a_game_away(
        home, tmp_path, monkeypatch):
    """The picture is read once, through its identity; if it is another
    file by the time the read is done, nothing is made and nothing of the
    picture is touched (it is what it became)."""
    game, cover = _game_with_picture(tmp_path)
    real_read = config.read_bound_file

    def read_then_change(path):
        result = real_read(path)
        pathlib.Path(path).write_bytes(b"changed meanwhile")
        return result
    monkeypatch.setattr(config, "read_bound_file", read_then_change)
    with pytest.raises(OSError):
        put_game(game)
    assert cover.read_bytes() == b"changed meanwhile"
    assert _files(home / "trash") == []


def test_reading_a_game_in_the_bin_changes_nothing(home, tmp_path):
    """read_game(): the game, its picture's path in the bin; no file
    changes; a game there already is refused."""
    game, cover = _game_with_picture(tmp_path)
    picture = cover.read_bytes()
    item = put_game(game)
    in_bin, covers = _files(home / "trash"), _files(home / "covers")
    found = trash.read_game(item, [])
    assert found.item_id == item and found.game == game
    assert found.cover.read_bytes() == picture
    assert _files(home / "trash") == in_bin and _files(home / "covers") == covers
    with pytest.raises(trash.Error):
        trash.read_game(item, [dict(game)])


def test_a_game_whose_picture_left_the_bin_is_read_without_one(home, tmp_path):
    game, _cover = _game_with_picture(tmp_path)
    item = put_game(game)
    next((home / "trash").glob(f"{item}.cover*")).unlink()
    found = trash.read_game(item, [])
    assert found.cover is None and "cover" not in found.game


def test_a_game_back_with_a_copy_of_its_picture_leaves_the_bin_last(home, tmp_path):
    """The picture copied back under a new name, the bin as it was until
    drop(), which takes the item and its picture out."""
    game, cover = _game_with_picture(tmp_path)
    picture = cover.read_bytes()
    item = put_game(game)
    in_bin = _files(home / "trash")
    found = trash.read_game(item, [])
    path, _seen = config.copy_game_cover(found.game, found.cover)
    assert path.read_bytes() == picture and path.name != game["cover"]
    assert _files(home / "trash") == in_bin
    assert trash.drop(found) is True
    assert _files(home / "trash") == [] and trash.items() == []


def test_an_item_changed_since_it_was_read_isnt_dropped(home, tmp_path):
    game, _cover = _game_with_picture(tmp_path)
    item = put_game(game)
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
    item = put_game(game, made=made)
    [kept] = (home / "trash").glob(f"{item}.cover*")
    assert set(made) == {home / "trash" / f"{item}.json", kept}
    assert trash.read_game(item, []).seen == made
    plain, plain_made = {"game": "steam:2", "name": "Plain", "preset": None,
                         "auto": True}, {}
    other = put_game(plain, made=plain_made)
    assert list(plain_made) == [home / "trash" / f"{other}.json"]
    assert trash.read_game(other, []).seen == plain_made
    assert isinstance(put_game(dict(plain, game="steam:3")), str)


def test_an_item_changed_since_it_was_made_isnt_the_one_made(home, tmp_path):
    """Changed or replaced (the same text, another file) after put_game():
    read_game() reads it as it is now, which isn't what was made."""
    game, _cover = _game_with_picture(tmp_path)
    made = {}
    item = put_game(game, made=made)
    entry = home / "trash" / f"{item}.json"
    entry.write_text(entry.read_text() + "\n\n")
    assert trash.read_game(item, []).seen != made
    other_made = {}
    other = put_game(dict(game, game="steam:2"),
                           made=other_made)
    entry = home / "trash" / f"{other}.json"
    safe_files.write_file(entry, entry.read_text())
    assert trash.read_game(other, []).seen != other_made


def test_a_picture_copy_changed_since_it_was_made_isnt_the_one_made(home, tmp_path):
    game, _cover = _game_with_picture(tmp_path)
    made = {}
    item = put_game(game, made=made)
    [kept] = (home / "trash").glob(f"{item}.cover*")
    kept.write_bytes(b"changed meanwhile")
    found = trash.read_game(item, [])
    assert found.cover == kept and found.seen != made


def test_an_item_that_cant_be_deleted_stays(home, tmp_path, monkeypatch):
    game, _cover = _game_with_picture(tmp_path)
    item = put_game(game)
    found = trash.read_game(item, [])

    def fails(name, *, dir_fd=None):
        assert dir_fd is not None
        raise PermissionError(13, "test: can't be deleted")

    with monkeypatch.context() as m:
        m.setattr(os, "unlink", fails)
        assert trash.drop(found) is False
    assert (home / "trash" / f"{item}.json").is_file()


def test_putting_a_game_back_replaces_no_picture(home, tmp_path, monkeypatch):
    game, cover = _game_with_picture(tmp_path)
    item = put_game(game)
    target = config.game_cover_destination(game, ".png")
    target.write_bytes(b"someone else's")
    foreign = target.read_bytes(), config.import_target(target)
    in_bin, covers = _files(home / "trash"), _files(home / "covers")
    with monkeypatch.context() as m:
        m.setattr(config, "game_cover_destination", lambda *_args: target)
        with pytest.raises(FileExistsError):
            restore_game(item, [])
    assert (target.read_bytes(), config.import_target(target)) == foreign
    assert cover.read_bytes() == b"png of steam:1"
    assert _files(home / "trash") == in_bin and _files(home / "covers") == covers


def _preset_entry(home, item_id, **fields):
    path = home / "trash" / f"{item_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"kind": "preset", "deleted": 100, "content": '{"values": {}}'}
    data.update(fields)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize("raw", [
    pytest.param(b"\xff", id="not-utf8"),
    pytest.param(b"", id="empty"),
    pytest.param(b"{broken", id="syntax"),
    pytest.param(b"[]", id="root-list"),
    pytest.param(b'{"kind":"preset","deleted":100,"content":[]}', id="content-list"),
    pytest.param(b'{"kind":"preset","deleted":100,"content":"{}","name":4}', id="name-number"),
    pytest.param(b'{"kind":"preset","deleted":100,"content":"{}","file":"a.txt"}', id="file-type"),
    pytest.param(b'{"kind":"game","deleted":100,"game":{}}', id="game-id-missing"),
])
def test_unusable_envelopes_do_not_block_neighbours(home, raw):
    good = _preset_entry(home, "good")
    bad = home / "trash" / "bad.json"
    bad.write_bytes(raw)
    held = safe_files.file_seen(bad)
    assert [item["id"] for item in trash.items()] == ["good"]
    refused = trash.restore_preset("bad")
    assert not refused.restored and isinstance(refused.error, trash.Error)
    assert trash.remove("bad") is trash.Removal.KEPT
    counts = trash.empty("preset")
    assert counts == {trash.Removal.REMOVED: 1, trash.Removal.KEPT: 0,
                      trash.Removal.PARTIAL: 0}
    assert not good.exists()
    assert _files(bad.parent) == [(bad.name, raw)] and safe_files.file_seen(bad) == held


def test_missing_and_unreadable_entries_are_skipped(home, monkeypatch):
    good = _preset_entry(home, "good")
    missing = _preset_entry(home, "missing")
    denied = _preset_entry(home, "denied")
    before = _files(good.parent)
    read = safe_files.read_regular

    def read_at_selection(path, *, follow):
        assert follow is False
        if path == missing:
            raise FileNotFoundError("fixture disappeared")
        if path == denied:
            raise PermissionError("fixture unreadable")
        return read(path, follow=follow)

    with monkeypatch.context() as m:
        m.setattr(safe_files, "read_regular", read_at_selection)
        assert [item["id"] for item in trash.items()] == ["good"]
        missing_result = trash.restore_preset("missing")
        denied_result = trash.restore_preset("denied")
        assert not missing_result.restored and "not in the bin" in str(missing_result.error)
        assert not denied_result.restored and "fixture unreadable" in str(denied_result.error)
    assert _files(good.parent) == before


def test_trash_reads_neither_link_nor_fifo(home, monkeypatch):
    good = _preset_entry(home, "good")
    target = home / "outside.json"
    target.write_bytes(good.read_bytes())
    link = good.parent / "link.json"
    link.symlink_to(target)
    fifo = good.parent / "fifo.json"
    os.mkfifo(fifo)
    before = {path: safe_files.file_seen(path) for path in (good, target, link, fifo)}
    target_bytes = target.read_bytes()
    real_open, real_read = os.open, os.read

    def checked_open(path, flags, *args, **kwargs):
        if path in (link, fifo):
            assert flags & os.O_NONBLOCK and flags & os.O_NOFOLLOW
        return real_open(path, flags, *args, **kwargs)

    def regular_read(fd, size):
        st = os.fstat(fd)
        assert stat.S_ISREG(st.st_mode)
        assert (st.st_dev, st.st_ino) != before[target][:2]
        return real_read(fd, size)

    with monkeypatch.context() as m:
        m.setattr(os, "open", checked_open)
        m.setattr(os, "read", regular_read)
        assert [item["id"] for item in trash.items()] == ["good"]
        for item_id in ("link", "fifo"):
            refused = trash.restore_preset(item_id)
            assert not refused.restored and isinstance(refused.error, trash.Error)
    assert {path: safe_files.file_seen(path) for path in before} == before
    assert target.read_bytes() == target_bytes and link.readlink() == target
    assert set(good.parent.iterdir()) == {good, link, fifo}


@pytest.mark.parametrize("error", [RecursionError, ValueError], ids=["recursion", "value"])
def test_trash_parser_errors_are_local(home, monkeypatch, error):
    good = _preset_entry(home, "good")
    bad = _preset_entry(home, "bad", name="bad")
    before = _files(good.parent)
    loads = json.loads
    rejected = bad.read_text(encoding="utf-8")
    calls = []

    def fail_one(text):
        if text == rejected:
            calls.append(text)
            raise error("synthetic parser failure")
        return loads(text)

    with monkeypatch.context() as m:
        m.setattr(json, "loads", fail_one)
        assert [item["id"] for item in trash.items()] == ["good"]
        refused = trash.restore_preset("bad")
        assert not refused.restored and isinstance(refused.error, trash.Error)
    assert calls == [rejected, rejected]
    assert _files(good.parent) == before


def test_trash_depth_is_checked_before_both_parses(home, monkeypatch):
    content = '[' * (config.MAX_PRESET_DEPTH + 1) + '0' + ']' * (config.MAX_PRESET_DEPTH + 1)
    deep = _preset_entry(home, "deep", name="Deep", file="Deep.json", content=content)
    outer = '[' * (config.MAX_SETTINGS_DEPTH + 1) + '0' + ']' * (config.MAX_SETTINGS_DEPTH + 1)
    bad = deep.parent / "outer.json"
    bad.write_text(outer, encoding="utf-8")
    occupied = home / "Deep.json"
    occupied.write_bytes(b'{"values":{"FF":1}}')
    original = occupied.read_bytes()
    loads = json.loads

    def check_depth(text):
        assert text not in (content, outer), "overdeep input reached json.loads"
        return loads(text)

    with monkeypatch.context() as m:
        m.setattr(json, "loads", check_depth)
        [selected] = trash.items()
        assert selected["id"] == "deep"
        assert trash.remove("deep", selected=selected) is trash.Removal.KEPT
        refused = trash.restore_preset("outer")
        assert not refused.restored and "nested too deeply" in str(refused.error)
        restored = trash.restore_preset(selected["reference"])
    assert restored.restored and restored.path == home / "Deep (2).json"
    assert restored.path.read_bytes() == content.encode()
    assert occupied.read_bytes() == original
    assert _files(bad.parent) == [(bad.name, outer.encode())]


def test_unencodable_preset_text_leaves_the_entry_and_settings_alone(home):
    bad = _preset_entry(home, "unencodable", folder="New", content="\ud800")
    before = bad.read_bytes(), safe_files.file_seen(bad)
    refused = trash.restore_preset("unencodable")
    assert not refused.restored and "cannot be written as UTF-8" in str(refused.error)
    assert not config.preset_path("Preset").exists()
    assert not config.APP_SETTINGS_FILE.exists()
    assert (bad.read_bytes(), safe_files.file_seen(bad)) == before
    assert set(bad.parent.iterdir()) == {bad}


@pytest.mark.parametrize("deleted", [
    pytest.param(None, id="missing"),
    pytest.param(True, id="bool"),
    pytest.param("100", id="string"),
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("-inf"), id="negative-infinity"),
    pytest.param(float("inf"), id="positive-infinity"),
    pytest.param(10**300, id="too-large"),
    pytest.param(-10**300, id="too-small"),
])
def test_invalid_dates_never_make_entries_eligible(home, deleted):
    bad = _preset_entry(home, "bad", deleted=deleted)
    if deleted is None:
        data = json.loads(bad.read_bytes())
        data.pop("deleted")
        bad.write_text(json.dumps(data), encoding="utf-8")
    before, held = bad.read_bytes(), safe_files.file_seen(bad)
    assert trash.expire(now=100 + 31 * 86400) == 0
    assert trash.empty()[trash.Removal.REMOVED] == 0
    assert trash.remove("bad") is trash.Removal.KEPT
    assert _files(bad.parent) == [(bad.name, before)] and safe_files.file_seen(bad) == held


def test_retention_uses_a_strict_age_boundary_and_keeps_damaged_presets(home):
    cutoff = 100
    old = _preset_entry(home, "old", deleted=cutoff - 1)
    boundary = _preset_entry(home, "boundary", deleted=cutoff)
    recent = _preset_entry(home, "recent", deleted=cutoff + 1)
    damaged = _preset_entry(home, "damaged", deleted=1, content="{broken")
    untouched = {p: (p.read_bytes(), safe_files.file_seen(p)) for p in (boundary, recent, damaged)}
    assert trash.expire(now=cutoff + trash.KEEP_DAYS * 86400) == 1
    assert not old.exists()
    assert {p: (p.read_bytes(), safe_files.file_seen(p)) for p in untouched} == untouched
    assert trash.empty()[trash.Removal.KEPT] == 1
    assert _files(damaged.parent) == [(damaged.name, untouched[damaged][0])]
    assert safe_files.file_seen(damaged) == untouched[damaged][1]


@pytest.mark.parametrize("operation", ["remove", "empty", "expire"])
def test_replaced_entry_is_never_unlinked(home, monkeypatch, operation):
    entry = _preset_entry(home, "item")
    other = entry.parent / "unrelated.cover.png"
    other.write_bytes(b"not part of any item")
    selected = trash.items()
    replacement = entry.parent / "replacement"
    replacement.write_bytes(entry.read_bytes())
    replacement.replace(entry)
    assert safe_files.file_seen(entry) != selected[0]["files"][entry]
    before = {p: (p.read_bytes(), safe_files.file_seen(p)) for p in (entry, other)}
    if operation == "remove":
        assert trash.remove("item", selected=selected[0]) is trash.Removal.KEPT
    elif operation == "empty":
        assert trash.empty(selected=selected)[trash.Removal.KEPT] == 1
    else:
        with monkeypatch.context() as m:
            m.setattr(trash, "items", lambda: selected)
            assert trash.expire(now=100 + 31 * 86400) == 0
    assert {p: (p.read_bytes(), safe_files.file_seen(p)) for p in before} == before
    assert set(entry.parent.iterdir()) == set(before)


def test_only_the_referenced_cover_can_be_removed(home, tmp_path):
    game, _cover = _game_with_picture(tmp_path)
    item_id = put_game(game)
    [item] = trash.items()
    cover = next(path for path in item["files"] if path.suffix != ".json")
    other = cover.with_name(f"{item_id}.cover.other.png")
    other.write_bytes(b"same prefix, unrelated")
    before = safe_files.file_seen(other)
    assert trash.remove(item_id, selected=item) is trash.Removal.REMOVED
    assert _files(cover.parent) == [(other.name, b"same prefix, unrelated")]
    assert safe_files.file_seen(other) == before


def test_inconsistent_cover_reference_cannot_authorize_removal(home, tmp_path):
    game, _cover = _game_with_picture(tmp_path)
    item_id = put_game(game)
    entry = home / "trash" / f"{item_id}.json"
    other = entry.with_name(f"{item_id}.cover.other")
    other.write_bytes(b"not the picture recorded for the game")
    data = json.loads(entry.read_bytes())
    data["cover"] = other.name
    entry.write_text(json.dumps(data), encoding="utf-8")
    before = _files(entry.parent)
    identities = {p: safe_files.file_seen(p) for p in entry.parent.iterdir()}
    assert trash.items() == []
    assert trash.remove(item_id) is trash.Removal.KEPT
    assert trash.expire(now=data["deleted"] + 31 * 86400) == 0
    assert _files(entry.parent) == before
    assert {p: safe_files.file_seen(p) for p in entry.parent.iterdir()} == identities


def test_incomplete_game_is_excluded_from_permanent_cleanup(home):
    entry = _preset_entry(home, "incomplete", kind="game", game={"game": "steam:1"})
    before = entry.read_bytes(), safe_files.file_seen(entry)
    [item] = trash.items()
    assert item["id"] == "incomplete"
    assert trash.expire(now=100 + 31 * 86400) == 0
    assert trash.empty()[trash.Removal.KEPT] == 1
    assert trash.remove("incomplete", selected=item) is trash.Removal.KEPT
    assert (entry.read_bytes(), safe_files.file_seen(entry)) == before
    assert set(entry.parent.iterdir()) == {entry}


@pytest.mark.parametrize("change", ["replacement", "symlink"])
def test_changed_cover_keeps_the_entry_and_the_new_file(home, tmp_path, change):
    game, _cover = _game_with_picture(tmp_path)
    item_id = put_game(game)
    [item] = trash.items()
    entry = home / "trash" / f"{item_id}.json"
    [cover] = [path for path in item["files"] if path != entry]
    target = tmp_path / "other-picture.png"
    target.write_bytes(b"other picture")
    newer = cover.with_name("newer.png")
    if change == "symlink":
        newer.symlink_to(target)
    else:
        newer.write_bytes(b"new picture")
    newer.replace(cover)
    paths = (entry, cover, target)
    before = {p: (p.read_bytes(), safe_files.file_seen(p)) for p in paths}
    assert trash.remove(item_id, selected=item) is trash.Removal.KEPT
    if change == "symlink":
        assert trash.remove(item_id) is trash.Removal.KEPT
        assert cover.readlink() == target
    assert {p: (p.read_bytes(), safe_files.file_seen(p)) for p in paths} == before
    assert set(entry.parent.iterdir()) == {entry, cover}


def test_empty_counts_only_completed_removals(home, tmp_path, monkeypatch):
    game, _cover = _game_with_picture(tmp_path)
    item_id = put_game(game)
    partial = home / "trash" / f"{item_id}.json"
    [cover] = list(partial.parent.glob(f"{item_id}.cover*"))
    kept = _preset_entry(home, "kept")
    removed = _preset_entry(home, "removed")
    before = {p: (p.read_bytes(), safe_files.file_seen(p)) for p in (partial, kept)}
    real_unlink = os.unlink

    def fail_entries(path, *, dir_fd=None):
        target = pathlib.Path(path) if dir_fd is None else kept.parent / path
        if target in before:
            if dir_fd is not None:
                assert os.path.samestat(os.fstat(dir_fd), kept.parent.stat())
            raise PermissionError("synthetic refusal")
        return real_unlink(path, dir_fd=dir_fd)

    with monkeypatch.context() as m:
        m.setattr(os, "unlink", fail_entries)
        assert trash.empty() == dict.fromkeys(trash.Removal, 1)
    assert not cover.exists() and not removed.exists()
    assert {p: (p.read_bytes(), safe_files.file_seen(p)) for p in before} == before
    assert set(partial.parent.iterdir()) == set(before)


def test_drop_checks_entry_again_after_unlinking_the_cover(home, tmp_path, monkeypatch):
    game, _cover = _game_with_picture(tmp_path)
    item_id = put_game(game)
    found = trash.read_game(item_id, [])
    entry = home / "trash" / f"{item_id}.json"
    replacement = entry.with_name("replacement")
    replacement.write_bytes(entry.read_bytes() + b"\n")
    before = replacement.read_bytes(), safe_files.file_seen(replacement)
    real_unlink = os.unlink

    def replace_after_cover(name, *, dir_fd=None):
        real_unlink(name, dir_fd=dir_fd)
        if dir_fd is not None and name == found.cover.name:
            replacement.replace(entry)

    with monkeypatch.context() as m:
        m.setattr(os, "unlink", replace_after_cover)
        assert trash.drop(found) is False
    assert (entry.read_bytes(), safe_files.file_seen(entry)) == before
    assert set(entry.parent.iterdir()) == {entry}


@pytest.mark.parametrize("occupied", [False, True], ids=["original", "alternate"])
@pytest.mark.parametrize("raw", [
    pytest.param(b'{"name":"\xff"}', id="invalid-utf8"),
    pytest.param(b'\xef\xbb\xbf{"name":"BOM"}', id="bom"),
    pytest.param(b'{\r\n "name" : "Windows"\r\n}\r\n', id="crlf"),
    pytest.param(b'{\r "name" : "Mac"\r}\r', id="cr"),
    pytest.param(b"", id="empty"),
    pytest.param(b'{"name":', id="damaged"),
    pytest.param(b"[" * (config.MAX_PRESET_DEPTH + 1) + b"0"
                 + b"]" * (config.MAX_PRESET_DEPTH + 1), id="overdeep"),
    pytest.param(b'{"name":"first", "extra":[1,2], "name":"same", "x":2}', id="duplicate-unknown"),
    pytest.param(b'{"name":"One","folder":"A \\u200b B"}', id="display-folder"),
])
def test_new_preset_round_trip_exact_bytes(home, monkeypatch, raw, occupied):
    home.mkdir(parents=True)
    source = home / "Original.json"
    source.write_bytes(raw)
    loads = json.loads
    too_deep = raw.startswith(b"[[")
    forbidden = raw.decode("ascii") if too_deep else None

    def checked_loads(text, *args, **kwargs):
        assert forbidden is None or text not in (raw, forbidden)
        return loads(text, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(json, "loads", checked_loads)
        deleted = trash.put_preset(source)
        assert deleted.state is trash.DeleteState.DELETED and not source.exists()
        assert deleted.entry.path.suffix == ".preset-trash"
        assert set(deleted.entry.path.parent.iterdir()) == {deleted.entry.path}
        envelope = loads(deleted.entry.path.read_bytes())
        assert (envelope["kind"], envelope["version"], envelope["encoding"]) == (
            "preset-bytes", 1, "base64")
        assert envelope["file"] == source.name and envelope["size"] == len(raw)
        assert envelope["sha256"] == hashlib.sha256(raw).hexdigest()
        assert envelope["payload"] == base64.b64encode(raw).decode("ascii")
        assert "content" not in envelope
        [item] = trash.items("preset")
        assert item["reference"] == deleted.entry
        if occupied:
            source.write_bytes(b'{"name":"Occupant"}\n')
            before = config.import_target(source)
        result = trash.restore_preset(item["reference"])

    target = home / ("Original (2).json" if occupied else "Original.json")
    assert result.restored and result.path == target and target.read_bytes() == raw
    assert not deleted.entry.path.exists()
    if occupied:
        assert source.read_bytes() == b'{"name":"Occupant"}\n'
        assert config.import_target(source) == before


@pytest.mark.parametrize("fault", [
    "duplicate", "alphabet", "noncanonical", "length", "hash", "content", "version",
    "encoding", "bool-version", "bool-size", "filename", "folder", "envelope-depth",
])
def test_unusable_byte_envelope_stays(home, monkeypatch, fault):
    path = home / "trash" / "entry.preset-trash"
    path.parent.mkdir(parents=True)
    envelope = {
        "kind": "preset-bytes", "version": 1, "encoding": "base64",
        "file": "A.json", "name": "A", "folder": None, "deleted": 100,
        "size": 2, "sha256": hashlib.sha256(b"{}").hexdigest(), "payload": "e30=",
    }
    faults = {
        "alphabet": ("payload", "e3*="), "noncanonical": ("payload", "e31="),
        "length": ("size", 3), "hash": ("sha256", "0" * 64), "content": ("content", "{}"),
        "version": ("version", 2), "encoding": ("encoding", "unknown"),
        "bool-version": ("version", True), "bool-size": ("size", False),
        "filename": ("file", "../A.json"), "folder": ("folder", []),
    }
    if fault in faults:
        key, value = faults[fault]
        envelope[key] = value
    text = json.dumps(envelope)
    if fault == "duplicate":
        text = '{"size": 2, ' + text[1:]
    elif fault == "envelope-depth":
        text = "[" * (config.MAX_SETTINGS_DEPTH + 1) + text + "]" * (config.MAX_SETTINGS_DEPTH + 1)
    raw = text.encode("ascii")
    path.write_bytes(raw)
    reference = config.import_target(path)
    loads = json.loads

    def checked_loads(value, *args, **kwargs):
        assert fault != "envelope-depth" or value not in (text, raw)
        return loads(value, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(json, "loads", checked_loads)
        assert not trash.items()
        assert trash.empty()[trash.Removal.REMOVED] == 0
        assert trash.expire(now=100 + 31 * 86400) == 0
        restored = trash.restore_preset(reference)
    assert not restored.restored and restored.publication is None
    assert set(home.iterdir()) == {path.parent}
    assert _files(path.parent) == [(path.name, raw)] and config.import_target(path) == reference


@pytest.mark.parametrize("action", ["restore-new", "restore-legacy", "remove", "empty", "expire"])
def test_format_collision_binds_concrete_selection(home, monkeypatch, action):
    legacy = _preset_entry(home, "same", file="Legacy.json",
                           content='{\r\n"x":2\r\n}', payload="unknown legacy field")
    source = home / "New.json"
    source.write_bytes(b'{"x":1}')
    with monkeypatch.context() as m:
        m.setattr(trash, "_new_id", lambda: "same")
        deleted = trash.put_preset(source)
    assert deleted.state is trash.DeleteState.DELETED
    current = deleted.entry.path
    refs = {item["reference"].path: item for item in trash.items("preset")}
    assert set(refs) == {legacy, current} and {i["id"] for i in refs.values()} == {"same"}
    # The file selection of main before BETA5-4, beta.4, and v2.3.3.
    assert list(current.parent.glob("*.json")) == [legacy]
    assert trash.remove("same") is trash.Removal.KEPT
    assert not trash.restore_preset("same").restored
    if action == "restore-legacy":
        held, changed = current, legacy
        result = trash.restore_preset(refs[legacy]["reference"])
        assert result.restored and result.path.read_bytes() == b'{\r\n"x":2\r\n}'
    else:
        held, changed = legacy, current
        if action == "restore-new":
            result = trash.restore_preset(refs[current]["reference"])
            assert result.restored and result.path.read_bytes() == b'{"x":1}'
        elif action == "remove":
            assert trash.remove("same", selected=refs[current]) is trash.Removal.REMOVED
        elif action == "empty":
            assert trash.empty(selected=[refs[current]])[trash.Removal.REMOVED] == 1
        else:
            assert trash.expire(now=31 * 86400 + 100) == 1
            held, changed = current, legacy
    assert config.import_target(held) == refs[held]["reference"]
    assert not changed.exists()
    assert set(legacy.parent.iterdir()) == {held}


def test_damaged_payloads_in_both_formats_are_kept(home):
    legacy = _preset_entry(home, "old", content="{bad")
    source = home / "New.json"
    source.write_bytes(b"\xff")
    removed = trash.put_preset(source)
    new = removed.entry.path
    before = {path: (path.read_bytes(), config.import_target(path)) for path in (legacy, new)}
    assert trash.expire(now=new.stat().st_mtime + 31 * 86400) == 0
    assert trash.empty()[trash.Removal.KEPT] == 2
    assert {path: (path.read_bytes(), config.import_target(path)) for path in before} == before


@pytest.mark.parametrize("fault", [
    "collision", "serialize", "sync", "unlink", "replaced-source", "replaced-entry",
])
def test_delete_reconciles_copy_and_observed_source(home, monkeypatch, fault):
    home.mkdir(parents=True)
    source = home / "A.json"
    original = b'{"name":"A","values":{}}'
    source.write_bytes(original)
    expected = trash.observe_preset(source)
    entry = home / "trash" / "held.preset-trash"
    if fault == "collision":
        entry.parent.mkdir()
        entry.write_bytes(b"foreign")
        foreign = config.import_target(entry)

    def refuse_pack(*_args):
        raise MemoryError("synthetic serialization failure")

    sync, unlink, publish = os.fsync, os.unlink, config.publish_preset_bytes

    def sync_fault(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.EIO, "synthetic directory sync failure")
        return sync(fd)

    def unlink_fault(name, *, dir_fd=None):
        if name == source.name and dir_fd is not None:
            assert os.path.samestat(os.fstat(dir_fd), home.stat())
            raise PermissionError("synthetic source unlink failure")
        return unlink(name, dir_fd=dir_fd)

    def replace_observed_file(path, data):
        result = publish(path, data)
        changed = source if fault == "replaced-source" else entry
        replacement = changed.with_suffix(".replacement")
        replacement.write_bytes(b'{"name":"new"}')
        replacement.replace(changed)
        assert config.import_target(changed).seen is not None
        return result

    with monkeypatch.context() as m:
        m.setattr(trash, "_new_id", lambda: "held")
        if fault == "serialize":
            m.setattr(trash, "_pack_preset", refuse_pack)
        elif fault == "sync":
            m.setattr(os, "fsync", sync_fault)
        elif fault == "unlink":
            m.setattr(os, "unlink", unlink_fault)
        elif fault in ("replaced-source", "replaced-entry"):
            m.setattr(config, "publish_preset_bytes", replace_observed_file)
        result = trash.put_preset(source, expected=expected)

    assert result.entry is None and result.path == source and result.error is not None
    if fault == "collision":
        assert result.state is trash.DeleteState.FAILED
        assert entry.read_bytes() == b"foreign" and config.import_target(entry) == foreign
    elif fault == "serialize":
        assert result.state is trash.DeleteState.FAILED
        assert result.publication is None and not entry.parent.exists()
    elif fault == "replaced-entry":
        assert result.state is trash.DeleteState.UNKNOWN and result.publication.path == entry
        assert entry.read_bytes() == b'{"name":"new"}' and set(entry.parent.iterdir()) == {entry}
    else:
        assert result.state is (trash.DeleteState.UNKNOWN if fault == "replaced-source"
                                else trash.DeleteState.COPIED)
        assert result.publication.path == entry
        assert base64.b64decode(json.loads(entry.read_bytes())["payload"]) == original
        assert set(entry.parent.iterdir()) == {entry}
    if fault == "replaced-source":
        assert source.read_bytes() == b'{"name":"new"}'
    else:
        assert source.read_bytes() == original and config.import_target(source) == expected


def test_delete_refuses_source_moved_since_folder_confirmation(home):
    source = home / "A.json"
    config.write_preset(source, "A", {}, "Original")
    expected = trash.observe_preset(source)
    config.set_preset_folder(source, "Moved")
    before = source.read_bytes(), config.import_target(source)
    result = trash.put_preset(source, expected=expected, folder="Original")
    assert result.state is trash.DeleteState.FAILED and result.source_kept is True
    assert result.publication is None and result.entry is None
    assert str(result.error) == "the preset changed since confirmation"
    assert not (home / "trash").exists()
    assert (source.read_bytes(), config.import_target(source)) == before


def test_delete_after_confirmation_stays_unknown_if_the_source_is_not_confirmed(
        home, monkeypatch):
    source = home / "A.json"
    config.write_preset(source, "A", {}, "Original")
    expected = trash.observe_preset(source)
    config.set_preset_folder(source, "Moved")
    before = source.read_bytes(), config.import_target(source)
    monkeypatch.setattr(trash, "_still_here", lambda *_args: None)
    result = trash.put_preset(source, expected=expected, folder="Original")
    assert result.state is trash.DeleteState.UNKNOWN and result.source_kept is None
    assert result.publication is None and result.entry is None
    assert not (home / "trash").exists()
    assert (source.read_bytes(), config.import_target(source)) == before


@pytest.mark.parametrize("fault", ["folder", "cleanup", "entry-swapped", "target-swapped"])
def test_restore_keeps_both_copies_after_incomplete_followup(home, monkeypatch, fault):
    source = home / "A.json"
    config.write_preset(source, "A", {}, "Folder")
    before = source.read_bytes()
    deleted = trash.put_preset(source)
    entry = deleted.entry.path
    envelope = entry.read_bytes()
    add, unlink = config.add_folder, os.unlink
    planted = []

    def folder_step(*args, **kwargs):
        assert source.read_bytes() == before and entry.read_bytes() == envelope
        if fault == "folder":
            raise config.SettingsFileError("synthetic folder failure")
        if fault in ("entry-swapped", "target-swapped"):
            changed = entry if fault == "entry-swapped" else source
            replacement = changed.with_suffix(".replacement")
            replacement.write_bytes(changed.read_bytes())
            replacement.replace(changed)
            planted.append(config.import_target(changed))
        return add(*args, **kwargs)

    def unlink_step(name, *, dir_fd=None):
        if fault == "cleanup" and name == entry.name and dir_fd is not None:
            assert os.path.samestat(os.fstat(dir_fd), entry.parent.stat())
            raise PermissionError("synthetic trash cleanup failure")
        return unlink(name, dir_fd=dir_fd)

    with monkeypatch.context() as m:
        m.setattr(config, "add_folder", folder_step)
        m.setattr(os, "unlink", unlink_step)
        restored = trash.restore_preset(deleted.entry)
    assert not restored.restored and restored.path == source and restored.entry == entry
    assert restored.publication.state is config.PublicationState.CONFIRMED
    assert source.read_bytes() == before and entry.read_bytes() == envelope
    assert set(entry.parent.iterdir()) == {entry} and list(home.glob("*.json")) == [source]
    if fault == "folder":
        assert restored.folder is trash.RestoreFolder.FAILED and restored.cleanup is None
    elif fault == "cleanup":
        assert restored.cleanup is trash.Removal.KEPT
    else:
        assert config.import_target(planted[0].path) == planted[0]
    assert bool(restored.entry_kept) == (fault != "entry-swapped")
    assert bool(restored.target_kept) == (fault != "target-swapped")


def test_restore_rejects_replaced_selection(home):
    source = home / "A.json"
    config.write_preset(source, "A", {})
    deleted = trash.put_preset(source)
    entry = deleted.entry.path
    replacement = entry.with_suffix(".replacement")
    original = entry.read_bytes()
    replacement.write_bytes(original)
    replacement.replace(entry)
    foreign = config.import_target(entry)
    result = trash.restore_preset(deleted.entry)
    assert not result.restored and result.publication is None
    assert entry.read_bytes() == original and config.import_target(entry) == foreign
    assert not source.exists()


def test_restore_uses_bounded_name_after_late_link_collision(home, monkeypatch):
    home.mkdir(parents=True)
    limit = os.pathconf(home, "PC_NAME_MAX")
    stem = "é" * ((limit - len(".json")) // 2)
    source = home / (stem + ".json")
    original, occupied = b'{"name":"Same"}\r\n', b'{"name":"New"}'
    source.write_bytes(original)
    deleted = trash.put_preset(source)
    link = os.link
    calls = []

    def compete(name, destination, **kwargs):
        calls.append(destination)
        if destination == source.name:
            source.write_bytes(occupied)
        return link(name, destination, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(os, "link", compete)
        restored = trash.restore_preset(deleted.entry)
    assert restored.restored and calls == [source.name, restored.path.name]
    assert len(os.fsencode(restored.path.name)) <= limit
    assert restored.path.name.endswith(" (2).json")
    assert source.read_bytes() == occupied and restored.path.read_bytes() == original


@pytest.mark.parametrize("name", ["line\nbreak.json", os.fsdecode(b"\xff.json")],
                         ids=["control", "not-utf8"])
def test_delete_refuses_unsafe_source_name_before_mutation(home, name):
    home.mkdir(parents=True)
    source = home / name
    raw = b'{"name":"displayable"}'
    source.write_bytes(raw)
    before = config.import_target(source)
    result = trash.put_preset(source)
    assert result.state is trash.DeleteState.FAILED and result.publication is None
    assert source.read_bytes() == raw and config.import_target(source) == before
    assert set(home.iterdir()) == {source}


@pytest.mark.parametrize("fault", ["link", "sync"])
def test_restore_never_tries_another_name_after_other_failure(home, monkeypatch, fault):
    source = home / "A.json"
    config.write_preset(source, "A", {"FF": 22}, "One")
    before = source.read_bytes()
    deleted = trash.put_preset(source)
    entry = deleted.entry.path
    raw = entry.read_bytes()
    attempted = []
    real_fsync, real_link = os.fsync, os.link

    def link(name, destination, **kwargs):
        attempted.append(destination)
        if fault == "link":
            raise OSError(errno.EIO, "synthetic link failure")
        return real_link(name, destination, **kwargs)

    def sync(fd):
        if fault == "sync" and stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.EIO, "synthetic sync failure")
        return real_fsync(fd)

    with monkeypatch.context() as m:
        m.setattr(os, "fsync", sync)
        m.setattr(os, "link", link)
        restored = trash.restore_preset(deleted.entry)
    assert attempted == [source.name] and not restored.restored
    assert restored.folder is trash.RestoreFolder.SKIPPED and restored.cleanup is None
    assert restored.entry_kept is True and config.import_target(entry) == deleted.entry
    assert entry.read_bytes() == raw
    if fault == "sync":
        assert restored.publication.state is config.PublicationState.UNFINISHED
        assert restored.target_kept is True and source.read_bytes() == before
        assert list(home.glob("*.json")) == [source]
    else:
        assert restored.publication.state is config.PublicationState.UNPUBLISHED
        assert not list(home.glob("*.json"))


def test_preset_id_collision_preserves_game_cover_association(home, tmp_path, monkeypatch):
    game, cover = _game_with_picture(tmp_path)
    picture = cover.read_bytes()
    assert picture == b"png of steam:1"
    source = home / "A.json"
    config.write_preset(source, "A", {})
    with monkeypatch.context() as m:
        m.setattr(trash, "_new_id", lambda: "shared")
        game_id = put_game(game)
        deleted = trash.put_preset(source)
    assert game_id == deleted.entry.path.stem == "shared"
    found = trash.read_game(game_id, [])
    assert found.game == game and found.cover.read_bytes() == picture
    [listed] = trash.items("game")
    assert listed["files"] == found.seen
    assert trash.remove(game_id, selected=listed) is trash.Removal.REMOVED
    assert config.import_target(deleted.entry.path) == deleted.entry
    assert not found.cover.exists() and set(deleted.entry.path.parent.iterdir()) == {deleted.entry.path}


# -- BETA5-4b.3b: a game into the bin and back, safely ------------------------
@pytest.mark.parametrize("field", ["game", "name", "preset"])
def test_game_data_that_cant_be_stored_is_refused_before_anything_is_made(
        home, tmp_path, field):
    game, cover = _game_with_picture(tmp_path)
    lone = chr(0xD800)      # not encodable as UTF-8, though json.loads() reads it
    bad = dict(game, **{field: f"x{lone}.json" if field == "preset" else f"x{lone}"})
    covers = _files(home / "covers")
    copy = trash.bin_game(bad)
    assert copy.state is trash.GameState.FAILED and isinstance(copy.error, trash.Error)
    assert copy.item_id is None and copy.left == ()
    assert not (home / "trash").exists() and _files(home / "covers") == covers
    with pytest.raises(OSError):
        put_game(bad)
    assert not (home / "trash").exists() and cover.is_file()


@pytest.mark.parametrize("extra", [{"steamgriddb": float("nan")}, {"unknown": object()}],
                         ids=["nan", "unserializable"])
def test_a_game_json_cant_hold_is_refused_before_anything_is_made(home, tmp_path, extra):
    game, cover = _game_with_picture(tmp_path)
    covers = _files(home / "covers")
    copy = trash.bin_game(dict(game, **extra))
    assert copy.state is trash.GameState.FAILED and isinstance(copy.error, trash.Error)
    assert not (home / "trash").exists() and _files(home / "covers") == covers


@pytest.mark.parametrize("kind", ["symlink", "dangling", "fifo", "directory"])
def test_a_picture_that_is_no_regular_file_is_never_read_or_removed(home, tmp_path, kind):
    game, cover = _game_with_picture(tmp_path)
    target = tmp_path / "elsewhere.png"
    target.write_bytes(b"elsewhere")
    cover.unlink()
    if kind == "symlink":
        cover.symlink_to(target)
    elif kind == "dangling":
        cover.symlink_to(tmp_path / "nowhere.png")
    elif kind == "fifo":
        os.mkfifo(cover)
    else:
        cover.mkdir()
    copy = trash.bin_game(game)
    assert copy.state is trash.GameState.FAILED and isinstance(copy.error, trash.Error)
    assert not (home / "trash").exists()
    assert os.path.lexists(cover)
    if kind in ("symlink", "dangling"):
        assert cover.is_symlink()
    elif kind == "fifo":
        assert stat.S_ISFIFO(cover.lstat().st_mode)
    else:
        assert cover.is_dir()
    assert target.read_bytes() == b"elsewhere"
    with pytest.raises(OSError):
        put_game(game)
    assert not (home / "trash").exists()


@pytest.mark.parametrize("taken", ["taken.json", "taken.preset-trash",
                                   "taken.cover.png", "dangling"])
def test_an_id_with_any_name_taken_in_the_bin_is_not_used(home, tmp_path, monkeypatch, taken):
    game, cover = _game_with_picture(tmp_path)
    picture = cover.read_bytes()
    folder = home / "trash"
    folder.mkdir(parents=True)
    foreign = folder / ("taken.cover.png" if taken == "dangling" else taken)
    if taken == "dangling":
        foreign.symlink_to(tmp_path / "nowhere")
    else:
        foreign.write_bytes(b"foreign")
    ids = iter(["taken", "free"])
    monkeypatch.setattr(trash, "_new_id", lambda: next(ids))
    copy = trash.bin_game(game)
    assert copy.state is trash.GameState.COPIED and copy.item_id == "free"
    if taken == "dangling":
        assert foreign.is_symlink() and not foreign.exists()
    else:
        assert foreign.read_bytes() == b"foreign"
    assert (folder / "free.json").is_file()
    assert (folder / "free.cover.png").read_bytes() == picture
    assert cover.read_bytes() == picture        # the game's own picture stays


def test_a_name_taken_while_publishing_is_never_replaced(home, tmp_path, monkeypatch):
    game, cover = _game_with_picture(tmp_path)
    picture = cover.read_bytes()
    real = trash._free_item_id

    def taken_meanwhile():
        item_id = real()
        (home / "trash").mkdir(parents=True, exist_ok=True)
        (home / "trash" / f"{item_id}.json").write_bytes(b"foreign")
        return item_id
    monkeypatch.setattr(trash, "_free_item_id", taken_meanwhile)
    copy = trash.bin_game(game)
    assert copy.state is trash.GameState.FAILED and isinstance(copy.error, FileExistsError)
    assert [path.name for path in copy.left] == [f"{copy.item_id}.cover.png"]
    assert _files(home / "trash") == [
        (f"{copy.item_id}.cover.png", picture), (f"{copy.item_id}.json", b"foreign")]
    assert cover.read_bytes() == picture


@pytest.mark.parametrize("stage", ["picture", "item"])
def test_an_unconfirmed_publication_stops_and_removes_nothing(home, tmp_path, monkeypatch, stage):
    game, cover = _game_with_picture(tmp_path)
    original = cover.read_bytes(), config.import_target(cover)
    real_link = os.link

    def link_then_fail(source, name, **kwargs):
        real_link(source, name, **kwargs)
        if (".cover" in name) == (stage == "picture"):
            raise OSError(errno.EIO, "synthetic failure after publication")

    with monkeypatch.context() as m:
        m.setattr(os, "link", link_then_fail)
        copy = trash.bin_game(game)
    assert copy.state is trash.GameState.UNKNOWN and isinstance(copy.error, OSError)
    assert (cover.read_bytes(), config.import_target(cover)) == original
    [kept] = (home / "trash").glob("*.cover*")
    assert kept.read_bytes() == original[0] and not kept.samefile(cover)
    expected = {kept}
    if stage == "item":
        item = home / "trash" / f"{copy.item_id}.json"
        assert json.loads(item.read_bytes())["game"] == game
        expected.add(item)
    assert set((home / "trash").iterdir()) == set(copy.left) == expected


def test_copies_that_cant_be_read_back_are_kept_and_reported(home, tmp_path, monkeypatch):
    game, cover = _game_with_picture(tmp_path)
    picture = cover.read_bytes()

    def changed(_reference):
        raise OSError(errno.ESTALE, "test: the published file changed")

    with monkeypatch.context() as m:
        m.setattr(trash.GameReference, "verify", changed)
        copy = trash.bin_game(game)
        assert copy.state is trash.GameState.UNKNOWN and len(copy.left) == 2
        assert set((home / "trash").iterdir()) == set(copy.left)
        assert all(p.is_file() for p in copy.left)
        assert cover.read_bytes() == picture
        with pytest.raises(OSError):
            copy.verify()


@pytest.mark.parametrize("what", ["picture", "item"])
def test_verify_notices_a_copy_changed_after_publication(home, tmp_path, what):
    game, cover = _game_with_picture(tmp_path)
    copy = trash.bin_game(game)
    assert copy.state is trash.GameState.COPIED
    copy.verify()
    path = next(p for p in copy.made if (".cover" in p.name) == (what == "picture"))
    path.write_bytes(path.read_bytes() + b"x")
    with pytest.raises(OSError):
        copy.verify()


def test_the_original_picture_is_told_from_one_changed_meanwhile(home, tmp_path):
    game, cover = _game_with_picture(tmp_path)
    copy = trash.bin_game(game)
    assert copy.cover == cover
    assert cover.read_bytes() == b"png of steam:1"      # bin_game() leaves it
    copy.original.verify()
    cover.write_bytes(b"other")
    with pytest.raises(OSError):
        copy.original.verify()
    plain = trash.bin_game({"game": "steam:2", "name": "Plain", "preset": None,
                            "auto": True})
    assert plain.state is trash.GameState.COPIED and plain.cover is None
    assert plain.original is None and list(plain.made) == [
        home / "trash" / f"{plain.item_id}.json"]


def test_the_steam_entry_of_a_game_comes_back(home):
    game = {"game": "process:a", "name": "N", "preset": None, "auto": True,
            "shortcut": 3047947957}
    copy = trash.bin_game(game)
    assert trash.read_game(copy.item_id, []).game == game


@pytest.mark.parametrize("stored", [
    {"game": "steam:1", "preset": None, "auto": True},
    {"game": "steam:1", "name": 5, "preset": None, "auto": True},
    {"game": "steam:1", "name": "N", "preset": 5, "auto": True},
    {"game": "steam:1", "name": "N", "preset": None, "auto": "yes"},
    {"game": "steam:1", "name": "N", "preset": None, "auto": True, "cover": "a/b.png"},
    {"game": "steam:1", "name": "N", "preset": None, "auto": True, "steamgriddb": -1},
    {"game": "process:a", "name": "N", "preset": None, "auto": True, "shortcut": 0},
], ids=["no-name", "name-not-text", "preset-not-text", "auto-not-bool",
        "cover-not-a-name", "bad-steamgriddb", "bad-shortcut"])
def test_a_stored_game_that_is_incomplete_isnt_put_back(home, stored):
    entry = _preset_entry(home, "broken", kind="game", game=stored)
    before = entry.read_bytes(), safe_files.file_seen(entry)
    with pytest.raises(trash.Error):
        trash.read_game("broken", [])
    with pytest.raises(trash.Error):
        restore_game("broken", [])
    assert (entry.read_bytes(), safe_files.file_seen(entry)) == before
    assert not (home / "covers").exists()


@pytest.mark.parametrize("kind", ["symlink", "fifo", "directory"])
def test_a_picture_in_the_bin_that_is_no_regular_file_stops_the_restore(home, tmp_path, kind):
    game, _cover = _game_with_picture(tmp_path)
    item = put_game(game)
    [kept] = (home / "trash").glob(f"{item}.cover*")
    target = tmp_path / "target.png"
    target.write_bytes(b"target")
    kept.unlink()
    if kind == "symlink":
        kept.symlink_to(target)
    elif kind == "fifo":
        os.mkfifo(kept)
    else:
        kept.mkdir()
    entry = home / "trash" / f"{item}.json"
    before = entry.read_bytes(), safe_files.file_seen(entry)
    for call in (trash.read_game, restore_game):
        with pytest.raises(trash.Error):
            call(item, [])
    assert (entry.read_bytes(), safe_files.file_seen(entry)) == before
    assert os.path.lexists(kept) and target.read_bytes() == b"target"
    assert _files(home / "covers") == [(_cover.name, b"png of steam:1")]


def test_a_picture_already_gone_from_the_bin_is_told_and_restores_without_one(home, tmp_path):
    game, _cover = _game_with_picture(tmp_path)
    item = put_game(game)
    next((home / "trash").glob(f"{item}.cover*")).unlink()
    found = trash.read_game(item, [])
    assert found.cover is None and found.cover_missing and "cover" not in found.game
    plain = put_game({"game": "steam:2", "name": "Plain", "preset": None, "auto": True})
    assert trash.read_game(plain, []).cover_missing is False
    held = _files(home / "trash")
    back = restore_game(item, [])
    assert back == {k: v for k, v in game.items() if k != "cover"}
    assert {i["id"] for i in trash.items()} == {plain, item}
    assert _files(home / "trash") == held
    assert _files(home / "covers") == [(_cover.name, b"png of steam:1")]


def test_cover_missing_before_binning_is_distinct_from_never_having_one(home, tmp_path):
    game, original = _game_with_picture(tmp_path)
    original.unlink()
    copy = trash.bin_game(game)
    assert copy.state is trash.GameState.COPIED
    selected = trash.items("game")[0]
    assert selected["reference"] == copy.reference and selected["files"] is None
    held = _files(home / "trash")
    assert len(held) == 1 and json.loads(held[0][1])["game"] == game
    found = trash.read_game(copy.reference, [])
    assert found.cover_missing and found.cover is None and "cover" not in found.game
    assert trash.remove(copy.item_id, selected=selected) is trash.Removal.KEPT
    assert _files(home / "trash") == held and not original.exists()


def test_the_picture_is_copied_back_as_a_new_verified_file(home, tmp_path):
    game, cover = _game_with_picture(tmp_path)
    picture = cover.read_bytes()
    item = put_game(game)
    in_bin = _files(home / "trash")
    found = trash.read_game(item, [])
    back = trash.copy_cover_back(found)
    assert back.path.parent == home / "covers" and back.path.name != game["cover"]
    assert back.path.read_bytes() == picture and back.seen == safe_files.file_seen(back.path)
    back.verify()
    assert _files(home / "trash") == in_bin
    back.path.write_bytes(b"changed")
    with pytest.raises(OSError):
        back.verify()


def test_a_picture_changed_since_it_was_read_isnt_copied_back(home, tmp_path):
    game, _cover = _game_with_picture(tmp_path)
    item = put_game(game)
    found = trash.read_game(item, [])
    found.cover.write_bytes(b"changed in the bin")
    with pytest.raises(trash.Error):
        trash.copy_cover_back(found)
    assert _files(home / "covers") == [(_cover.name, b"png of steam:1")]
    assert found.cover.read_bytes() == b"changed in the bin"


def test_cover_digest_refuses_changed_bytes_even_with_the_observed_metadata(
        home, tmp_path, monkeypatch):
    game, _cover = _game_with_picture(tmp_path)
    found = trash.read_game(put_game(game), [])
    cover = found.reference.cover
    original = found.cover_bytes
    altered = original[:-1] + bytes([original[-1] ^ 1])
    held = _files(home / "trash")
    read = config.read_bound_file

    def bytes_changed(path):
        if path == cover.path:
            return cover.target, altered
        return read(path)

    with monkeypatch.context() as m:
        m.setattr(config, "read_bound_file", bytes_changed)
        with pytest.raises(trash.Error, match="changed since it was read"):
            trash.copy_cover_back(found)
        assert trash.drop_item(found) is trash.Removal.KEPT
    assert _files(home / "trash") == held
    assert _files(home / "covers") == [(_cover.name, original)]


def test_drop_item_keeps_everything_when_the_item_changed(home, tmp_path):
    game, _cover = _game_with_picture(tmp_path)
    item = put_game(game)
    found = trash.read_game(item, [])
    entry = home / "trash" / f"{item}.json"
    entry.write_text(entry.read_text() + "\n\n")
    in_bin = _files(home / "trash")
    assert trash.drop_item(found) is trash.Removal.KEPT
    assert _files(home / "trash") == in_bin


def test_drop_item_reports_a_partial_removal(home, tmp_path, monkeypatch):
    game, _cover = _game_with_picture(tmp_path)
    item = put_game(game)
    found = trash.read_game(item, [])
    real_unlink = os.unlink

    def fails_for_the_item(name, *, dir_fd=None):
        if dir_fd is not None and name.endswith(".json"):
            raise PermissionError(13, "test: can't be deleted")
        return real_unlink(name, dir_fd=dir_fd)

    with monkeypatch.context() as m:
        m.setattr(os, "unlink", fails_for_the_item)
        assert trash.drop_item(found) is trash.Removal.PARTIAL
    assert (home / "trash" / f"{item}.json").is_file() and not found.cover.exists()


@pytest.mark.parametrize("replacement", [False, True])
def test_game_cover_cannot_change_between_first_observation_and_read(
        home, tmp_path, monkeypatch, replacement):
    game, cover = _game_with_picture(tmp_path)
    displaced = cover.with_name("displaced.png")
    original = cover.read_bytes()
    read = config.read_bound_file

    def change_then_read(path):
        assert path == cover
        cover.rename(displaced)
        if replacement:
            cover.write_bytes(b"another picture")
        return read(path)

    with monkeypatch.context() as m:
        m.setattr(config, "read_bound_file", change_then_read)
        copy = trash.bin_game(game)
    assert copy.state is trash.GameState.FAILED and isinstance(copy.error, trash.CoverError)
    assert not (home / "trash").exists() and displaced.read_bytes() == original
    if replacement:
        assert cover.read_bytes() == b"another picture"
    else:
        assert not cover.exists()


@pytest.mark.parametrize("replacement", [False, True])
def test_published_cover_stays_when_original_goes_before_the_envelope(
        home, tmp_path, monkeypatch, replacement):
    game, cover = _game_with_picture(tmp_path)
    original = cover.read_bytes()
    publish = config.publish_game_bytes

    def publish_then_change(path, data):
        assert ".cover." in path.name
        result = publish(path, data)
        assert result.state is config.PublicationState.CONFIRMED
        cover.unlink()
        if replacement:
            cover.write_bytes(b"replacement")
        return result

    with monkeypatch.context() as m:
        m.setattr(config, "publish_game_bytes", publish_then_change)
        copy = trash.bin_game(game)
    assert copy.state is trash.GameState.FAILED and isinstance(copy.error, OSError)
    [published] = copy.left
    assert set((home / "trash").iterdir()) == {published}
    assert published.read_bytes() == original
    if replacement:
        assert cover.read_bytes() == b"replacement" and not cover.samefile(published)
    else:
        assert not cover.exists()
