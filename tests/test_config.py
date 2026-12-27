from contextlib import contextmanager
import errno
import json
import math
import os
import pathlib
import stat
from types import SimpleNamespace

import pytest

from game_files import set_game_cover
from understeer import config, safe_files


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Point the config folders at a temporary home directory."""
    cfg = tmp_path / ".config" / "Understeer"
    monkeypatch.setattr(config, "CONFIG_DIR", cfg)
    monkeypatch.setattr(config, "OLD_CONFIG_DIR", tmp_path / ".config" / "SimPower")
    monkeypatch.setattr(config, "AXES_FILE", cfg / "settings" / "axes.json")
    monkeypatch.setattr(config, "SLOT_NAMES_FILE", cfg / "settings" / "slot_names.json")
    monkeypatch.setattr(config, "APP_SETTINGS_FILE", cfg / "settings" / "app.json")
    return tmp_path


def test_no_presets(home):
    assert config.list_presets() == []


def test_preset_round_trip(home):
    path = config.preset_path("GT3 Race")
    config.write_preset(path, "GT3 Race", {"FF": 70, "SEN": 900})
    assert config.list_presets() == [("GT3 Race", path)]
    assert config.read_preset(path) == ("GT3 Race", {"FF": 70, "SEN": 900})


def test_slashes_in_preset_name(home):
    assert config.preset_path("GT3/GT4\\Cup") == config.CONFIG_DIR / "GT3_GT4_Cup.json"


def test_broken_and_old_presets(home):
    cfg = config.CONFIG_DIR
    cfg.mkdir(parents=True)
    (cfg / "broken.json").write_text("{nope")
    (cfg / "old.json").write_text(json.dumps({"values": {"FF": 50}}))
    assert config.list_presets() == [("broken", cfg / "broken.json"),
                                     ("old", cfg / "old.json")]
    assert config.read_preset(cfg / "old.json") == ("old", {"FF": 50})
    with pytest.raises(json.JSONDecodeError):
        config.read_preset(cfg / "broken.json")


@pytest.mark.parametrize("content", [
    b"[1, 2]",                                  # JSON, but no preset
    b'{"name": "X", "values": [1]}',
    b'{"name": "\xff\xfe"}',                    # not UTF-8
])
def test_files_without_a_preset(home, content):
    """Shown as a tile, but reading says what is wrong: a ValueError."""
    cfg = config.CONFIG_DIR
    cfg.mkdir(parents=True)
    (cfg / "bad.json").write_bytes(content)
    assert [path for _name, path in config.list_presets()] == [cfg / "bad.json"]
    with pytest.raises(ValueError):
        config.read_preset(cfg / "bad.json")


def test_role_before_hidden_is_kept(home):
    config.save_axis_roles({"Pedals:1": "hidden"}, {"Pedals:1": "handbrake"})
    assert config.read_axis_roles()[0] == {"Pedals:1": "hidden"}
    assert config.read_axis_roles()[1] == {"Pedals:1": "handbrake"}
    config.save_axis_roles({"Pedals:1": "handbrake"}, {})
    assert config.read_axis_roles()[1] == {}
    assert "before_hidden" not in config.AXES_FILE.read_text()


def test_broken_roles_before_hidden_are_ignored(home):
    config.AXES_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.AXES_FILE.write_text('{"Pedals:1": "hidden", "before_hidden": ["x"]}')
    assert config.read_axis_roles()[1] == {}
    config.AXES_FILE.write_text(
        '{"before_hidden": {"Pedals:1": 3, "Pedals:2": "brake", "Pedals:3": ""}}')
    assert config.read_axis_roles()[1] == {"Pedals:2": "brake"}
    assert config.read_axis_roles()[0] == {}


def test_axis_roles_are_no_preset(home):
    assert config.read_axis_roles()[0] == {}
    config.save_axis_roles({"Pedals:1": "brake"})
    assert config.read_axis_roles()[0] == {"Pedals:1": "brake"}
    assert config.list_presets() == []


def test_slot_names_per_model(home):
    assert config.load_slot_names("0EB7:0020") == {}
    config.save_slot_name("0EB7:0020", 1, "A")
    config.save_slot_name("0EB7:0020", 2, "  Set 1 ")
    config.save_slot_name("0EB7:0006", 1, "GT3")
    assert config.load_slot_names("0EB7:0020") == {1: "A", 2: "Set 1"}
    assert config.load_slot_names("0EB7:0006") == {1: "GT3"}
    assert config.list_presets() == []          # not mistaken for a preset


def test_empty_slot_name_removes_it(home):
    config.save_slot_name("0EB7:0020", 1, "A")
    config.save_slot_name("0EB7:0020", 1, "  ")
    assert config.load_slot_names("0EB7:0020") == {}
    assert json.loads(config.SLOT_NAMES_FILE.read_text()) == {}


def test_broken_slot_names_file(home):
    """Read as no names; kept as it is, not written over (what it holds
    may still be wanted once it is repaired), and written again once it
    can be used."""
    config.SLOT_NAMES_FILE.parent.mkdir(parents=True)
    config.SLOT_NAMES_FILE.write_text("[1, 2")
    assert config.load_slot_names("0EB7:0020") == {}
    assert config.save_slot_name("0EB7:0020", 3, "Rain") is False
    assert config.SLOT_NAMES_FILE.read_text() == "[1, 2"
    assert config.load_slot_names("0EB7:0020") == {}
    config.SLOT_NAMES_FILE.write_text("{}")             # repaired
    assert config.save_slot_name("0EB7:0020", 3, "Rain") is True
    assert config.load_slot_names("0EB7:0020") == {3: "Rain"}


def test_settings_changed_by_hand(home):
    """What a file holds after a slip of the hand must not stop the app."""
    settings = config.APP_SETTINGS_FILE.parent
    settings.mkdir(parents=True)
    config.APP_SETTINGS_FILE.write_text('{"theme": ["carbon"], "language": "de"}')
    assert config.get_text("theme") is None and config.get_text("language") == "de"
    assert config.get_text("missing") is None
    config.SLOT_NAMES_FILE.write_text('{"0EB7:0020": {"\u00b2": "x", "1": "A", "2": 5}}')
    assert config.load_slot_names("0EB7:0020") == {1: "A"}
    config.AXES_FILE.write_text('{"Pedals:1": ["x"], "Pedals:2": "brake"}')
    assert config.read_axis_roles()[0] == {"Pedals:2": "brake"}


def test_app_settings(home):
    assert config.get_setting("language") is None
    assert config.get_setting("layout", "full") == "full"
    config.set_setting("language", "de")
    config.set_setting("layout", "compact")
    assert config.get_setting("language") == "de"
    assert config.get_setting("layout", "full") == "compact"
    config.set_setting("language", None)
    assert config.get_setting("language") is None
    assert config.get_setting("layout") == "compact"
    assert config.list_presets() == []


def test_migration_moves_old_folder(home):
    old = config.OLD_CONFIG_DIR
    old.mkdir(parents=True)
    (old / "a.json").write_text("{}")
    config.migrate_config()
    assert not old.exists()
    assert (config.CONFIG_DIR / "a.json").exists()


def test_migration_keeps_existing_folder(home):
    config.OLD_CONFIG_DIR.mkdir(parents=True)
    config.CONFIG_DIR.mkdir(parents=True)
    config.migrate_config()
    assert config.OLD_CONFIG_DIR.exists()


def test_rename_preset(home, monkeypatch):
    monkeypatch.setattr(config, "GAMES_FILE", config.CONFIG_DIR / "settings" / "games.json")
    old = config.preset_path("Drfit")
    config.write_preset(old, "Drfit", {"FF": 55})
    config.write_preset(config.preset_path("Rally"), "Rally", {"FF": 80})
    config.save_games([{"game": "steam:1", "name": "BeamNG.drive",
                        "preset": "Drfit.json", "auto": True}])
    new = config.rename_preset(old, "Drift")
    assert new == config.preset_path("Drift") and not old.exists()
    assert config.read_preset(new) == ("Drift", {"FF": 55})
    assert config.load_games()[0]["preset"] == "Drift.json"
    with pytest.raises(FileExistsError):
        config.rename_preset(new, "Rally")
    assert config.rename_preset(new, "Drift") == new    # same name: unchanged


def test_games_only_name_files_in_their_folders(home, monkeypatch):
    """A games.json from an import can't point outside the folders."""
    monkeypatch.setattr(config, "GAMES_FILE", config.CONFIG_DIR / "settings" / "games.json")
    config.save_games([
        {"game": "steam:1", "preset": "../../outside.json", "cover": "../x.png"},
        {"game": "steam:2", "preset": "..", "cover": "."},
        {"game": "steam:3", "preset": "Drift.json", "cover": "abc.png"}])
    games = config.load_games()
    assert [g["preset"] for g in games] == [None, None, "Drift.json"]
    assert [g.get("cover") for g in games] == [None, None, "abc.png"]


def test_write_file_replaces_completely(home):
    path = config.CONFIG_DIR / "settings" / "app.json"
    safe_files.write_file(path, '{"a": "Ü"}')
    assert path.read_bytes() == '{"a": "Ü"}'.encode("utf-8")
    safe_files.write_file(path, b'{"a": 2}')
    assert path.read_text() == '{"a": 2}'
    assert [p.name for p in path.parent.iterdir()] == ["app.json"]


def _disk_full(*_args, **_kwargs):
    raise OSError(28, "No space left on device")


def test_write_file_leaves_unrelated_parts_alone(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(folder, target_is_directory=True)
    sentinel = folder / "unrelated"
    sentinel.write_bytes(b"untouched")
    regular = folder / "file.part"
    regular.write_bytes(b"foreign")
    link = folder / "link.part"
    link.symlink_to(sentinel)
    directory = folder / "directory.part"
    directory.mkdir()
    for name in ("file", "link", "directory"):
        safe_files.write_file(alias / name, b"new")
        target = folder / name
        assert target.read_bytes() == b"new"
        assert stat.S_IMODE(target.stat().st_mode) & ~0o600 == 0
    assert regular.read_bytes() == b"foreign"
    assert link.is_symlink() and link.readlink() == sentinel
    assert sentinel.read_bytes() == b"untouched"
    assert directory.is_dir() and not list(directory.iterdir())
    assert sorted(p.name for p in folder.iterdir()) == [
        "directory", "directory.part", "file", "file.part", "link", "link.part", "unrelated",
    ]


@pytest.mark.parametrize("failure", ["create", "write", "flush", "fsync",
                                     "close", "replace", "close-after", None])
def test_write_file_lifecycle(tmp_path, monkeypatch, caplog, failure):
    path = tmp_path / "saved"
    path.write_bytes(b"old")
    error = OSError(errno.ENOSPC, "injected failure")
    real_open, real_close = os.open, os.close
    real_fdopen, real_fsync, real_replace = os.fdopen, os.fsync, os.replace
    opened, closed, steps = [], [], []

    def step(name):
        steps.append(name)
        if failure == name:
            raise error

    def open_bound(name, flags, mode=0o777, *, dir_fd=None):
        writing = flags & os.O_EXCL
        if writing:
            assert flags & os.O_CREAT and flags & os.O_NOFOLLOW
            assert mode == 0o600 and dir_fd == opened[0][0]
            assert pathlib.Path(name).name == name and name.startswith(".understeer-write-")
            step("create")
        else:
            assert pathlib.Path(name) == path.parent and flags & os.O_PATH
        fd = real_open(name, flags, mode, dir_fd=dir_fd)
        opened.append((fd, safe_files.dir_identity(os.fstat(fd))))
        return fd

    def close_bound(fd):
        entry = (fd, safe_files.dir_identity(os.fstat(fd)))
        assert entry in opened and entry not in closed
        real_close(fd)
        closed.append(entry)
        if failure == "close-after" and entry == opened[-1]:
            raise error

    class Stream:
        def __init__(self, stream):
            self.stream = stream

        def write(self, data):
            step("write")
            return self.stream.write(data)

        def flush(self):
            step("flush")
            self.stream.flush()

        def close(self):
            self.stream.close()
            step("close")

    def sync(fd):
        assert (fd, safe_files.dir_identity(os.fstat(fd))) == opened[-1]
        step("fsync")
        real_fsync(fd)

    def replace(name, dest, *, src_dir_fd, dst_dir_fd):
        assert steps == ["create", "write", "flush", "fsync", "close"]
        assert not closed
        assert src_dir_fd == dst_dir_fd == opened[0][0]
        assert pathlib.Path(name).name == name and name.startswith(".understeer-write-")
        assert dest == path.name and path.read_bytes() == b"old"
        step("replace")
        real_replace(name, dest, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    with monkeypatch.context() as m:
        m.setattr(os, "open", open_bound)
        m.setattr(os, "close", close_bound)
        m.setattr(os, "fdopen", lambda *a, **k: Stream(real_fdopen(*a, **k)))
        m.setattr(os, "fsync", sync)
        m.setattr(os, "replace", replace)
        if failure in (None, "close-after"):
            safe_files.write_file(path, b"new")
        else:
            with pytest.raises(OSError) as exc:
                safe_files.write_file(path, b"new")
            assert exc.value is error
    assert opened and closed == opened[::-1]
    assert len(opened) == (1 if failure == "create" else 2)
    assert (steps.count("replace") == 1) == (failure in (None, "close-after", "replace"))
    assert path.read_bytes() == (b"new" if failure in (None, "close-after") else b"old")
    assert list(tmp_path.iterdir()) == [path]
    if failure == "close-after":
        assert f"Published {path}, then could not close" in caplog.text


@pytest.mark.parametrize("changed", ["directory", "temporary file"])
def test_write_file_checks_identity_before_publishing(tmp_path, monkeypatch, changed):
    path = tmp_path / "saved"
    path.write_bytes(b"old")
    other = tmp_path / "unrelated"
    other.write_bytes(b"foreign")
    other_stat = other.stat()
    real_stat, real_unlink, real_fsync = os.stat, os.unlink, os.fsync
    removed = []
    synced_temp = None
    mismatch_reported = False

    def sync_temp(fd):
        nonlocal synced_temp
        real_fsync(fd)
        synced_temp = os.fstat(fd)

    def stat_changed(name, *, dir_fd=None, follow_symlinks=True):
        nonlocal mismatch_reported
        actual = real_stat(name, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
        # Leave mkdir(exist_ok=True) and all checks before the file sync alone.
        if synced_temp is None:
            return actual
        checking_directory = dir_fd is None and name == path.parent
        checking_temp = (dir_fd is not None and not follow_symlinks
                         and os.path.samestat(actual, synced_temp))
        if (changed == "directory" and checking_directory
                or changed == "temporary file" and checking_temp):
            mismatch_reported = True
            return other_stat
        return actual

    def unlink(name, *, dir_fd=None):
        assert changed == "directory" and dir_fd is not None
        assert pathlib.Path(name).name == name and name.startswith(".understeer-write-")
        removed.append(name)
        real_unlink(name, dir_fd=dir_fd)

    def unexpected_replace(*_args, **_kwargs):
        pytest.fail("A file with an identity mismatch must not be published")

    with monkeypatch.context() as m:
        m.setattr(os, "fsync", sync_temp)
        m.setattr(os, "stat", stat_changed)
        m.setattr(os, "unlink", unlink)
        m.setattr(os, "replace", unexpected_replace)
        with pytest.raises(OSError) as exc:
            safe_files.write_file(path, b"new")
    assert mismatch_reported
    assert exc.value.errno == errno.ESTALE
    assert path.read_bytes() == b"old" and other.read_bytes() == b"foreign"
    assert len(removed) == (1 if changed == "directory" else 0)
    assert getattr(exc.value, "part_unsure", False) == (changed == "temporary file")
    remaining = set(tmp_path.iterdir()) - {path, other}
    if changed == "temporary file":
        temp, = remaining
        assert temp.name.startswith(".understeer-write-") and temp.read_bytes() == b"new"
    else:
        assert not remaining


def test_failed_write_keeps_old_file(home, monkeypatch):
    config.set_setting("language", "de")
    with monkeypatch.context() as m:
        m.setattr(os, "replace", _disk_full)
        config.set_setting("language", "en")     # must not raise
    assert config.get_setting("language") == "de"
    assert not list(config.APP_SETTINGS_FILE.parent.glob("*.part"))


def test_failed_save_is_logged(home, monkeypatch, caplog):
    def denied(path, data):
        raise OSError(13, "Permission denied")
    monkeypatch.setattr(safe_files, "write_file", denied)
    with caplog.at_level("WARNING", logger="understeer.config"):
        config.save_axis_roles({"x": "brake"})
    assert "Could not save" in caplog.text
    assert "Permission denied" in caplog.text


def test_write_preset_raises(home, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(os, "replace", _disk_full)
        with pytest.raises(OSError):
            config.write_preset(config.preset_path("GT3"), "GT3", {"FF": 70})


# -- folders --------------------------------------------------------------------
def test_presets_by_folder(home):
    config.write_preset(config.preset_path("Daily"), "Daily", {"FF": 50})
    config.write_preset(config.preset_path("Drift"), "Drift", {"FF": 55}, "BeamNG")
    config.preset_path("Climb").write_text(json.dumps(        # by hand or older
        {"name": "Climb", "folder": "beamng ", "values": {"FF": 60}}))
    config.write_preset(config.preset_path("Stage"), "Stage", {"FF": 70}, "Assetto")
    path = config.preset_path
    # "beamng" is the same folder as "BeamNG"; the spelling of the first
    # file by name counts
    assert config.list_presets_by_folder() == [
        (None, [("Daily", path("Daily"))]),
        ("Assetto", [("Stage", path("Stage"))]),
        ("beamng", [("Climb", path("Climb")), ("Drift", path("Drift"))])]
    assert config.list_folders() == ["Assetto", "beamng"]
    assert config.rename_folder("BEAMNG", "BeamNG") == 1    # "Climb" only
    assert config.list_folders() == ["Assetto", "BeamNG"]
    assert config.existing_folder(" beamNG ") == "BeamNG"
    assert config.existing_folder("New") == "New"
    assert config.existing_folder("") is None
    config.set_preset_folder(path("Daily"), "ASSETTO")
    assert config.preset_folder(path("Daily")) == "Assetto"
    assert config.rename_folder("assetto", "beamng") == 2       # merged
    assert config.list_folders() == ["BeamNG"]
    # The folder doesn't change the list without folders
    assert [n for n, _p in config.list_presets()] == ["Climb", "Daily", "Drift", "Stage"]


def test_no_loose_presets(home):
    config.write_preset(config.preset_path("Drift"), "Drift", {"FF": 55}, "BeamNG")
    assert config.list_presets_by_folder() == [
        ("BeamNG", [("Drift", config.preset_path("Drift"))])]


def test_saved_again_stays_in_its_folder(home):
    path = config.preset_path("Drift")
    config.write_preset(path, "Drift", {"FF": 55}, "BeamNG")
    config.write_preset(path, "Drift", {"FF": 60})
    assert config.preset_folder(path) == "BeamNG"
    assert config.read_preset(path) == ("Drift", {"FF": 60})
    config.write_preset(path, "Drift", {"FF": 60}, None)
    assert config.preset_folder(path) is None
    assert "folder" not in json.loads(path.read_text())


def test_move_and_rename_folders(home, monkeypatch):
    monkeypatch.setattr(config, "GAMES_FILE", config.CONFIG_DIR / "settings" / "games.json")
    drift, climb = config.preset_path("Drift"), config.preset_path("Climb")
    config.write_preset(drift, "Drift", {"FF": 55})
    config.write_preset(climb, "Climb", {"FF": 60}, "Beam")
    config.set_preset_folder(drift, "  Beam ")
    assert config.preset_folder(drift) == "Beam"
    assert config.rename_folder("Beam", "BeamNG") == 2
    assert config.rename_folder("BeamNG", "BeamNG") == 0
    assert config.list_folders() == ["BeamNG"]
    config.write_preset(config.preset_path("Stage"), "Stage", {"FF": 70}, "Rally")
    assert config.rename_folder("Rally", "BeamNG") == 1         # merged
    assert config.list_folders() == ["BeamNG"]
    assert config.rename_folder("BeamNG", "") == 3              # out of it
    assert config.list_folders() == []
    assert config.read_preset(drift) == ("Drift", {"FF": 55})
    config.set_preset_folder(drift, "BeamNG")
    renamed = config.rename_preset(drift, "Drifting")
    assert config.preset_folder(renamed) == "BeamNG"


@pytest.mark.parametrize("folder, expected", [
    ("BeamNG", "BeamNG"), ("  Beam   NG \n", "Beam NG"), ("", None), ("   ", None),
    (None, None), (5, None), ("a\x00b\x1bc", "abc"), ("x" * 100, "x" * 80)])
def test_clean_folder(folder, expected):
    assert config.clean_folder(folder) == expected


def test_odd_folder_in_file(home):
    cfg = config.CONFIG_DIR
    cfg.mkdir(parents=True)
    (cfg / "a.json").write_text(json.dumps({"name": "A", "folder": ["x"], "values": {}}))
    (cfg / "b.json").write_text(json.dumps(["not", "a", "preset"]))
    assert [f for f, _g in config.list_presets_by_folder()] == [None]


def test_closed_folders_are_remembered(home):
    assert config.closed_folders() == set()
    assert config.save_closed_folders({None, config.folder_key(" BeamNG ")})
    assert config.get_setting("closed_folders") == ["", "beamng"]
    assert config.closed_folders() == {None, "beamng"}
    assert config.save_closed_folders(set())
    assert "closed_folders" not in json.loads(config.APP_SETTINGS_FILE.read_text())


@pytest.mark.parametrize("stored, closed", [
    ("BeamNG", set()), ({"BeamNG": True}, set()), (5, set()),
    ([5, None, ["x"], {}, "\n", "  "], set()),
    (["Straße", "STRASSE", ""], {"strasse", None}),
])
def test_odd_closed_folders_in_the_settings(home, stored, closed):
    config.set_setting("closed_folders", stored)
    assert config.closed_folders() == closed


def test_closed_folders_leave_damaged_settings_alone(home):
    config.APP_SETTINGS_FILE.parent.mkdir(parents=True)
    config.APP_SETTINGS_FILE.write_text("{nope")
    assert config.closed_folders() == set()
    assert not config.save_closed_folders({"beamng"})
    assert config.APP_SETTINGS_FILE.read_text() == "{nope"


def test_empty_folders_are_kept(home):
    drift = config.preset_path("Drift")
    config.write_preset(drift, "Drift", {"FF": 55}, "BeamNG")
    assert config.add_folder(" Rally ") == "Rally"
    assert config.add_folder("beamng") == "BeamNG"
    assert config.add_folder("") is None
    assert config.list_folders() == ["BeamNG", "Rally"]
    # Menus show folders with presets only, the presets page all
    assert [f for f, _g in config.list_presets_by_folder()] == ["BeamNG"]
    assert config.list_presets_by_folder(empty=True) == [
        ("BeamNG", [("Drift", drift)]), ("Rally", [])]
    config.set_preset_folder(drift, None)
    assert config.list_folders() == ["BeamNG", "Rally"]     # emptied, kept
    config.set_preset_folder(drift, "Rally")
    assert config.rename_folder("Rally", "Stage") == 1
    assert config.list_folders() == ["BeamNG", "Stage"]
    assert config.rename_folder("Stage", "beamng") == 1     # merged
    assert config.list_folders() == ["BeamNG"]
    assert config.preset_folder(drift) == "BeamNG"
    assert config.delete_folder("BeamNG") == 1
    assert config.list_folders() == [] and config.preset_folder(drift) is None
    assert config.read_preset(drift) == ("Drift", {"FF": 55})
    assert config.get_setting("preset_folders") is None
    config.set_setting("preset_folders", "nonsense")
    assert config.list_folders() == []


# -- saving the current settings into a preset (update_preset) -----------------
# A preset as another version or another wheelbase may have left it: a
# setting not supported here (SHO), one unknown here (XYZ), an invalid value
# (DRI) and fields of other versions.
RALLY = {"understeer_preset": 1, "name": "Rally", "folder": "WRC",
         "values": {"FF": 70, "SHO": 60, "XYZ": 5, "DRI": "x", "SEN": 900},
         "note": {"by": "a newer version"}}


def _preset_file(name="Rally", data=RALLY):
    """(path, bytes) of a preset file written as given."""
    path = config.preset_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, indent=2).encode()
    path.write_bytes(raw)
    return path, raw


def _no_part_files():
    return not list(config.CONFIG_DIR.glob("*.part"))


def test_saving_keeps_what_isnt_saved(home):
    path, raw = _preset_file()
    data = config.update_preset(path, "Rally", {"FF": 65, "SEN": 900, "FOR": 80}, raw)
    stored = json.loads(path.read_text())
    assert stored == data == {
        "understeer_preset": 1, "name": "Rally", "folder": "WRC",
        "values": {"FF": 65, "SHO": 60, "XYZ": 5, "DRI": "x", "SEN": 900, "FOR": 80},
        "note": {"by": "a newer version"}, "history": stored["history"]}
    # What it held before is an earlier version now
    assert [v["values"] for v in stored["history"]] == [RALLY["values"]]
    assert _no_part_files()


def test_saving_replaces_an_invalid_value_with_the_one_saved(home):
    path, raw = _preset_file()
    config.update_preset(path, "Rally", {"DRI": 2}, raw)
    assert json.loads(path.read_text())["values"] == {
        "FF": 70, "SHO": 60, "XYZ": 5, "DRI": 2, "SEN": 900}


def test_saving_sets_the_name_and_keeps_or_moves_the_folder(home):
    path, raw = _preset_file()
    config.update_preset(path, "Rally Stage", {"FF": 65}, raw)
    assert config.read_preset(path)[0] == "Rally Stage"
    assert config.preset_folder(path) == "WRC"
    config.update_preset(path, "Rally", {"FF": 65}, path.read_bytes(), "Gravel")
    assert config.preset_folder(path) == "Gravel"
    assert "Gravel" in config.list_folders()        # kept once the preset leaves
    config.update_preset(path, "Rally", {"FF": 65}, path.read_bytes(), None)
    stored = json.loads(path.read_text())
    assert "folder" not in stored and stored["understeer_preset"] == 1


def test_saving_cleans_an_odd_folder_as_write_preset_does(home):
    path, raw = _preset_file(data={"name": "Odd", "folder": 5, "values": {"FF": 1}})
    config.update_preset(path, "Odd", {"FF": 2}, raw)
    stored = json.loads(path.read_text())
    del stored["history"]
    assert stored == {"name": "Odd", "values": {"FF": 2}}


def test_saving_into_a_preset_without_name_or_values(home):
    path, raw = _preset_file("Old", {"values": {"FF": 50}})
    config.update_preset(path, "Old", {"SEN": 900}, raw)
    assert config.read_preset(path) == ("Old", {"FF": 50, "SEN": 900})
    path, raw = _preset_file("Bare", {"name": "Bare"})
    config.update_preset(path, "Bare", {"SEN": 900}, raw)
    assert config.read_preset(path) == ("Bare", {"SEN": 900})


@pytest.mark.parametrize("folder", ["Cup", None])
def test_a_new_preset_is_written_as_before(home, folder):
    before, new = config.preset_path("Before"), config.preset_path("New")
    config.write_preset(before, "GT3", {"FF": 70, "SEN": 900}, folder)
    data = config.update_preset(new, "GT3", {"FF": 70, "SEN": 900},
                                config.NEW_PRESET, folder)
    assert new.read_bytes() == before.read_bytes()
    assert data == json.loads(new.read_text())


def test_saving_into_another_preset_keeps_its_own_settings_only(home):
    """The settings collected here go into the other preset; of the ones
    not collected it keeps its own, nothing of the active preset's."""
    gt3 = config.preset_path("GT3")
    config.write_preset(gt3, "GT3", {"FF": 70, "SHO": 30, "ABC": 1})
    path, raw = _preset_file()
    config.update_preset(path, "Rally", {"FF": 70, "SEN": 540}, raw)
    assert json.loads(path.read_text())["values"] == {
        "FF": 70, "SHO": 60, "XYZ": 5, "DRI": "x", "SEN": 540}
    assert config.read_preset(gt3) == ("GT3", {"FF": 70, "SHO": 30, "ABC": 1})


# -- earlier versions of a preset ----------------------------------------------
def _versions(path):
    """The values of the earlier versions in the file at path."""
    return [v.values for v in config.preset_versions(json.loads(path.read_text()))]


def _newest(path):
    return config.preset_versions(json.loads(path.read_text()))[0]


def _save(path, values):
    return config.update_preset(path, "GT3", values, path.read_bytes())


def test_values_saved_over_are_kept_newest_first(home, monkeypatch):
    path = config.preset_path("GT3")
    config.update_preset(path, "GT3", {"FF": 1}, config.NEW_PRESET)
    assert "history" not in json.loads(path.read_text())
    assert {p.path for p in config.read_presets() if p.versions} == set()
    monkeypatch.setattr(config.time, "time", lambda: 1000.7)
    _save(path, {"FF": 2, "SEN": 900})
    _save(path, {"FF": 3})
    assert _versions(path) == [{"FF": 2, "SEN": 900}, {"FF": 1}]
    assert [v.replaced for v in config.preset_versions(
        json.loads(path.read_text()))] == [1000, 1000]
    assert config.read_preset(path) == ("GT3", {"FF": 3, "SEN": 900})
    assert {p.path for p in config.read_presets() if p.versions} == {path}


def test_only_other_values_make_a_version(home):
    path = config.preset_path("GT3")
    config.write_preset(path, "GT3", {"FF": 1})
    _save(path, {"FF": 1})                          # the same
    config.set_preset_note(path, "wet")
    config.set_preset_folder(path, "Cup")
    config.update_preset(path, "GT4", {"FF": 1}, path.read_bytes(), "Sprint")
    config.write_preset(path, "GT3", {"FF": 1})
    assert _versions(path) == []
    bare, raw = _preset_file("Bare", {"name": "Bare"})
    config.update_preset(bare, "Bare", {"FF": 5}, raw)  # nothing to go back to
    assert _versions(bare) == []


def test_only_the_newest_versions_are_kept(home):
    path = config.preset_path("GT3")
    config.write_preset(path, "GT3", {"FF": 0})
    for n in range(1, config.MAX_VERSIONS + 4):
        _save(path, {"FF": n})
    assert _versions(path) == [{"FF": n} for n in range(config.MAX_VERSIONS + 2, 2, -1)]


def test_an_import_keeps_the_values_it_replaces(home):
    path = config.preset_path("GT3")
    config.write_preset(path, "GT3", {"FF": 1, "SHO": 30})
    config.set_preset_note(path, "wet")
    config.write_preset(path, "GT3", {"FF": 2})
    assert config.read_preset(path) == ("GT3", {"FF": 2})
    assert _versions(path) == [{"FF": 1, "SHO": 30}]
    assert config.preset_note(path) == "wet"
    config.write_preset(path, "GT3", {"FF": 3})
    assert _versions(path) == [{"FF": 2}, {"FF": 1, "SHO": 30}]


@pytest.mark.parametrize("raw", [
    b"{broken", b'{"name": "X", "values": {"FF": NaN}}', b'["no", "preset"]',
    b'{"name": "X", "values": {"FF": 1, "FF": 2}}'])
def test_an_import_over_a_damaged_preset_keeps_nothing_of_it(home, raw):
    """Its values could make the new file unreadable, too."""
    path, _raw = _preset_file("X")
    path.write_bytes(raw)
    config.write_preset(path, "X", {"FF": 3})
    assert config.parse_preset(path.read_bytes()) == {"name": "X", "values": {"FF": 3}}


def test_versions_stay_with_their_preset(home):
    path = config.preset_path("GT3")
    config.write_preset(path, "GT3", {"FF": 1})
    _save(path, {"FF": 2})
    config.set_preset_folder(path, "Cup")
    config.set_preset_note(path, "wet")
    assert config.rename_folder("Cup", "Sprint") == 1
    path = config.rename_preset(path, "GT4")
    assert _versions(path) == [{"FF": 1}]


def test_a_version_is_restored_and_can_be_taken_back(home):
    path, raw = _preset_file()
    config.update_preset(path, "Rally", {"FF": 65}, raw)
    config.update_preset(path, "Rally", {"FF": 60, "FOR": 80}, path.read_bytes())
    latest, first = config.preset_versions(json.loads(path.read_text()))
    before = json.loads(path.read_text())
    data = config.restore_preset_version(path, path.read_bytes(), first)
    stored = json.loads(path.read_text())
    # Exactly its values: also what isn't known here, and FOR gone again
    assert stored == data and stored["values"] == RALLY["values"]
    assert _versions(path) == [before["values"], latest.values]
    for key in ("name", "folder", "note", "understeer_preset"):
        assert stored[key] == RALLY[key]
    config.restore_preset_version(path, path.read_bytes(), _newest(path))
    assert json.loads(path.read_text())["values"] == before["values"]
    assert _versions(path) == [RALLY["values"], latest.values]
    assert _no_part_files()


def test_restoring_from_a_full_list_loses_no_version(home):
    path = config.preset_path("GT3")
    config.write_preset(path, "GT3", {"FF": 0})
    for n in range(1, config.MAX_VERSIONS + 1):
        _save(path, {"FF": n})
    oldest = config.preset_versions(json.loads(path.read_text()))[-1]
    config.restore_preset_version(path, path.read_bytes(), oldest)
    assert config.read_preset(path)[1] == {"FF": 0}
    assert _versions(path) == [{"FF": n} for n in range(config.MAX_VERSIONS, 0, -1)]


def test_a_version_pushed_out_meanwhile_can_still_be_restored(home):
    """Unsaved changes saved first push the oldest one out of a full list."""
    path = config.preset_path("GT3")
    config.write_preset(path, "GT3", {"FF": 0})
    for n in range(1, config.MAX_VERSIONS + 1):
        _save(path, {"FF": n})
    oldest = config.preset_versions(json.loads(path.read_text()))[-1]
    _save(path, {"FF": 50})
    assert {"FF": 0} not in _versions(path)
    config.restore_preset_version(path, path.read_bytes(), oldest)
    assert config.read_preset(path)[1] == {"FF": 0}
    assert _versions(path)[0] == {"FF": 50} and len(_versions(path)) == config.MAX_VERSIONS


def test_restoring_stops_if_the_file_changed(home, monkeypatch):
    path = config.preset_path("GT3")
    config.write_preset(path, "GT3", {"FF": 1})
    _save(path, {"FF": 2})
    raw, version = path.read_bytes(), _newest(path)
    with pytest.raises(config.PresetConflict):
        config.restore_preset_version(path, raw + b" ", version)
    with monkeypatch.context() as m:
        def full(*_args):
            raise OSError("No space left")
        m.setattr(safe_files, "write_file", full)
        with pytest.raises(OSError):
            config.restore_preset_version(path, raw, version)
    assert path.read_bytes() == raw
    path.unlink()
    with pytest.raises(config.PresetConflict):
        config.restore_preset_version(path, raw, version)
    assert not path.exists()


@pytest.mark.parametrize("when, told", [
    (1000, 1000), (0, None), (-5, None), ("x", None), (True, None), (None, None),
    (1e300, None)])
def test_odd_entries_are_no_versions(when, told):
    history = [5, {"values": {}}, {"values": [1]}, {"replaced": when, "values": {"FF": 1}}]
    assert config.preset_versions({"history": history}) == [(3, told, {"FF": 1})]


@pytest.mark.parametrize("history", ["mine", {"a": 1}, 5])
def test_a_history_of_something_else_is_left_alone(home, history):
    path, raw = _preset_file(data={**RALLY, "history": history})
    assert config.preset_versions(RALLY | {"history": history}) == []
    config.update_preset(path, "Rally", {"FF": 65}, raw)
    stored = json.loads(path.read_text())
    assert stored["history"] == history and stored["values"]["FF"] == 65


def test_a_version_never_nests_the_file_too_deeply(home):
    """Values two levels further down must still be read with the file."""
    limit = config.MAX_PRESET_DEPTH
    for depth, kept in ((limit - 3, 1), (limit - 2, 0)):
        deep = _nested(depth - 1, "lists")
        path, raw = _preset_file(data={"name": "D", "values": {"FF": 1, "X": deep}})
        config.update_preset(path, "D", {"FF": 2}, raw)
        assert len(config.preset_versions(config.read_preset_file(path)[1])) == kept


def test_the_presets_are_read_once_for_all_that_is_shown(home, monkeypatch):
    path = config.preset_path("GT3")
    config.update_preset(path, "GT3", {"FF": 1}, config.NEW_PRESET)
    _save(path, {"FF": 2})
    config.set_preset_note(path, "Brake at 65 %")
    config.set_preset_folder(path, "BeamNG")
    config.write_preset(config.preset_path("Rally"), "Rally", {"FF": 3})
    read, real = [], config._listed
    monkeypatch.setattr(config, "_listed", lambda p: read.append(p) or real(p))
    presets = config.read_presets()
    assert presets == [
        ("GT3", path, "BeamNG", "Brake at 65 %", True),
        ("Rally", config.preset_path("Rally"), None, None, False)]
    assert config.list_presets_by_folder(presets=presets) == [
        (None, [("Rally", config.preset_path("Rally"))]), ("BeamNG", [("GT3", path)])]
    assert read == [path, config.preset_path("Rally")]
    assert config.list_presets_by_folder(presets=[]) == []      # none, not unread


# -- notes on presets ----------------------------------------------------------
def test_a_note_is_added_changed_and_taken_away(home):
    path, _raw = _preset_file(data={**RALLY, "note": None})
    config.set_preset_note(path, "  Brake at 65 %\nfor GT3  \n")
    assert config.preset_note(path) == "Brake at 65 %\nfor GT3"
    assert [p.note for p in config.read_presets()] == ["Brake at 65 %\nfor GT3"]
    # All else in the file stays, also what isn't known here
    assert json.loads(path.read_text()) == {
        **RALLY, "note": "Brake at 65 %\nfor GT3"}
    config.set_preset_note(path, " \n ")
    assert config.preset_note(path) is None and [p.note for p in config.read_presets()] == [None]
    assert "note" not in json.loads(path.read_text())
    assert _no_part_files()


@pytest.mark.parametrize("stored, note", [
    ("a\tb\r\nc\x07", "a b\nc"), ("\n\n", None), ("", None), (5, None),
    ({"by": "a newer version"}, None), ("x" * 600, "x" * config.MAX_NOTE)])
def test_an_odd_note_is_cleaned(home, stored, note):
    path, _raw = _preset_file(data={**RALLY, "note": stored})
    assert config.preset_note(path) == note


def test_a_note_stays_with_its_preset(home, monkeypatch):
    monkeypatch.setattr(config, "GAMES_FILE", config.CONFIG_DIR / "settings" / "games.json")
    path = config.preset_path("Drift")
    config.write_preset(path, "Drift", {"FF": 55})
    config.set_preset_note(path, "wet")
    config.update_preset(path, "Drift", {"FF": 60}, path.read_bytes())
    config.set_preset_folder(path, "BeamNG")
    config.write_preset(path, "Drift", {"FF": 65})      # e.g. replaced by an import
    path = config.rename_preset(path, "Drift 2")
    assert config.preset_note(path) == "wet"
    assert config.read_preset(path) == ("Drift 2", {"FF": 65})
    assert config.preset_folder(path) == "BeamNG"


def test_a_note_that_cant_be_written_changes_nothing(home, monkeypatch):
    with pytest.raises(OSError):
        config.set_preset_note(config.preset_path("Gone"), "x")
    assert not config.preset_path("Gone").exists()
    path, raw = _preset_file()
    with monkeypatch.context() as m:
        m.setattr(os, "replace", _disk_full)
        with pytest.raises(OSError):
            config.set_preset_note(path, "x")
    assert path.read_bytes() == raw
    broken = config.preset_path("Broken")
    broken.write_bytes(b'{"name": "X", "name": "Y", "values": {}}')
    with pytest.raises(ValueError):
        config.set_preset_note(broken, "x")
    assert broken.read_bytes() == b'{"name": "X", "name": "Y", "values": {}}'


def test_merged_preset_changes_nothing_given():
    old = json.loads(json.dumps(RALLY))
    values = {"FF": 1}
    merged = config.merged_preset(old, "Rally", values)
    assert old == RALLY and values == {"FF": 1}
    assert merged["values"]["FF"] == 1 and merged is not old
    assert config.merged_preset(None, "New", values) == {
        "name": "New", "values": {"FF": 1}}


@pytest.mark.parametrize("content", [
    b"{nope",                                       # no JSON
    b"",
    b"\xff\xfe{}",                                  # not UTF-8
    b'\xef\xbb\xbf{"name": "X", "values": {}}',     # UTF-8 with a BOM
    b"[1, 2]",                                      # JSON, but no preset
    b'{"name": "X", "values": [1]}',
    b"[" * 100000 + b"]" * 100000,                  # nested too deeply
    b'{"name": "X", "name": "Y", "values": {}}',    # a key twice
    b'{"name": "X", "values": {"FF": 1, "FF": 2}}',
    b'{"name": "X", "values": {}, "note": [{"a": 1, "a": 2}]}',
    b'{"name": "X", "values": {"FF": NaN}}',        # no JSON numbers
    b'{"name": "X", "values": {"FF": Infinity}}',
    b'{"name": "X", "values": {"FF": -Infinity}}',
    b'{"name": "X", "values": {"FF": 1' + b"0" * 5000 + b"}}",
])
def test_a_file_that_cant_be_read_as_a_preset_is_left_as_it_is(home, monkeypatch,
                                                               content):
    path = config.preset_path("Bad")
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    # json.loads() never gets the text nested 100000 deep (too long for the spy)
    seen, refused = _loads_spy(monkeypatch)
    with pytest.raises(ValueError):
        config.read_preset_file(path)
    with pytest.raises(ValueError):
        config.update_preset(path, "Bad", {"FF": 1}, content, "Folder")
    assert not refused
    assert path.read_bytes() == content and _no_part_files()
    assert config.get_setting("preset_folders") is None


def test_a_file_that_cant_be_read_is_left_as_it_is(home, monkeypatch):
    path, raw = _preset_file()

    def denied(self):
        raise PermissionError(13, "Permission denied")
    with monkeypatch.context() as m:
        m.setattr(config.pathlib.Path, "read_bytes", denied)
        with pytest.raises(PermissionError):
            config.read_preset_file(path)
        with pytest.raises(PermissionError):
            config.update_preset(path, "Rally", {"FF": 1}, raw)
    assert path.read_bytes() == raw


@pytest.mark.parametrize("failing", ["write", "replace"])
def test_a_failed_save_keeps_the_preset(home, monkeypatch, failing):
    path, raw = _preset_file()
    new = config.preset_path("New")
    error = OSError(errno.ENOSPC, "No space left on device")
    real_replace_file, real_replace = safe_files.replace_file, os.replace
    directory = path.parent.stat()

    def fail_write(_data):
        raise error

    @contextmanager
    def replace_file(target):
        with real_replace_file(target) as stream:
            yield SimpleNamespace(write=fail_write) if target in (path, new) else stream

    def replace(source, target, *, src_dir_fd=None, dst_dir_fd=None):
        if (target in (path.name, new.name) and src_dir_fd == dst_dir_fd
                and dst_dir_fd is not None
                and os.path.samestat(os.fstat(dst_dir_fd), directory)):
            raise error
        return real_replace(source, target, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    with monkeypatch.context() as m:
        if failing == "write":
            m.setattr(safe_files, "replace_file", replace_file)
        else:
            m.setattr(os, "replace", replace)
        with pytest.raises(OSError) as exc:
            config.update_preset(path, "Rally", {"FF": 1}, raw, "Folder")
        assert exc.value is error
        with pytest.raises(OSError) as exc:
            config.update_preset(new, "New", {"FF": 1}, config.NEW_PRESET, "Folder")
        assert exc.value is error
    assert path.read_bytes() == raw and not new.exists() and _no_part_files()
    assert config.get_setting("preset_folders") is None


def test_a_file_changed_meanwhile_is_a_conflict(home):
    path, raw = _preset_file()
    changed = raw.replace(b'"FF": 70', b'"FF": 71')
    path.write_bytes(changed)
    with pytest.raises(config.PresetConflict):
        config.update_preset(path, "Rally", {"FF": 65}, raw)
    assert path.read_bytes() == changed
    # Only fields or settings not saved here changed: a conflict all the same
    path.write_bytes(raw.replace(b'"XYZ": 5', b'"XYZ": 6'))
    with pytest.raises(config.PresetConflict):
        config.update_preset(path, "Rally", {"FF": 65}, raw)


def test_a_file_gone_meanwhile_is_a_conflict_and_not_made_again(home):
    path, raw = _preset_file()
    path.unlink()
    with pytest.raises(config.PresetConflict):
        config.update_preset(path, "Rally", {"FF": 65}, raw)
    assert not path.exists() and _no_part_files()


def test_a_new_preset_is_never_written_over_a_file(home, tmp_path):
    path, raw = _preset_file()
    with pytest.raises(config.PresetConflict):
        config.update_preset(path, "Rally", {"FF": 65}, config.NEW_PRESET)
    assert path.read_bytes() == raw
    link = config.preset_path("Link")
    link.symlink_to(tmp_path / "nowhere")           # dangling: there all the same
    with pytest.raises(config.PresetConflict):
        config.update_preset(link, "Link", {"FF": 65}, config.NEW_PRESET)
    assert link.is_symlink() and not (tmp_path / "nowhere").exists()


@pytest.mark.parametrize("expected", [None, "text", config.KEEP])
def test_saving_is_told_what_the_file_holds(home, expected):
    """No default and no guess: a new file, or the bytes read before."""
    path, raw = _preset_file()
    with pytest.raises(TypeError):
        config.update_preset(path, "Rally", {"FF": 65}, expected)
    assert path.read_bytes() == raw


def _never_written(written):
    """A stand-in for safe_files.write_file that only records being called."""
    def write_file(*args, **kwargs):
        written.append(args)
    return write_file


@pytest.mark.parametrize("number", [b"1e400", b"-1e400", b"1E+999"])
@pytest.mark.parametrize("where", ["values", "other field"])
def test_a_number_too_big_for_a_float_is_left_as_it_is(home, monkeypatch, number, where):
    """Valid JSON, but no float can hold it: it couldn't be written again."""
    content = (b'{"name": "Big", "values": {"FF": ' + number + b'}}'
               if where == "values" else
               b'{"name": "Big", "values": {"FF": 1}, "note": [' + number + b']}')
    path = config.preset_path("Big")
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    written = []
    monkeypatch.setattr(safe_files, "write_file", _never_written(written))
    with pytest.raises(ValueError):
        config.read_preset_file(path)
    with pytest.raises(ValueError):
        config.update_preset(path, "Big", {"FF": 2}, content, "Folder")
    assert not written and path.read_bytes() == content and _no_part_files()
    assert config.get_setting("preset_folders") is None


def test_fractions_are_kept_as_floats(home):
    """Kept as data, not as written: 2.50e3 comes back as 2500.0."""
    content = b'{"name": "F", "values": {"FF": 1}, "note": [0.5, 2.50e3, 1e-400]}'
    path = config.preset_path("F")
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    config.update_preset(path, "F", {"FF": 2}, content)
    assert json.loads(path.read_text())["note"] == [0.5, 2500.0, 0.0]


@pytest.mark.parametrize("error", [RecursionError, ValueError])
def test_a_preset_that_cant_be_written_is_left_as_it_is(home, monkeypatch, error):
    """Turning it into text fails (e.g. nested too deeply to be written,
    whatever the Python version): told as a ValueError, before anything
    is written."""
    path, raw = _preset_file()
    new = config.preset_path("New")
    written = []

    def dumps(*args, **kwargs):
        raise error("made to fail here")
    with monkeypatch.context() as m:
        m.setattr(safe_files, "write_file", _never_written(written))
        m.setattr(config.json, "dumps", dumps)
        with pytest.raises(ValueError):
            config.update_preset(path, "Rally", {"FF": 65}, raw, "Folder")
        with pytest.raises(ValueError):
            config.update_preset(new, "New", {"FF": 65}, config.NEW_PRESET, "Folder")
    assert not written and path.read_bytes() == raw and not new.exists()
    assert _no_part_files() and config.get_setting("preset_folders") is None


# -- renaming a preset (rename_preset) -------------------------------------------
# The preset Rally (RALLY: fields and settings this version can't show)
# is renamed to Stage. Each case checks every file of the config folder:
# what must be there with which bytes, and that nothing else is.
STAGE = dict(RALLY, name="Stage")
GAMES = [{"game": "steam:1", "name": "A", "preset": "Rally.json", "auto": True,
          "x-field": {"of": "another version"}},
         {"game": "steam:2", "name": "B", "preset": "Other.json", "auto": False},
         "not a game", {"no game": 1, "preset": "Rally.json"},
         {"game": 5, "preset": "Rally.json"},
         {"game": "steam:3", "preset": "Rally.json", "cover": "c.png"}]


@pytest.fixture
def games(home, monkeypatch):
    """The path of games.json in the temporary home."""
    path = config.CONFIG_DIR / "settings" / "games.json"
    monkeypatch.setattr(config, "GAMES_FILE", path)
    return path


def _games_file(games, entries=GAMES):
    """games.json holding entries; its bytes."""
    games.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(entries, indent=2).encode()
    games.write_bytes(raw)
    return raw


def _moved(entries, old="Rally.json", new="Stage.json"):
    """entries as renaming leaves them: only the games using old (as
    load_games() reads them) use new."""
    return [dict(g, preset=new) if isinstance(g, dict) and isinstance(g.get("game"), str)
            and g.get("preset") == old else g for g in entries]


def _files():
    """{path in the config folder: bytes, or ("link", target)} of all."""
    out = {}
    for p in sorted(config.CONFIG_DIR.rglob("*")):
        rel = str(p.relative_to(config.CONFIG_DIR))
        if p.is_symlink():
            out[rel] = ("link", os.readlink(p))
        elif p.is_file():
            out[rel] = p.read_bytes()
    return out


def _stage_bytes(data=STAGE):
    return json.dumps(data, indent=2).encode()


def _setup(games, entries=GAMES, data=RALLY):
    """Rally (and games.json holding entries, unless None) and app.json;
    (old path, its bytes, the new path, all files)."""
    old, raw = _preset_file("Rally", data)
    if entries is not None:
        _games_file(games, entries)
    config.set_setting("language", "de")
    return old, raw, config.preset_path("Stage"), _files()


def _temps():
    return sorted(p.name for p in config.CONFIG_DIR.glob(".understeer-rename-*"))


def _before_checks(monkeypatch, *actions):
    """actions[i]() runs right before the i-th check of renaming between
    its steps (with games to update: V2, then V3; else V3 only)."""
    real = config._Rename._changed
    seen = []

    def changed(self, games):
        index = len(seen)
        seen.append(index)
        if index < len(actions) and actions[index] is not None:
            actions[index]()
        return real(self, games)
    monkeypatch.setattr(config._Rename, "_changed", changed)


def _write_fails_for(monkeypatch, target, meanwhile=None):
    """safe_files.write_file fails for target, after meanwhile(); the rest is
    written as before."""
    real = safe_files.write_file

    def write_file(path, data):
        if pathlib.Path(path) == target:
            if meanwhile is not None:
                meanwhile()
            raise OSError(28, "No space left on device")
        return real(path, data)
    monkeypatch.setattr(safe_files, "write_file", write_file)


def _unlink_fails_for(monkeypatch, wanted, error=None):
    """Path.unlink fails for the files wanted(path) says; error: what it
    raises (default: permission denied) or a callable run instead."""
    real = pathlib.Path.unlink

    def unlink(self, *args, **kwargs):
        if wanted(self):
            if callable(error):
                return error(self)
            raise OSError(13, "Permission denied")
        return real(self, *args, **kwargs)
    monkeypatch.setattr(config.pathlib.Path, "unlink", unlink)


def _replace_with(path, content):
    """Another file (another inode) with content at path, as a program
    writing it anew would leave it."""
    other = path.with_name("elsewhere.bin")
    other.write_bytes(content)
    os.replace(other, path)


def _incomplete(error, new_file, games, old_file, temp_left=None, seen="as_read"):
    """PresetRenameIncomplete as expected: games what renaming did to
    games.json, seen what it holds as seen last (games_seen)."""
    e = error.value
    return ((e.new_file, e.games, e.games_seen, e.old_file, e.temp_left)
            == (new_file, games, seen, old_file, temp_left)
            and e.new_path == config.preset_path("Stage"))


def test_rename_keeps_all_but_the_name_and_moves_the_games(games):
    """P1, P3, P4, P18, P19, P22: only the name changes in the file, only
    the games using it (as load_games() reads them) in games.json; all
    else stays, app.json too. The new file has the mode of the temporary
    file it was made as (0600, E1); no temporary file stays."""
    old, raw, new, before = _setup(games)
    assert config.rename_preset(old, "Stage") == new
    after = _files()
    assert not old.exists() and after.pop("Stage.json") == _stage_bytes()
    assert after.pop("settings/games.json") == json.dumps(_moved(GAMES), indent=2).encode()
    del before["Rally.json"], before["settings/games.json"]
    assert after == before                          # app.json and all else
    assert stat.S_IMODE(new.stat().st_mode) == 0o600
    assert not _temps() and _no_part_files()
    assert config.get_setting("preset_folders") is None
    assert [g["preset"] for g in config.load_games()] == ["Stage.json", "Other.json",
                                                          "Stage.json"]


@pytest.mark.parametrize("folder", ["  Beam \n", "x" * 100, 5, None])
def test_rename_keeps_the_folder_as_it_is_in_the_file(games, folder):
    """P18: the raw folder stays, not cleaned or added to the folders."""
    data = dict(RALLY, folder=folder)
    old, raw, new, before = _setup(games, data=data)
    config.rename_preset(old, "Stage")
    assert config.parse_preset(new.read_bytes()) == dict(data, name="Stage")
    assert config.get_setting("preset_folders") is None


@pytest.mark.parametrize("entries", [[], [GAMES[1], "x"], None])
def test_rename_writes_no_games_file_without_games_using_it(games, monkeypatch, entries):
    """P2, P5, P36: games.json without a game using the preset (or not
    there) isn't written, nor made."""
    old, raw, new, before = _setup(games, entries)
    written = []
    real = safe_files.write_file
    monkeypatch.setattr(safe_files, "write_file",
                        lambda p, d: written.append(p) or real(p, d))
    assert config.rename_preset(old, "Stage") == new
    after = _files()
    assert not written and after.pop("Stage.json") == _stage_bytes()
    del before["Rally.json"]
    assert after == before
    assert games.exists() == (entries is not None)


# A game using Rally.json beside lists 65 levels deep (with the list of games)
DEEP_BESIDE_A_GAME = (b'[{"game": "steam:1", "preset": "Rally.json"}, '
                      + b"[" * 64 + b"]" * 64 + b"]")


@pytest.mark.parametrize("content", [
    b"", b"{nope", b"{}", b'"x"', b"\xff[]", b'[{"game": "a", "game": "b"}]',
    b"[NaN]", b"[Infinity]", b"[1e400]",
    pytest.param(b"[" * 100000 + b"]" * 100000, id="nested-100000"),
    pytest.param(DEEP_BESIDE_A_GAME, id="too-deep-beside-a-game")])
def test_rename_stops_on_a_games_file_it_cant_read(games, content):
    """P6, P29, E4: games.json damaged (also empty), no list, keys twice,
    NaN, numbers too big, nested too deeply: GamesFileError, nothing
    changed; a missing one is no error (above)."""
    old, raw, new, before = _setup(games, entries=None)
    games.parent.mkdir(parents=True, exist_ok=True)
    games.write_bytes(content)
    before = _files()
    with pytest.raises(config.GamesFileError):
        config.rename_preset(old, "Stage")
    assert _files() == before and not _temps()


# -- how deep games.json may be nested (MAX_GAMES_DEPTH) ------------------------
# The depth is counted before json.loads() reads the text, so the result is
# the same on every Python: where json.loads() gives up depends on the stack.

def _loads_spy(monkeypatch, refused_texts=()):
    """json.loads, as config uses it, watched: (the lengths of the texts it
    read, the lengths of those it was given but must not read). A text of
    refused_texts, or one too long to be plainly harmless, fails the test
    right away without being read: never parsed while nested too deeply."""
    real = json.loads
    seen, refused = [], []

    def loads(text, *args, **kwargs):
        if len(text) > 10000 or any(text == t for t in refused_texts):
            refused.append(len(text))
            raise AssertionError(f"json.loads was given a text it must not "
                                 f"read ({len(text)} characters)")
        seen.append(len(text))
        return real(text, *args, **kwargs)
    monkeypatch.setattr(config.json, "loads", loads)
    return seen, refused


def _nest(value, times):
    """value in times lists, each in the next."""
    for _ in range(times):
        value = [value]
    return value


def _nested(depth, kind):
    """A list of games (depth 1) holding lists, objects or both in turns,
    depth levels in all; built as data, not counted."""
    value = 1
    for level in range(depth - 1, 0, -1):      # the innermost first
        if kind == "objects" or (kind == "mixed" and level % 2 == 0):
            value = {"a": value}
        else:
            value = [value]
    return [value]


@pytest.mark.parametrize("kind", ["lists", "objects", "mixed"])
@pytest.mark.parametrize("depth", [63, 64, 65])
def test_games_file_nesting_limit(monkeypatch, kind, depth):
    """Up to 64 levels (the list of games counted) are read as they are;
    65 are refused before json.loads() is given them."""
    value = _nested(depth, kind)
    text = json.dumps(value)
    assert text.count("[") + text.count("{") == depth     # built as meant
    seen, refused = _loads_spy(monkeypatch, [text] if depth > 64 else [])
    if depth <= 64:
        assert config._games_parse(text.encode()) == value
        assert seen == [len(text)]
    else:
        with pytest.raises(config.GamesFileError, match="nested too deeply"):
            config._games_parse(text.encode())
        assert seen == []
    assert not refused


@pytest.mark.parametrize("fragment, levels, inner", [
    ('["' + "[{" * 100 + '", "]}"]', 1, ["[{" * 100, "]}"]),
    ('[{"' + "[{" * 100 + '": 1, "]": "}"}]', 2, [{"[{" * 100: 1, "]": "}"}]),
    (r'["a\"[[[\"b", "\"{"]', 1, ['a"[[["b', '"{']),
    (r'["\\", "\\\"[[", "x\\\\", "\\\\\"]"]', 1, ["\\", '\\"[[', "x\\\\", '\\\\"]']),
    ('["' + chr(92) + "u005b" + chr(92) + "u007b" + chr(92) + "u0022" + chr(92)
     + "u005c" + '", "' + chr(92) + "u00e4" + chr(92) + "u005d" + '"]',
     1, ['[{"\\', "ä]"]),
], ids=["in-values", "in-keys", "escaped-quotes", "backslashes", "unicode-escapes"])
def test_games_file_brackets_in_strings_dont_count(monkeypatch, fragment, levels, inner):
    """fragment (levels deep, its strings full of brackets) in lists up to
    64 levels: read, each string as it was written."""
    outer = 64 - levels
    text = "[" * outer + fragment + "]" * outer
    seen, refused = _loads_spy(monkeypatch)
    assert config._games_parse(text.encode()) == _nest(inner, outer)
    assert seen == [len(text)] and not refused


@pytest.mark.parametrize("string, value", [
    (r'"a\\\\"', "a\\\\"),          # backslashes in pairs, then the end
    (r'"a\"b"', 'a"b'),             # a quote escaped, then the end
    ('"' + chr(92) + "u0022" + '"', '"'),   # a quote as the JSON escape u0022
], ids=["even-backslashes", "escaped-quote", "unicode-quote"])
def test_games_file_nesting_after_a_string_still_counts(monkeypatch, string, value):
    """After a string that ended, the lists count again: 64 levels in all
    are read, 65 refused (both JSON but for the depth)."""
    def text(lists):
        return "[" + string + ", " + "[" * lists + "]" * lists + "]"
    seen, refused = _loads_spy(monkeypatch, [text(64)])
    assert config._games_parse(text(63).encode()) == [value, _nest([], 62)]
    with pytest.raises(config.GamesFileError, match="nested too deeply"):
        config._games_parse(text(64).encode())
    assert seen == [len(text(63))] and not refused


@pytest.mark.parametrize("text, error", [
    ("]" * 10 + "[" * 100000, "nested too deeply"),
    ("[}" + "[" * 100000 + "]" * 100000, "nested too deeply"),
    (r'["\x", ' + "[" * 64 + "]" * 64 + "]", "nested too deeply"),
    ('["' + "[{" * 100, "can't be read"),
    ("[" * 10, "can't be read"),
], ids=["closed-too-often", "wrong-pairs", "bad-escape", "open-string", "open-lists"])
def test_games_file_broken_json_hides_no_nesting(monkeypatch, text, error):
    """Broken JSON is refused: nested too deeply (also after brackets closed
    too often or wrongly paired, or a bad escape) before json.loads() is
    given it; else by json.loads() itself, as before."""
    deep = error == "nested too deeply"
    seen, refused = _loads_spy(monkeypatch, [text] if deep else [])
    with pytest.raises(config.GamesFileError, match=error):
        config._games_parse(text.encode())
    assert seen == ([] if deep else [len(text)]) and not refused


def test_games_file_recursion_error_is_still_a_games_file_error(monkeypatch):
    """Where json.loads() gives up with RecursionError within the limit,
    it is still a GamesFileError."""
    def too_deep(*args, **kwargs):
        raise RecursionError("maximum recursion depth exceeded")
    monkeypatch.setattr(config.json, "loads", too_deep)
    with pytest.raises(config.GamesFileError, match="nested too deeply"):
        config._games_parse(b'[{"game": "steam:1"}]')


@pytest.mark.parametrize("content", [
    pytest.param(b"[" * 100000 + b"]" * 100000, id="nested-100000"),
    pytest.param(DEEP_BESIDE_A_GAME, id="too-deep-beside-a-game")])
def test_rename_never_gives_json_a_games_file_nested_too_deeply(games, monkeypatch,
                                                                content):
    """E4: games.json nested too deeply never reaches json.loads(); the
    preset is still read with it. GamesFileError, nothing changed."""
    old, raw, new, before = _setup(games, entries=None)
    games.parent.mkdir(parents=True, exist_ok=True)
    games.write_bytes(content)
    before = _files()
    seen, refused = _loads_spy(monkeypatch, [content.decode()])
    with pytest.raises(config.GamesFileError, match="nested too deeply"):
        config.rename_preset(old, "Stage")
    assert seen and not refused             # the preset only
    assert _files() == before and not _temps()


@pytest.mark.parametrize("used", [True, False], ids=["a-game-uses-it", "no-game-uses-it"])
def test_rename_reads_a_games_file_nested_up_to_the_limit(games, used):
    """games.json 64 levels deep is no error: the game using the preset
    uses the new file, the deep entry stays; without one, games.json
    stays as it is, byte for byte."""
    entries = [GAMES[0] if used else GAMES[1], _nest([], 62)]  # 63 lists in it
    old, raw, new, before = _setup(games, entries)
    games_raw = games.read_bytes()
    assert games_raw.count(b"[") == 64                  # no brackets in strings
    assert config.rename_preset(old, "Stage") == new
    if used:
        assert json.loads(games.read_bytes()) == _moved(entries)
    else:
        assert games.read_bytes() == games_raw
    assert not old.exists() and new.read_bytes() == _stage_bytes()


# -- how deep a preset file may be nested (MAX_PRESET_DEPTH) --------------------
# Counted as for games.json, before json.loads() reads the text: the preset
# object is level 1, its "values" and "note" level 2, what is in them level 3.

def _depth(value):
    """How deep lists and objects are nested in value, counted on the data
    (not the text, not as config counts): one holding no other is 1, a
    scalar 0; keys don't count."""
    if isinstance(value, dict):
        value = list(value.values())
    elif not isinstance(value, list):
        return 0
    return 1 + max(map(_depth, value), default=0)


def _deep_preset(depth, kind, where):
    """(data, compact text) of a preset depth levels deep in all: lists,
    objects or both in turns (_nested()) as its "note" or as the unknown
    entry "x-deep" of its values; FF and XYZ beside it."""
    data = {"name": "Deep", "values": {"FF": 65, "XYZ": 5}}
    if where == "note":
        data["note"] = _nested(depth - 1, kind)
    else:
        data["values"]["x-deep"] = _nested(depth - 2, kind)
    return data, json.dumps(data)


def _deep_rally():
    """Rally 64 levels deep twice, side by side: in its note (objects) and
    as the unknown entry "x-deep" of its values (both in turns), beside
    XYZ (unknown) and FF. Built anew on each call."""
    return {"name": "Rally", "folder": "WRC",
            "values": {"FF": 70, "XYZ": 5, "x-deep": _nested(62, "mixed")},
            "note": _nested(63, "objects")}


@pytest.mark.parametrize("depth", [63, 64, 65])
@pytest.mark.parametrize("kind, where", [
    ("lists", "note"), ("objects", "note"), ("mixed", "note"), ("mixed", "values")])
def test_preset_nesting_limit(monkeypatch, depth, kind, where):
    """Up to 64 levels (the preset counted) are read as they are, deep
    data in the note or in an unknown entry of the values; 65 are refused
    before json.loads() is given them."""
    data, text = _deep_preset(depth, kind, where)
    assert _depth(data) == depth                            # built as meant
    # One line of lists or objects; the preset and its values beside it
    assert text.count("[") + text.count("{") == (depth + 1 if where == "note"
                                                 else depth)
    seen, refused = _loads_spy(monkeypatch, [text] if depth > 64 else [])
    if depth <= 64:
        assert config.parse_preset(text.encode()) == data
        assert seen == [len(text)]
    else:
        with pytest.raises(ValueError, match="nested too deeply to be a preset"):
            config.parse_preset(text.encode())
        assert seen == []
    assert not refused


def _string_preset(lists):
    """(text, data) of a preset with brackets, quotes and backslashes in
    its strings (in the key of an unknown entry of its values, in a string
    of its note; some written as JSON escapes), then lists lists in each
    other in its note: 2 + lists levels deep in all. The data it is to be
    read as is built apart from the text."""
    bs = chr(92)                    # a backslash, not typed as one
    key = "x-" + "[{" * 50 + bs + '"' + "]"
    string = ("[{" * 50 + bs + '"' + bs + bs + bs + "u0022" + bs + "u005b"
              + bs + "u007b" + "}]")
    text = ('{"name": "S", "values": {"FF": 65, "' + key + '": 5}, "note": ["'
            + string + '", ' + "[" * lists + "]" * lists + "]}")
    data = {"name": "S", "values": {"FF": 65, "x-" + "[{" * 50 + '"]': 5},
            "note": ["[{" * 50 + '"' + bs + '"' + "[{" + "}]",
                     _nest([], lists - 1)]}
    return text, data


@pytest.mark.parametrize("lists", [62, 63], ids=["64-levels", "65-levels"])
def test_preset_brackets_in_strings_dont_count(monkeypatch, lists):
    """Brackets in strings (keys too), escaped quotes, backslashes and
    unicode escapes don't count; the lists after the string do: 64 levels
    in all are read, each string as it was written, 65 refused."""
    text, data = _string_preset(lists)
    bs = chr(92)
    assert text.count(bs + "u00") == 3 and bs + "u0022" in text   # escapes kept
    assert _depth(data) == 2 + lists                        # built as meant
    seen, refused = _loads_spy(monkeypatch, [text] if lists > 62 else [])
    if lists == 62:
        assert config.parse_preset(text.encode()) == data
        assert seen == [len(text)]
    else:
        with pytest.raises(ValueError, match="nested too deeply to be a preset"):
            config.parse_preset(text.encode())
        assert seen == []
    assert not refused


@pytest.mark.parametrize("content", [
    pytest.param(b"[" * 100000 + b"]" * 100000, id="nested-100000"),
    pytest.param(_deep_preset(65, "mixed", "note")[1].encode(),
                 id="too-deep-in-a-note")])
def test_parse_preset_never_gives_json_a_text_nested_too_deeply(monkeypatch, content):
    """Nested too deeply: ValueError, with the file name, before
    json.loads() is given the text."""
    seen, refused = _loads_spy(monkeypatch, [content.decode()])
    with pytest.raises(ValueError,
                       match="Deep.json is nested too deeply to be a preset"):
        config.parse_preset(content, "Deep.json")
    assert seen == [] and not refused


def test_preset_recursion_error_is_still_a_value_error(monkeypatch):
    """Where json.loads() gives up with RecursionError within the limit,
    it is still the ValueError it was, without the RecursionError."""
    calls = []

    def too_deep(*args, **kwargs):
        calls.append(args[0])
        raise RecursionError("maximum recursion depth exceeded")
    monkeypatch.setattr(config.json, "loads", too_deep)
    with pytest.raises(ValueError) as e:
        config.parse_preset(b'{"name": "Small", "values": {"FF": 65}}', "Small.json")
    assert type(e.value) is ValueError
    assert str(e.value) == "Small.json is nested too deeply to be a preset"
    assert e.value.__cause__ is None and e.value.__suppress_context__
    assert len(calls) == 1                      # given to json.loads(), once


@pytest.mark.parametrize("where", ["note", "values"])
def test_update_preset_leaves_a_preset_nested_too_deeply_as_it_is(games, monkeypatch,
                                                                  where):
    """65 levels in the note or an unknown entry of the values: ValueError
    before json.loads() is given it; nothing written, no file changed or
    made (games.json, app.json, folders)."""
    old, raw, new, before = _setup(games)
    data, text = _deep_preset(65, "mixed", where)
    content = text.encode()
    old.write_bytes(content)
    before = _files()
    seen, refused = _loads_spy(monkeypatch, [text])
    with pytest.raises(ValueError,
                       match="Rally.json is nested too deeply to be a preset"):
        config.update_preset(old, "Rally", {"FF": 70}, content, "Folder")
    assert seen == [] and not refused
    assert _files() == before and _no_part_files() and not new.exists()
    assert config.get_setting("preset_folders") is None


def test_update_preset_keeps_a_preset_nested_up_to_the_limit(games):
    """64 levels, twice side by side: only FF changes, the deep note, the
    deep unknown entry and XYZ stay; no other file changes."""
    data = _deep_rally()
    assert _depth(data) == 64                               # built as meant
    assert _depth(data["note"]) == _depth(data["values"]) == 63
    old, raw, new, before = _setup(games)
    content = json.dumps(data).encode()                     # compact
    old.write_bytes(content)
    before = _files()
    written = config.update_preset(old, "Rally", {"FF": 65}, content)
    expected = {"name": "Rally", "folder": "WRC",
                "values": {"FF": 65, "XYZ": 5, "x-deep": _nested(62, "mixed")},
                "note": _nested(63, "objects")}
    assert written == expected
    after = _files()
    assert after.pop("Rally.json") == json.dumps(expected, indent=2).encode()
    del before["Rally.json"]
    assert after == before and _no_part_files()


def test_rename_leaves_a_preset_nested_too_deeply_as_it_is(games, monkeypatch):
    """65 levels in the note: ValueError before json.loads() is given it;
    no file changed or made, games.json (with a game using it) and
    app.json too."""
    old, raw, new, before = _setup(games)
    data, text = _deep_preset(65, "mixed", "note")
    old.write_bytes(text.encode())
    before = _files()
    seen, refused = _loads_spy(monkeypatch, [text])
    with pytest.raises(ValueError,
                       match="Rally.json is nested too deeply to be a preset"):
        config.rename_preset(old, "Stage")
    assert seen == [] and not refused
    assert _files() == before and not _temps() and _no_part_files()
    assert not new.exists()


@pytest.mark.parametrize("used", [True, False], ids=["a-game-uses-it", "no-game-uses-it"])
def test_rename_keeps_a_preset_nested_up_to_the_limit(games, used):
    """64 levels, twice side by side: only the name changes, both deep
    entries, XYZ and FF stay; the game using it uses the new file, without
    one games.json stays as it is, byte for byte; nothing else changes."""
    data = _deep_rally()
    assert _depth(data) == 64                               # built as meant
    assert _depth(data["note"]) == _depth(data["values"]) == 63
    entries = GAMES if used else [GAMES[1], "x"]
    old, raw, new, before = _setup(games, entries)
    old.write_bytes(json.dumps(data).encode())              # compact
    before = _files()
    assert config.rename_preset(old, "Stage") == new
    expected = {"name": "Stage", "folder": "WRC",
                "values": {"FF": 70, "XYZ": 5, "x-deep": _nested(62, "mixed")},
                "note": _nested(63, "objects")}
    after = _files()
    assert after.pop("Stage.json") == json.dumps(expected, indent=2).encode()
    if used:
        assert (after.pop("settings/games.json")
                == json.dumps(_moved(GAMES), indent=2).encode())
    else:
        assert after.pop("settings/games.json") == before["settings/games.json"]
    del before["Rally.json"], before["settings/games.json"]
    assert after == before                                  # app.json and all else
    assert not old.exists() and not _temps() and _no_part_files()


def test_rename_stops_on_a_games_file_that_isnt_a_file(games):
    """P7: games.json there, but not readable as a file."""
    old, raw, new, before = _setup(games, entries=None)
    games.mkdir(parents=True)
    with pytest.raises(config.GamesFileError):
        config.rename_preset(old, "Stage")
    assert _files() == before and games.is_dir() and not _temps()


@pytest.mark.parametrize("content", [
    b"\xff", b'{"name": "Rally", "name": "X", "values": {}}',
    b'{"name": "Rally", "values": {"FF": NaN}}', b'{"values": {"FF": 1e400}}',
    b"[" * 100000 + b"]" * 100000, b"[1]"])
def test_rename_reads_the_preset_strictly(games, monkeypatch, content):
    """P20: a file that can't be read as a preset: ValueError, nothing
    changed."""
    old, raw, new, before = _setup(games)
    old.write_bytes(content)
    before = _files()
    # json.loads() never gets the text nested 100000 deep (too long for the spy)
    seen, refused = _loads_spy(monkeypatch)
    with pytest.raises(ValueError):
        config.rename_preset(old, "Stage")
    assert not refused
    assert _files() == before and not _temps()


@pytest.mark.parametrize("error", [RecursionError, ValueError])
def test_rename_turns_all_into_text_first(games, monkeypatch, error):
    """P21: the new file can't be written as text: ValueError, before any
    file is made."""
    old, raw, new, before = _setup(games)

    def dumps(*args, **kwargs):
        raise error("made to fail here")
    with monkeypatch.context() as m:
        m.setattr(config.json, "dumps", dumps)
        with pytest.raises(ValueError):
            config.rename_preset(old, "Stage")
    assert _files() == before and not _temps()


def test_rename_never_writes_over_a_file_there(games, tmp_path, monkeypatch):
    """P15: a file of the new name, or a symlink pointing nowhere:
    FileExistsError, both left as they are; also one made right before
    the link, which never replaces it."""
    old, raw, new, before = _setup(games)
    new.write_bytes(b"theirs")
    with pytest.raises(FileExistsError):
        config.rename_preset(old, "Stage")
    assert new.read_bytes() == b"theirs" and old.read_bytes() == raw
    new.unlink()
    new.symlink_to(tmp_path / "nowhere")
    with pytest.raises(FileExistsError):
        config.rename_preset(old, "Stage")
    assert new.is_symlink() and not (tmp_path / "nowhere").exists()
    new.unlink()
    real = os.link

    def link(src, dst, **kwargs):
        pathlib.Path(dst).write_bytes(b"made meanwhile")
        return real(src, dst, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(config.os, "link", link)
        with pytest.raises(FileExistsError):
            config.rename_preset(old, "Stage")
    assert new.read_bytes() == b"made meanwhile" and old.read_bytes() == raw
    assert not _temps()


@pytest.mark.parametrize("error", [OSError(1, "Operation not permitted"),
                                   OSError(28, "No space left on device")])
def test_rename_without_hard_links_changes_nothing(games, monkeypatch, error):
    """P9: the link can't be made (e.g. a file system without hard links):
    the error, nothing changed, no temporary file, no other way tried."""
    old, raw, new, before = _setup(games)

    def link(src, dst, **kwargs):
        raise error
    with monkeypatch.context() as m:
        m.setattr(config.os, "link", link)
        with pytest.raises(OSError) as e:
            config.rename_preset(old, "Stage")
    assert e.value is error and not isinstance(e.value, config.PresetRenameIncomplete)
    assert _files() == before and not _temps()


def _write_fails_for_temp(m, made):
    """os.write fails for the temporary file of renaming (its descriptor
    recorded in made), and only for it."""
    real_mkstemp, real_write = config.tempfile.mkstemp, os.write

    def mkstemp(**kwargs):
        fd, name = real_mkstemp(**kwargs)
        made.append((fd, name, kwargs))
        return fd, name

    def write(fd, data):
        if made and fd == made[-1][0]:
            raise OSError(28, "No space left on device")
        return real_write(fd, data)
    m.setattr(config.tempfile, "mkstemp", mkstemp)
    m.setattr(config.os, "write", write)


def test_rename_cleans_up_the_temporary_file_of_a_failed_write(games, monkeypatch):
    """P8, P22: writing the temporary file fails: the error, it is gone,
    nothing changed. It was made in the folder of the presets, with a
    name no preset has."""
    old, raw, new, before = _setup(games)
    made = []
    with monkeypatch.context() as m:
        _write_fails_for_temp(m, made)
        with pytest.raises(OSError) as e:
            config.rename_preset(old, "Stage")
    assert e.value.errno == 28 and not isinstance(e.value, config.PresetRenameIncomplete)
    assert made[0][2] == {"dir": config.CONFIG_DIR, "prefix": ".understeer-rename-",
                          "suffix": ".tmp"}
    assert not made[0][1].endswith(".json")
    assert _files() == before and not _temps()


def test_rename_tells_a_temporary_file_it_couldnt_remove(games, monkeypatch):
    """Writing the temporary file fails and it can't be removed: not
    "nothing changed", but PresetRenameIncomplete with the file left."""
    old, raw, new, before = _setup(games)
    made = []
    with monkeypatch.context() as m:
        _write_fails_for_temp(m, made)
        _unlink_fails_for(m, lambda p: p.name.startswith(".understeer-rename-"))
        with pytest.raises(config.PresetRenameIncomplete) as e:
            config.rename_preset(old, "Stage")
    temp = pathlib.Path(made[0][1])
    assert _incomplete(e, "none", "unchanged", "kept", temp) and not e.value.undone
    assert "No space left" in e.value.reason
    after = _files()
    assert after.pop(temp.name) == b"" and after == before


def test_rename_leaves_a_foreign_temporary_file_alone(games, monkeypatch):
    """P23: files of others are never touched, also one of the same kind
    of name; and the temporary file replaced by another program before
    it is removed stays as that one."""
    old, raw, new, before = _setup(games)
    for name in ("Stage.json.part", "Rally.json.part", ".understeer-rename-theirs.tmp"):
        (config.CONFIG_DIR / name).write_bytes(b"theirs")
    config.rename_preset(old, "Stage")
    after = _files()
    assert all(after[n] == b"theirs" for n in ("Stage.json.part", "Rally.json.part",
                                                ".understeer-rename-theirs.tmp"))
    # The temporary file replaced, then the link fails: theirs stays
    old, raw = _preset_file("Rally")
    new.unlink()
    swapped = []

    def link(src, dst, **kwargs):
        _replace_with(pathlib.Path(src), b"another program's")
        swapped.append(pathlib.Path(src))
        raise OSError(1, "Operation not permitted")
    with monkeypatch.context() as m:
        m.setattr(config.os, "link", link)
        with pytest.raises(OSError):
            config.rename_preset(old, "Stage")
    assert swapped[0].read_bytes() == b"another program's"
    assert old.read_bytes() == raw and not new.exists()


def test_rename_stops_if_the_temporary_file_stays(games, monkeypatch):
    """P24, E3: linked, but the temporary file can't be removed: nothing
    more is done; the new file is taken away again (all as before), the
    temporary file told as left."""
    old, raw, new, before = _setup(games)
    with monkeypatch.context() as m:
        _unlink_fails_for(m, lambda p: p.name.startswith(".understeer-rename-"))
        with pytest.raises(config.PresetRenameIncomplete) as e:
            config.rename_preset(old, "Stage")
    temp = e.value.temp_left
    assert _incomplete(e, "removed", "unchanged", "kept", temp) and not e.value.undone
    assert temp is not None and temp.read_bytes() == _stage_bytes()
    after = _files()
    assert after.pop(temp.name) == _stage_bytes() and after == before


def _watch_rename_steps(m, fails=None):
    """The steps of renaming that change or sync files, in order: ("sync",
    what), ("link", new name), ("replace", name), ("unlink", name), what
    being "temp" (the new file), "presets", "settings" or "games" (the
    temporary file of games.json). fails: the sync that fails."""
    steps = []
    real_fsync, real_link = os.fsync, os.link
    real_replace, real_unlink = os.replace, pathlib.Path.unlink

    def fsync(fd):
        path = pathlib.Path(os.readlink(f"/proc/self/fd/{fd}"))
        what = ("temp" if path.name.startswith(".understeer-rename-") else
                "games" if path.name.startswith(".understeer-write-") else
                {config.CONFIG_DIR.resolve(): "presets",
                 config.GAMES_FILE.parent.resolve(): "settings"}[path])
        steps.append(("sync", what))
        if what == fails:
            raise OSError(5, "Input/output error")
        return real_fsync(fd)

    def link(src, dst, **kwargs):
        steps.append(("link", pathlib.Path(dst).name))
        return real_link(src, dst, **kwargs)

    def replace(src, dst, **kwargs):
        steps.append(("replace", pathlib.Path(dst).name))
        return real_replace(src, dst, **kwargs)

    def unlink(self, *args, **kwargs):
        steps.append(("unlink", "temp" if self.name.startswith(".understeer-rename-")
                      else self.name))
        return real_unlink(self, *args, **kwargs)
    m.setattr(config.os, "fsync", fsync)
    m.setattr(config.os, "link", link)
    m.setattr(config.os, "replace", replace)
    m.setattr(config.pathlib.Path, "unlink", unlink)
    return steps


@pytest.mark.parametrize("entries", [GAMES, None])
def test_rename_removes_the_old_file_only_once_all_else_is_durable(
        games, monkeypatch, entries):
    """The new file is synced before it gets its name, its folder after
    that, games.json and its folder next; the old file is removed last, so
    a power failure never leaves the preset without a whole file."""
    old, raw, new, before = _setup(games, entries)
    with monkeypatch.context() as m:
        steps = _watch_rename_steps(m)
        assert config.rename_preset(old, "Stage") == new
    assert steps == [
        ("sync", "temp"), ("link", "Stage.json"), ("unlink", "temp"),
        ("sync", "presets"),
        *([("sync", "games"), ("replace", "games.json"), ("sync", "settings")]
          if entries else []),
        ("unlink", "Rally.json")]
    assert new.read_bytes() == _stage_bytes() and not old.exists() and not _temps()


def test_rename_changes_nothing_if_the_new_file_cant_be_synced(games, monkeypatch):
    """Syncing the temporary file fails: the error, nothing linked, the
    temporary file gone, all as before."""
    old, raw, new, before = _setup(games)
    with monkeypatch.context() as m:
        steps = _watch_rename_steps(m, "temp")
        with pytest.raises(OSError) as e:
            config.rename_preset(old, "Stage")
    assert e.value.errno == 5 and not isinstance(e.value, config.PresetRenameIncomplete)
    assert steps == [("sync", "temp"), ("unlink", "temp")]
    assert _files() == before and not _temps()


def test_rename_takes_back_the_new_file_if_its_folder_cant_be_synced(games, monkeypatch):
    """The new file is there, but may not be durable: it is taken away
    again, games.json isn't written, the old file never removed (undone)."""
    old, raw, new, before = _setup(games)
    with monkeypatch.context() as m:
        steps = _watch_rename_steps(m, "presets")
        with pytest.raises(config.PresetRenameIncomplete) as e:
            config.rename_preset(old, "Stage")
    assert _incomplete(e, "removed", "unchanged", "kept") and e.value.undone
    assert "Input/output error" in e.value.reason
    assert ("unlink", "Rally.json") not in steps
    assert _files() == before and not _temps()


def test_rename_keeps_the_old_file_if_the_games_folder_cant_be_synced(games, monkeypatch):
    """games.json is written, but may not be durable: after a power failure
    games could use the old name again, so the old file stays, too."""
    old, raw, new, before = _setup(games)
    with monkeypatch.context() as m:
        steps = _watch_rename_steps(m, "settings")
        with pytest.raises(config.PresetRenameIncomplete) as e:
            config.rename_preset(old, "Stage")
    assert _incomplete(e, "ours", "updated", "kept", seen="as_written")
    assert "Input/output error" in e.value.reason
    assert ("unlink", "Rally.json") not in steps
    assert old.read_bytes() == raw and new.read_bytes() == _stage_bytes()
    assert games.read_bytes() == json.dumps(_moved(GAMES), indent=2).encode()


def test_rename_takes_back_the_new_file_if_games_cant_be_written(games, monkeypatch):
    """P10, P35: games.json can't be written: the new file is taken away
    again, all is as before (undone)."""
    old, raw, new, before = _setup(games)
    _write_fails_for(monkeypatch, games)
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "removed", "unchanged", "kept") and e.value.undone
    assert _files() == before and not _temps()


@pytest.mark.parametrize("meanwhile, old_file", [
    (lambda old: old.unlink(), "gone"),
    (lambda old: old.write_bytes(b'{"name": "Rally", "values": {"FF": 1}}'), "changed"),
    (lambda old: (old.unlink(), old.mkdir()), "unknown")])
def test_rename_keeps_the_new_file_unless_the_old_one_is_as_read(
        games, monkeypatch, meanwhile, old_file):
    """K1: games.json can't be written, and meanwhile the old file was
    removed, changed or can't be read: the new file isn't taken away
    (it may be the only copy left), whatever games.json is."""
    old, raw, new, before = _setup(games)
    _write_fails_for(monkeypatch, games, lambda: meanwhile(old))
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "ours", "unchanged", old_file) and not e.value.undone
    assert new.read_bytes() == _stage_bytes() and e.value.notes
    assert games.read_bytes() == before["settings/games.json"] and not _temps()


@pytest.mark.parametrize("meanwhile, new_file", [
    (lambda new: _replace_with(new, _stage_bytes()), "other"),
    (lambda new: new.write_bytes(b"changed"), "other"),
    (lambda new: new.unlink(), "gone")])
def test_rename_takes_away_only_the_file_it_made(games, monkeypatch, meanwhile, new_file):
    """P11, K2: games.json can't be written and the new file was replaced
    (also by the same bytes), changed or removed meanwhile: it isn't
    taken away (nor anything else), and isn't told as taken away."""
    old, raw, new, before = _setup(games)
    _write_fails_for(monkeypatch, games, lambda: meanwhile(new))
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, new_file, "unchanged", "kept") and not e.value.undone
    after = _files()
    assert after.pop("Stage.json", None) == (None if new_file == "gone" else
                                             new.read_bytes())
    assert after == before and old.read_bytes() == raw


def test_rename_tells_a_new_file_it_couldnt_take_away(games, monkeypatch):
    """P11, K2, E6: taking the new file away fails: told as there, the
    first error kept, the failed step noted."""
    old, raw, new, before = _setup(games)
    _write_fails_for(monkeypatch, games)
    _unlink_fails_for(monkeypatch, lambda p: p == new)
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "ours", "unchanged", "kept") and not e.value.undone
    assert "No space left" in e.value.reason and "Permission denied" in e.value.notes[0]
    assert new.read_bytes() == _stage_bytes() and old.read_bytes() == raw


def test_rename_keeps_the_new_file_a_game_uses(games, monkeypatch):
    """P33: games.json can't be written, but a game used the new file name
    already: the new file isn't taken away."""
    entries = GAMES + [{"game": "steam:9", "preset": "Stage.json"}]
    old, raw, new, before = _setup(games, entries)
    _write_fails_for(monkeypatch, games)
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "ours", "unchanged", "kept")
    assert new.read_bytes() == _stage_bytes()
    assert games.read_bytes() == before["settings/games.json"]


def test_rename_keeps_the_new_file_if_games_cant_be_told(games, monkeypatch):
    """P34, K2: games.json can't be written, and then can't be read: the
    new file stays, the games aren't told as unchanged."""
    old, raw, new, before = _setup(games)
    _write_fails_for(monkeypatch, games, lambda: (games.unlink(), games.mkdir()))
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "ours", "unchanged", "kept", seen="unreadable")
    assert not e.value.undone and not e.value.games_as_expected
    assert new.read_bytes() == _stage_bytes() and old.read_bytes() == raw


def test_rename_stops_if_the_old_file_cant_be_removed(games, monkeypatch):
    """P12: all done but removing the old file: both stay, the games use
    the new one."""
    old, raw, new, before = _setup(games)
    _unlink_fails_for(monkeypatch, lambda p: p == old)
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "ours", "updated", "kept", seen="as_written")
    assert old.read_bytes() == raw and new.read_bytes() == _stage_bytes()
    assert games.read_bytes() == json.dumps(_moved(GAMES), indent=2).encode()


def test_rename_never_tells_an_old_file_gone_meanwhile_as_renamed(games, monkeypatch):
    """B6: the old file gone right before it is removed: not renamed as
    asked, the old file isn't made again."""
    old, raw, new, before = _setup(games)

    def gone_meanwhile(path):
        os.unlink(path)
        raise FileNotFoundError(2, "No such file or directory")
    _unlink_fails_for(monkeypatch, lambda p: p == old, gone_meanwhile)
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "ours", "updated", "gone", seen="as_written")
    assert not old.exists() and new.read_bytes() == _stage_bytes()


def test_rename_stops_if_the_old_file_changes_at_the_end(games, monkeypatch):
    """P13: the old file changed before it is removed (V3): it stays with
    what was written into it."""
    old, raw, new, before = _setup(games)
    theirs = b'{"name": "Rally", "values": {"FF": 2}}'
    _before_checks(monkeypatch, None, lambda: old.write_bytes(theirs))
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "ours", "updated", "changed", seen="as_written")
    assert old.read_bytes() == theirs and new.read_bytes() == _stage_bytes()


def test_rename_stops_if_games_change_before_written(games, monkeypatch):
    """P14: games.json changed before it is written (V2): not written
    over; the new file stays, as games.json isn't as it was."""
    old, raw, new, before = _setup(games)
    theirs = json.dumps(GAMES + [{"game": "steam:7", "preset": "Rally.json"}]).encode()
    _before_checks(monkeypatch, lambda: games.write_bytes(theirs))
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "ours", "unchanged", "kept", seen="other")
    assert not e.value.games_as_expected
    assert games.read_bytes() == theirs and old.read_bytes() == raw
    assert new.read_bytes() == _stage_bytes()


def test_rename_stops_if_the_new_file_is_gone_before_games(games, monkeypatch):
    """P25: the new file removed before games.json is written: nothing
    more is done or removed; told as gone, not as taken away."""
    old, raw, new, before = _setup(games)
    _before_checks(monkeypatch, lambda: new.unlink())
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "gone", "unchanged", "kept") and not e.value.undone
    assert _files() == before


@pytest.mark.parametrize("meanwhile", [
    lambda new, old: new.write_bytes(b"changed"),
    lambda new, old: _replace_with(new, _stage_bytes()),
    lambda new, old: (new.unlink(), new.symlink_to(old)),
    lambda new, old: (new.unlink(), new.mkdir())])
def test_rename_stops_if_the_new_file_changes_at_the_end(games, monkeypatch, meanwhile):
    """P26, K3: the new file changed, replaced (also by a file with the
    same bytes, a symlink or something that isn't a file) before the old
    one is removed: the old one stays."""
    old, raw, new, before = _setup(games)
    _before_checks(monkeypatch, None, lambda: meanwhile(new, old))
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "other", "updated", "kept", seen="as_written")
    assert old.read_bytes() == raw and os.path.lexists(new)


def test_rename_stops_if_the_old_file_changes_before_starting(games, monkeypatch):
    """P27: the old file changed after it was read, before any file is
    made (V0): PresetConflict, nothing made."""
    old, raw, new, before = _setup(games)
    real = config._retarget

    def retarget(*args):
        old.write_bytes(raw + b" ")
        return real(*args)
    monkeypatch.setattr(config, "_retarget", retarget)
    with pytest.raises(config.PresetConflict):
        config.rename_preset(old, "Stage")
    assert not os.path.lexists(new) and old.read_bytes() == raw + b" " and not _temps()


def test_rename_keeps_the_only_copy_if_the_old_file_is_gone(games, monkeypatch):
    """P28, B6: the old file gone after the new one was made: the new one
    isn't taken away; games.json isn't written."""
    old, raw, new, before = _setup(games)
    _before_checks(monkeypatch, lambda: old.unlink())
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "ours", "unchanged", "gone")
    assert new.read_bytes() == _stage_bytes()
    assert games.read_bytes() == before["settings/games.json"]


@pytest.mark.parametrize("entries", [None, [GAMES[1]]])
def test_rename_keeps_the_old_file_if_games_change_without_using_it(
        games, monkeypatch, entries):
    """P30, P31: no game used the preset (or no games.json), but one does
    before the old file is removed (V3): it stays, games.json as written
    by the other program."""
    old, raw, new, before = _setup(games, entries)
    theirs = json.dumps([{"game": "steam:8", "preset": "Rally.json"}]).encode()
    _before_checks(monkeypatch, lambda: (games.parent.mkdir(exist_ok=True),
                                         games.write_bytes(theirs)))
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "ours", "unchanged", "kept", seen="other")
    assert not e.value.games_as_expected
    assert old.read_bytes() == raw and games.read_bytes() == theirs


def test_rename_keeps_the_old_file_if_games_change_after_written(games, monkeypatch):
    """P32, K2: games.json changed after it was written: the old file
    stays; the games aren't told as updated any more."""
    old, raw, new, before = _setup(games)
    theirs = b"[]"
    _before_checks(monkeypatch, None, lambda: games.write_bytes(theirs))
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "ours", "updated", "kept", seen="other")
    assert not e.value.games_as_expected
    assert old.read_bytes() == raw and games.read_bytes() == theirs


def test_rename_in_the_same_file(games):
    """P16, P17, P38: a name only spelled otherwise in the file name
    ("A/B" for A_B.json) writes the file again with the new name only,
    without games.json (a folder here: read, it would stop renaming); the
    same name writes nothing."""
    data = dict(RALLY, name="A_B")
    path, raw = _preset_file("A_B", data)
    games.mkdir(parents=True)
    config.set_setting("language", "de")
    before = _files()
    assert config.rename_preset(path, "A/B") == path
    after = _files()
    assert after.pop("A_B.json") == json.dumps(dict(data, name="A/B"), indent=2).encode()
    del before["A_B.json"]
    assert after == before and not _temps()


def test_rename_to_the_same_name_writes_nothing(games, monkeypatch):
    """P17, P38: nothing to change: nothing written, linked or made."""
    old, raw, new, before = _setup(games)
    called = []
    with monkeypatch.context() as m:
        m.setattr(safe_files, "write_file", lambda *a: called.append(a))
        m.setattr(config.os, "link", lambda *a, **k: called.append(a))
        m.setattr(config.tempfile, "mkstemp", lambda **k: called.append(k))
        assert config.rename_preset(old, "Rally") == old
    assert not called and _files() == before


def test_rename_in_the_same_file_changed_meanwhile(games, monkeypatch):
    """P37: the file changed after it was read: PresetConflict, left as
    it is."""
    data = dict(RALLY, name="A_B")
    path, raw = _preset_file("A_B", data)
    real = config._preset_text

    def preset_text(*args):
        path.write_bytes(raw + b" ")
        return real(*args)
    monkeypatch.setattr(config, "_preset_text", preset_text)
    with pytest.raises(config.PresetConflict):
        config.rename_preset(path, "A/B")
    assert path.read_bytes() == raw + b" "


def test_target_check_opens_without_following_or_blocking(home, monkeypatch):
    """K3: the new file is checked through one descriptor, opened without
    following a symlink and without blocking (a FIFO put there); a FIFO
    or a folder there isn't the file made."""
    config.CONFIG_DIR.mkdir(parents=True)
    path = config.CONFIG_DIR / "Stage.json"
    path.write_bytes(b"made")
    st = path.stat()
    ident = (st.st_dev, st.st_ino)
    real = os.open
    flags_seen = []

    def open_(p, flags, *args, **kwargs):
        if pathlib.Path(p) == path:
            flags_seen.append(flags)
            if not flags & os.O_NONBLOCK:
                raise AssertionError("opened so that a FIFO would block")
        return real(p, flags, *args, **kwargs)
    monkeypatch.setattr(config.os, "open", open_)
    assert config._target_state(path, ident, b"made") == "ours"
    assert config._target_state(path, ident, b"other") == "other"
    assert flags_seen and all(f & os.O_NOFOLLOW and f & os.O_NONBLOCK
                              for f in flags_seen)
    path.unlink()
    assert config._target_state(path, ident, b"made") == "gone"
    os.mkfifo(path)
    assert config._target_state(path, ident, b"made") == "other"
    folder = config.CONFIG_DIR / "Folder.json"
    folder.mkdir()
    assert config._target_state(folder, ident, b"made") == "other"


# -- renaming, 10.4c.2: games.json as done and as seen, .part, file steps ---------
@pytest.mark.parametrize("entries, meanwhile, seen", [
    (None, None, "as_read"),                            # not there, still not
    (None, "make", "other"),                            # not there, made then
    (GAMES, "remove", "missing"),                       # there, removed then
    (GAMES, "unreadable", "unreadable")])               # there, can't be read
def test_rename_tells_what_games_json_holds_apart_from_what_it_did(
        games, monkeypatch, entries, meanwhile, seen):
    """games_seen is looked at whatever renaming did to games.json: here
    nothing (games "unchanged"); the old file gone before the last check
    stops it there. Only a games.json not there before and still not is
    as expected."""
    old, raw, new, before = _setup(games, entries)

    def change():
        old.unlink()
        if meanwhile == "make":
            games.write_bytes(b"[]")
        elif meanwhile == "remove":
            games.unlink()
        elif meanwhile == "unreadable":
            games.unlink()
            games.mkdir()
    _before_checks(monkeypatch, change)
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "ours", "unchanged", "gone", seen=seen)
    assert e.value.games_as_expected == (seen == "as_read")
    assert new.read_bytes() == _stage_bytes() and not e.value.undone


def test_rename_stops_if_the_temporary_file_was_replaced_before_the_link(
        games, monkeypatch):
    """The temporary file replaced by another program, then linked to the
    new name: not the file made (V1); neither it nor the old file is
    removed, games.json isn't written."""
    old, raw, new, before = _setup(games)
    real = os.link
    swapped = []

    def link(src, dst, **kwargs):
        _replace_with(pathlib.Path(src), b"another program's")
        swapped.append(pathlib.Path(src))
        return real(src, dst, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(config.os, "link", link)
        with pytest.raises(config.PresetRenameIncomplete) as e:
            config.rename_preset(old, "Stage")
    assert _incomplete(e, "other", "unchanged", "kept") and not e.value.undone
    after = _files()
    assert after.pop("Stage.json") == b"another program's"
    assert after.pop(swapped[0].name) == b"another program's"
    assert after == before


def test_rename_stops_if_games_change_before_starting(games, monkeypatch):
    """games.json changed after it was read, before any file is made
    (V0): PresetConflict, nothing made, theirs kept; not told as a change
    of the preset file itself."""
    old, raw, new, before = _setup(games)
    theirs = b"[]"
    real = config._retarget

    def retarget(*args):
        games.write_bytes(theirs)
        return real(*args)
    monkeypatch.setattr(config, "_retarget", retarget)
    with pytest.raises(config.PresetConflict) as e:
        config.rename_preset(old, "Stage")
    assert not getattr(e.value, "preset_changed", False)
    assert not os.path.lexists(new) and old.read_bytes() == raw
    assert games.read_bytes() == theirs and not _temps()


def test_rename_tells_a_change_of_the_preset_file_as_such(games, monkeypatch):
    """PresetConflict for the preset file itself says so (preset_changed),
    for the UI not to go on with what was known of it."""
    old, raw, new, before = _setup(games)
    real = config._retarget

    def retarget(*args):
        old.write_bytes(raw + b" ")
        return real(*args)
    monkeypatch.setattr(config, "_retarget", retarget)
    with pytest.raises(config.PresetConflict) as e:
        config.rename_preset(old, "Stage")
    assert e.value.preset_changed is True


def test_rename_isnt_undone_with_a_part_file_left(games, monkeypatch, caplog):
    old, raw, new, before = _setup(games)
    real_unlink = os.unlink

    def deny_cleanup(name, *, dir_fd=None):
        if dir_fd is not None and name.startswith(".understeer-write-"):
            raise OSError(errno.EACCES, "cannot clean up")
        return real_unlink(name, dir_fd=dir_fd)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", _disk_full)
        m.setattr(os, "unlink", deny_cleanup)
        with pytest.raises(config.PresetRenameIncomplete) as e:
            config.rename_preset(old, "Stage")
    assert _incomplete(e, "removed", "unchanged", "kept")
    assert "No space left on device" in e.value.reason
    assert "cannot clean up" in caplog.text
    part = e.value.part_left
    assert part.parent == games.parent and part.name.startswith(".understeer-write-")
    assert json.loads(part.read_bytes())[0]["preset"] == new.name
    assert not e.value.part_unsure and not e.value.undone
    assert old.read_bytes() == raw
    after = _files()
    assert after.pop(f"settings/{part.name}") == part.read_bytes()
    assert after == before


def test_rename_can_be_undone_with_an_unrelated_part_file(games, monkeypatch):
    old, _, _, before = _setup(games)
    part = games.with_name("games.json.part")
    part.write_bytes(b"theirs")
    with monkeypatch.context() as m:
        m.setattr(os, "replace", _disk_full)
        with pytest.raises(config.PresetRenameIncomplete) as e:
            config.rename_preset(old, "Stage")
    assert _incomplete(e, "removed", "unchanged", "kept")
    assert e.value.part_left is None and not e.value.part_unsure
    assert e.value.undone and part.read_bytes() == b"theirs"
    after = _files()
    assert after.pop("settings/games.json.part") == b"theirs" and after == before


def test_rename_isnt_undone_if_games_temp_cant_be_identified(games, monkeypatch):
    old, _, new, before = _setup(games)

    def unknown(*_args):
        raise OSError(errno.EACCES, "cannot identify the temporary file")

    with monkeypatch.context() as m:
        m.setattr(safe_files, "is_own_temp", unknown)
        with pytest.raises(config.PresetRenameIncomplete) as e:
            config.rename_preset(old, "Stage")
    assert _incomplete(e, "removed", "unchanged", "kept")
    assert "cannot identify" in e.value.reason
    assert e.value.part_left is None and e.value.part_unsure and not e.value.undone
    left, = games.parent.glob(".understeer-write-*.part")
    assert json.loads(left.read_bytes())[0]["preset"] == new.name
    after = _files()
    assert after.pop(f"settings/{left.name}") == left.read_bytes()
    assert after == before


def _on_our_fd(m, name, action):
    """os.<name> does action(real, fd, *args) once, for the descriptor of
    the temporary file of renaming only; else as before."""
    real_mkstemp, real = config.tempfile.mkstemp, getattr(os, name)
    ours = []

    def mkstemp(**kwargs):
        fd, temp = real_mkstemp(**kwargs)
        ours[:] = [fd, temp]
        return fd, temp

    def stand_in(fd, *args):
        if ours and fd == ours[0]:
            ours[0] = None                  # once
            return action(real, fd, *args)
        return real(fd, *args)
    m.setattr(config.tempfile, "mkstemp", mkstemp)
    m.setattr(config.os, name, stand_in)
    return ours


def test_rename_stops_if_writing_makes_no_progress(games, monkeypatch):
    """os.write writes nothing (returns 0): an error, not a loop for ever;
    the temporary file removed, nothing changed."""
    old, raw, new, before = _setup(games)
    with monkeypatch.context() as m:
        _on_our_fd(m, "write", lambda real, fd, data: 0)
        with pytest.raises(OSError) as e:
            config.rename_preset(old, "Stage")
    assert not isinstance(e.value, config.PresetRenameIncomplete)
    assert "no progress" in str(e.value)
    assert _files() == before and not _temps()


def test_rename_leaves_a_temporary_file_it_cant_tell_as_its_own(games, monkeypatch):
    """fstat of the temporary file fails: it can't be told as the one made
    later, so it isn't removed; told as left, with the first error."""
    old, raw, new, before = _setup(games)

    def fstat(real, fd):
        raise OSError(5, "Input/output error")
    with monkeypatch.context() as m:
        ours = _on_our_fd(m, "fstat", fstat)
        with pytest.raises(config.PresetRenameIncomplete) as e:
            config.rename_preset(old, "Stage")
    temp = pathlib.Path(ours[1])
    assert _incomplete(e, "none", "unchanged", "kept", temp) and not e.value.undone
    assert "Input/output error" in e.value.reason
    after = _files()
    assert after.pop(temp.name) == b"" and after == before


def test_rename_stops_if_closing_the_temporary_file_fails(games, monkeypatch):
    """Closing the temporary file fails (it is closed all the same): the
    error, no link, the temporary file removed, nothing changed."""
    old, raw, new, before = _setup(games)

    def close(real, fd):
        real(fd)
        raise OSError(5, "Input/output error")
    with monkeypatch.context() as m:
        _on_our_fd(m, "close", close)
        with pytest.raises(OSError) as e:
            config.rename_preset(old, "Stage")
    assert e.value.errno == 5 and not isinstance(e.value, config.PresetRenameIncomplete)
    assert _files() == before and not _temps()


def test_rename_doesnt_take_away_a_file_that_isnt_the_one_made(games, monkeypatch):
    """Right before taking the new file away again it isn't the file made
    by its path any more (_still_at()): it stays, told as noted."""
    old, raw, new, before = _setup(games)
    _write_fails_for(monkeypatch, games)
    monkeypatch.setattr(config, "_still_at", lambda path, ident: False)
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "ours", "unchanged", "kept") and not e.value.undone
    assert any("isn't the file made" in n for n in e.value.notes)
    assert new.read_bytes() == _stage_bytes() and old.read_bytes() == raw


def test_rename_in_the_same_file_that_cant_be_written(games, monkeypatch):
    """The same file written again fails: the error, the file as it was."""
    data = dict(RALLY, name="A_B")
    path, raw = _preset_file("A_B", data)
    _write_fails_for(monkeypatch, path)
    with pytest.raises(OSError):
        config.rename_preset(path, "A/B")
    assert path.read_bytes() == raw and not _temps()


# -- reading presets leniently, JSON-3: nested too deeply -----------------------
# read_preset() and the list of presets (_listed(), for read_presets() and
# preset_folder()) count as parse_preset() does, with MAX_PRESET_DEPTH,
# before json.loads() reads the text; within the limit they read as
# leniently as ever. A file nested too deeply is listed by its file name,
# without a folder; its file keeps the folder stored in it.

def _preset_bytes_file(name, content):
    """The preset file name.json in the config folder holding content
    (bytes, or text written as UTF-8), as it is; its path."""
    path = config.preset_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    return path


def _too_deep_in_wrc(which):
    """Bytes of a preset "Deep" nested too deeply, "folder": "WRC" stored
    in it: 100000 lists in its note, or 65 levels in all."""
    if which == "nested-100000":
        return (b'{"name": "Deep", "folder": "WRC", "values": {"FF": 65}, "note": '
                + b"[" * 100000 + b"]" * 100000 + b"}")
    data, _text = _deep_preset(65, "mixed", "note")
    assert _depth(data) == 65                               # built as meant
    return json.dumps(dict(data, folder="WRC")).encode()   # compact


_WRC = {"A Climb": {"name": "Climb", "folder": "WRC", "values": {"FF": 40}},
        "C Rally": {"name": "Rally", "folder": "WRC", "values": {"FF": 70}},
        "D Drift": {"name": "Drift", "folder": "BeamNG", "values": {"FF": 55}}}


def _wrc_presets(content):
    """Climb and Rally in WRC, Drift in BeamNG, "B Deep" holding content
    and app.json (a language); {file stem: path}."""
    paths = {stem: _preset_bytes_file(stem, json.dumps(data, indent=2))
             for stem, data in _WRC.items()}
    paths["B Deep"] = _preset_bytes_file("B Deep", content)
    config.set_setting("language", "de")
    return paths


@pytest.mark.parametrize("depth", [63, 64, 65])
@pytest.mark.parametrize("kind, where", [("lists", "note"), ("mixed", "values")])
def test_read_preset_nesting_limit(home, monkeypatch, depth, kind, where):
    """Up to 64 levels (the preset counted) are read, deep data in the note
    or in an unknown entry of the values; 65 are a ValueError with the
    file name, before json.loads() is given the text."""
    data, text = _deep_preset(depth, kind, where)
    assert _depth(data) == depth                            # built as meant
    path = _preset_bytes_file("Deep", text)
    seen, refused = _loads_spy(monkeypatch, [text] if depth > 64 else [])
    if depth <= 64:
        assert config.read_preset(path) == ("Deep", data["values"])
        assert seen == [len(text)]
    else:
        with pytest.raises(ValueError) as e:
            config.read_preset(path)
        assert str(e.value) == "Deep.json is nested too deeply to be a preset"
        assert seen == []
    assert not refused and path.read_bytes() == text.encode()


@pytest.mark.parametrize("lists", [62, 63], ids=["64-levels", "65-levels"])
def test_read_preset_brackets_in_strings_dont_count(home, monkeypatch, lists):
    """Brackets in strings (keys too), escaped quotes, backslashes and
    unicode escapes don't count; the lists after the string do: 64 levels
    are read, each string as it was written, 65 refused."""
    text, data = _string_preset(lists)
    bs = chr(92)
    assert text.count(bs + "u00") == 3 and bs + "u0022" in text   # escapes kept
    assert bs + '"' in text and bs + bs in text
    assert _depth(data) == 2 + lists                        # built as meant
    path = _preset_bytes_file("S", text)
    seen, refused = _loads_spy(monkeypatch, [text] if lists > 62 else [])
    if lists == 62:
        assert config.read_preset(path) == ("S", data["values"])
        assert config._listed(path) == data                 # its note too
        assert seen == [len(text)] * 2
    else:
        with pytest.raises(ValueError,
                           match="^S.json is nested too deeply to be a preset$"):
            config.read_preset(path)
        assert config._listed(path) == {}
        assert seen == []
    assert not refused


@pytest.mark.parametrize("content", [
    pytest.param(b"[" * 100000 + b"]" * 100000, id="nested-100000"),
    pytest.param(_deep_preset(65, "mixed", "note")[1].encode(),
                 id="too-deep-in-a-note")])
def test_read_preset_never_gives_json_a_text_nested_too_deeply(home, monkeypatch,
                                                                content):
    """Nested too deeply: ValueError, with the file name, before
    json.loads() is given the text; the file stays as it is."""
    path = _preset_bytes_file("Deep", content)
    seen, refused = _loads_spy(monkeypatch, [content.decode()])
    with pytest.raises(ValueError) as e:
        config.read_preset(path)
    assert type(e.value) is ValueError
    assert str(e.value) == "Deep.json is nested too deeply to be a preset"
    assert seen == [] and not refused
    assert path.read_bytes() == content


def test_read_preset_recursion_error_is_a_value_error(home, monkeypatch):
    """Where json.loads() gives up with RecursionError within the limit,
    read_preset() raises the ValueError of a preset nested too deeply,
    without the RecursionError."""
    path, raw = _preset_file("Small", {"name": "Small", "values": {"FF": 65}})
    calls = []

    def too_deep(*args, **kwargs):
        calls.append(args[0])
        raise RecursionError("maximum recursion depth exceeded")
    monkeypatch.setattr(config.json, "loads", too_deep)
    with pytest.raises(ValueError) as e:
        config.read_preset(path)
    assert type(e.value) is ValueError
    assert str(e.value) == "Small.json is nested too deeply to be a preset"
    assert e.value.__cause__ is None and e.value.__suppress_context__
    assert calls == [raw.decode()]              # given to json.loads(), once
    assert path.read_bytes() == raw


@pytest.mark.parametrize("content, name, check", [
    (b'{"name": "A", "values": {"FF": 50, "FF": 60}, "name": "B"}', "B",
     lambda v: v == {"FF": 60}),
    (b'{"name": "N", "values": {"FF": NaN, "SHO": Infinity, "DRI": -Infinity}}', "N",
     lambda v: list(v) == ["FF", "SHO", "DRI"] and isinstance(v["FF"], float)
     and math.isnan(v["FF"]) and v["SHO"] == math.inf and v["DRI"] == -math.inf),
    (b'{"values": {"FF": 1e400, "SHO": 60}}', "Lenient",
     lambda v: v == {"FF": math.inf, "SHO": 60}),
    (b'{"understeer_preset": 9, "name": "U", "folder": "WRC", "later": true, '
     b'"note": {"by": [1, {"a": 2}]}, "values": {"FF": 70, "XYZ": [1, {"a": 2}], '
     b'"DRI": "x"}}', "U",
     lambda v: v == {"FF": 70, "XYZ": [1, {"a": 2}], "DRI": "x"}),
], ids=["duplicates", "nan-infinity", "too-big-number", "unknown-fields"])
def test_read_preset_stays_lenient(home, monkeypatch, content, name, check):
    """What parse_preset() refuses or keeps apart, read_preset() still
    reads as it always did: the last of keys given twice, NaN and
    Infinity, 1e400 as infinity, fields and entries it doesn't know (the
    name as given, else the file name). Kept compatible only: values like
    these are no settings for the wheelbase (sharing.clean_values())."""
    path = _preset_bytes_file("Lenient", content)
    seen, refused = _loads_spy(monkeypatch)
    got_name, values = config.read_preset(path)
    assert got_name == name and check(values)
    assert seen == [len(content)] and not refused


@pytest.mark.parametrize("which", ["nested-100000", "too-deep-in-a-note"])
def test_a_preset_nested_too_deeply_is_listed_by_its_file_name(home, monkeypatch,
                                                                which):
    """Listed by its file name without a folder, never given to
    json.loads(); WRC stays stored in its file. The other presets are
    listed as always, with their names, folders and order; no file
    changes, app.json neither."""
    content = _too_deep_in_wrc(which)
    assert content.count(b'"folder": "WRC"') == 1          # stored in it
    p = _wrc_presets(content)
    a, deep, c, d = p["A Climb"], p["B Deep"], p["C Rally"], p["D Drift"]
    before = _files()
    seen, refused = _loads_spy(monkeypatch, [content.decode()])
    assert config.list_presets() == [("Climb", a), ("B Deep", deep), ("Rally", c),
                                     ("Drift", d)]
    assert config.list_presets_by_folder(empty=True) == [
        (None, [("B Deep", deep)]), ("BeamNG", [("Drift", d)]),
        ("WRC", [("Climb", a), ("Rally", c)])]
    assert config.list_folders() == ["BeamNG", "WRC"]
    assert config.preset_folder(deep) is None and config.preset_folder(c) == "WRC"
    assert not refused and len(content) not in seen
    assert _files() == before and _no_part_files()


def test_the_list_keeps_a_preset_nested_up_to_the_limit(home, monkeypatch):
    """64 levels, twice side by side: listed with its name, in its folder."""
    data = _deep_rally()
    assert _depth(data) == 64                               # built as meant
    text = json.dumps(data)                                 # compact
    path = _preset_bytes_file("Rally", text)
    seen, refused = _loads_spy(monkeypatch)
    assert config.list_presets_by_folder() == [("WRC", [("Rally", path)])]
    assert config.preset_folder(path) == "WRC"
    assert config.read_preset(path) == ("Rally", data["values"])
    assert seen == [len(text)] * 3 and not refused


def test_a_recursion_error_lists_the_preset_by_its_file_name(home, monkeypatch):
    """Where json.loads() gives up with RecursionError on one file: that
    one is listed by its file name without a folder, reading it is a
    ValueError; the others as always; no file changes."""
    a = _preset_bytes_file("A Drift", json.dumps(
        {"name": "Drift", "folder": "BeamNG", "values": {"FF": 55}}))
    small = json.dumps({"name": "Small", "folder": "WRC", "values": {"FF": 65}})
    b = _preset_bytes_file("B Small", small)
    before = _files()
    seen, refused = _loads_spy(monkeypatch)
    spy, gave_up = config.json.loads, []

    def loads(text, *args, **kwargs):
        if text == small:                   # where json.loads() gives up
            gave_up.append(text)
            raise RecursionError("maximum recursion depth exceeded")
        return spy(text, *args, **kwargs)   # the others through the spy
    monkeypatch.setattr(config.json, "loads", loads)
    assert config.list_presets_by_folder() == [
        (None, [("B Small", b)]), ("BeamNG", [("Drift", a)])]
    assert config.preset_folder(b) is None and config.preset_folder(a) == "BeamNG"
    with pytest.raises(ValueError,
                       match="^B Small.json is nested too deeply to be a preset$"):
        config.read_preset(b)
    assert len(gave_up) == 3 and seen == [len(a.read_bytes())] * 2 and not refused
    assert _files() == before


@pytest.mark.parametrize("change", ["rename", "delete", "move-in", "move-out"])
def test_folder_changes_leave_a_preset_nested_too_deeply_as_it_is(home, monkeypatch,
                                                                   change):
    """WRC holds Climb and Rally (shown) and Deep (65 levels, WRC stored in
    it, shown without a folder). Renaming or deleting WRC changes Climb
    and Rally only; moving Deep into a folder or out of any is a
    ValueError. Deep stays as it is, byte for byte; app.json changes only
    as the folder change asks; no file is made or taken away."""
    content = _too_deep_in_wrc("too-deep-in-a-note")
    p = _wrc_presets(content)
    a, deep, c, d = p["A Climb"], p["B Deep"], p["C Rally"], p["D Drift"]
    before = _files()
    assert len(content) not in {len(v) for k, v in before.items() if k != "B Deep.json"}
    seen, refused = _loads_spy(monkeypatch, [content.decode()])
    expected = dict(before)
    if change in ("rename", "delete"):
        new = "Gravel" if change == "rename" else None
        moved = (config.rename_folder("WRC", new) if change == "rename"
                 else config.delete_folder("WRC"))
        assert moved == 2                                   # Climb and Rally
        for stem in ("A Climb", "C Rally"):
            data = {"name": _WRC[stem]["name"]}
            if new:
                data["folder"] = new
            data["values"] = _WRC[stem]["values"]
            expected[stem + ".json"] = json.dumps(data, indent=2).encode()
        if new:
            expected["settings/app.json"] = json.dumps(
                {"language": "de", "preset_folders": ["Gravel"]},
                indent=2, sort_keys=True).encode()
        shown = ([(None, [("B Deep", deep)]), ("BeamNG", [("Drift", d)]),
                  ("Gravel", [("Climb", a), ("Rally", c)])] if new else
                 [(None, [("Climb", a), ("B Deep", deep), ("Rally", c)]),
                  ("BeamNG", [("Drift", d)])])
    else:
        with pytest.raises(ValueError,
                           match="^B Deep.json is nested too deeply to be a preset$"):
            config.set_preset_folder(deep, "BeamNG" if change == "move-in" else None)
        shown = [(None, [("B Deep", deep)]), ("BeamNG", [("Drift", d)]),
                 ("WRC", [("Climb", a), ("Rally", c)])]
    # Stored: Deep keeps WRC in its file; shown: without a folder
    assert _files() == expected and _no_part_files()
    assert deep.read_bytes() == content and content.count(b'"folder": "WRC"') == 1
    assert config.preset_folder(deep) is None
    assert config.list_presets_by_folder() == shown
    assert not refused and len(content) not in seen


@pytest.mark.parametrize("change", ["after-rename", "after-delete"])
def test_a_preset_readable_again_shows_in_its_stored_folder(home, monkeypatch, change):
    """Deep, nested too deeply with WRC stored in it, is left out when WRC
    is renamed or deleted. Made readable later outside Understeer, with
    its folder kept, it shows in WRC again; app.json stays as it was."""
    content = _too_deep_in_wrc("too-deep-in-a-note")
    assert content.count(b'"folder": "WRC"') == 1          # stored in it
    p = _wrc_presets(content)
    a, deep, c, d = p["A Climb"], p["B Deep"], p["C Rally"], p["D Drift"]
    seen, refused = _loads_spy(monkeypatch, [content.decode()])
    if change == "after-rename":
        assert config.rename_folder("WRC", "Gravel") == 2
    else:
        assert config.delete_folder("WRC") == 2
    assert deep.read_bytes() == content and config.preset_folder(deep) is None
    app = config.APP_SETTINGS_FILE.read_bytes()
    # Made readable outside Understeer, the folder stored in it kept
    deep.write_bytes(json.dumps({"name": "Deep", "folder": "WRC",
                                 "values": {"FF": 65, "XYZ": 5}}).encode())
    if change == "after-rename":
        assert config.list_presets_by_folder(empty=True) == [
            ("BeamNG", [("Drift", d)]), ("Gravel", [("Climb", a), ("Rally", c)]),
            ("WRC", [("Deep", deep)])]
        assert config.list_folders() == ["BeamNG", "Gravel", "WRC"]
    else:
        assert config.list_presets_by_folder(empty=True) == [
            (None, [("Climb", a), ("Rally", c)]), ("BeamNG", [("Drift", d)]),
            ("WRC", [("Deep", deep)])]
        assert config.list_folders() == ["BeamNG", "WRC"]
    assert config.preset_folder(deep) == "WRC" and config.existing_folder("wrc") == "WRC"
    assert config.APP_SETTINGS_FILE.read_bytes() == app
    assert not refused


# -- settings files that can't be used are never written over (JSON-3b.2) -------
# app.json, games.json, axes.json and slot_names.json: missing, read as they
# are, or there but unusable; an unusable one is read as a missing one and
# left as it is by every write. Extreme JSON never reaches json.loads().

@pytest.fixture
def settings(home, monkeypatch):
    """The four settings files in the temporary home; refusals remembered
    afresh and told to the list returned: (file name, automatic, why)."""
    monkeypatch.setattr(config, "GAMES_FILE", config.CONFIG_DIR / "settings" / "games.json")
    monkeypatch.setattr(config, "_logged", {})
    monkeypatch.setattr(config, "_told", {})
    monkeypatch.setattr(config, "_refusal_listener", None)
    told = []
    config.set_refusal_listener(
        lambda path, automatic, why: told.append((path.name, automatic, why)))
    config.CONFIG_DIR.joinpath("settings").mkdir(parents=True)
    return told


GAME = {"game": "steam:1", "name": "A", "preset": None, "auto": True}

# file: (path, kind, a write the user asked for, the reading of nothing)
SETTINGS_FILES = {
    "app.json": (lambda: config.APP_SETTINGS_FILE, dict,
                 lambda: config.set_setting("theme", "carbon"),
                 lambda: (config.get_setting("theme"), config.get_text("theme"))
                 == (None, None)),
    "games.json": (lambda: config.GAMES_FILE, list,
                   lambda: config.save_games([dict(GAME)]),
                   lambda: config.load_games() == []
                   and config.read_games()[0] == []),
    "axes.json": (lambda: config.AXES_FILE, dict,
                  lambda: config.save_axis_roles({"Pedals:1": "brake"}),
                  lambda: config.read_axis_roles()[:2] == ({}, {})),
    "slot_names.json": (lambda: config.SLOT_NAMES_FILE, dict,
                        lambda: config.save_slot_name("0EB7:0020", 1, "A"),
                        lambda: config.load_slot_names("0EB7:0020") == {}),
}


def _deep(kind, depth):
    """JSON of kind nested depth levels in all (the outermost counted)."""
    if kind is list:
        return b"[" * depth + b"]" * depth
    return b'{"a": ' + b"[" * (depth - 1) + b"]" * (depth - 1) + b"}"


# name: content for a file of kind
UNUSABLE_CONTENT = {
    "empty": lambda kind: b"",
    "whitespace": lambda kind: b" \n\t\r ",
    "damaged": lambda kind: b'{"theme": "carbon"' if kind is dict else b'[{"game": ',
    "not-utf8": lambda kind: b'{"a": "\xff"}' if kind is dict else b'["\xff"]',
    "bom": lambda kind: b"\xef\xbb\xbf" + (b"{}" if kind is dict else b"[]"),
    "wrong-kind": lambda kind: b"[]" if kind is dict else b"{}",
    "null": lambda kind: b"null",
    "text": lambda kind: b'"carbon"',
    "nested-65": lambda kind: _deep(kind, 65),
    "nested-100000": lambda kind: _deep(kind, 100000),
}


def _seen(path):
    """What is at path, to tell it unchanged: lstat and, for a regular
    file, its bytes; for a symlink, where it leads."""
    st = os.lstat(path)
    if stat.S_ISREG(st.st_mode):
        extra = path.read_bytes()
    elif stat.S_ISLNK(st.st_mode):
        extra = os.readlink(path)
    else:
        extra = None
    return (st.st_mode, st.st_ino, st.st_size, st.st_mtime_ns, extra)


def _settings_dir_listing():
    return sorted(p.name for p in config.CONFIG_DIR.joinpath("settings").iterdir())


def _no_writes(monkeypatch):
    """write_file() fails the test if it is called at all."""
    def write_file(path, data):
        raise AssertionError(f"write_file was called for {path}")
    monkeypatch.setattr(safe_files, "write_file", write_file)


def _check_left_alone(name, path, before, listing, told, write):
    """A write the user asked for refused: False, the entry at path as it
    was, no other file (no .part), told once, not as automatic."""
    assert write() is False
    assert _seen(path) == before and _settings_dir_listing() == listing
    assert [t[:2] for t in told] == [(name, False)]


@pytest.mark.parametrize("content", list(UNUSABLE_CONTENT))
@pytest.mark.parametrize("name", list(SETTINGS_FILES))
def test_an_unusable_settings_file_is_read_as_missing_and_left_alone(
        settings, monkeypatch, name, content):
    """Damaged, empty or only whitespace, not UTF-8, with a BOM, holding
    no object (games.json: no list), nested too deeply: read as nothing,
    never written (write_file() not called), told once. Text nested too
    deeply never reaches json.loads()."""
    where, kind, write, reads_nothing = SETTINGS_FILES[name]
    path = where()
    raw = UNUSABLE_CONTENT[content](kind)
    path.write_bytes(raw)
    deep = content.startswith("nested")
    seen, refused = _loads_spy(monkeypatch, [raw.decode()] if deep else [])
    assert config._settings_read(path, kind)[:2] == (config.UNUSABLE, None)
    assert reads_nothing()
    before, listing = _seen(path), _settings_dir_listing()
    _no_writes(monkeypatch)
    _check_left_alone(name, path, before, listing, settings, write)
    assert write() is False and len(settings) == 1     # the same: told once
    assert path.read_bytes() == raw and not refused
    if deep:
        assert seen == []


def _make_entry(path, entry):
    """Something at path that is no file that can be read."""
    if entry == "directory":
        path.mkdir()
    elif entry == "fifo":
        os.mkfifo(path)
    elif entry == "broken-symlink":
        os.symlink(path.parent / "nowhere.json", path)
    elif entry == "symlink-to-directory":
        (path.parent / "elsewhere").mkdir()
        os.symlink(path.parent / "elsewhere", path)


@pytest.mark.parametrize("entry", ["directory", "fifo", "broken-symlink",
                                   "symlink-to-directory"])
@pytest.mark.parametrize("name", list(SETTINGS_FILES))
def test_an_entry_that_cant_be_read_is_no_missing_file(settings, monkeypatch,
                                                       name, entry):
    """A directory, a FIFO (read without blocking) or a symlink leading
    nowhere or to a directory is there, but can't be used: not missing,
    so nothing is made in its place."""
    where, kind, write, reads_nothing = SETTINGS_FILES[name]
    path = where()
    _make_entry(path, entry)
    assert config._settings_read(path, kind)[:2] == (config.UNUSABLE, None)
    assert reads_nothing()
    before, listing = _seen(path), _settings_dir_listing()
    _no_writes(monkeypatch)
    _check_left_alone(name, path, before, listing, settings, write)


@pytest.mark.parametrize("error", ["read", "lstat"])
@pytest.mark.parametrize("name", list(SETTINGS_FILES))
def test_a_file_that_cant_be_read_is_left_alone(settings, monkeypatch, name, error):
    """Reading fails (e.g. no permission), or the file seems gone but
    looking at the entry fails: there but unusable, not missing."""
    where, kind, write, reads_nothing = SETTINGS_FILES[name]
    path = where()
    path.write_bytes(b"{}" if kind is dict else b"[]")      # usable but for the error
    real_read, real_lstat = safe_files.read_regular, os.lstat

    def read_regular(p, follow=True):
        if pathlib.Path(p) == path:
            if error == "read":
                raise PermissionError(13, "Permission denied", str(p))
            raise FileNotFoundError(2, "No such file or directory", str(p))
        return real_read(p, follow)

    def lstat(p, *args, **kwargs):
        if error == "lstat" and isinstance(p, (str, os.PathLike)) \
                and pathlib.Path(p) == path:
            raise PermissionError(13, "Permission denied", str(p))
        return real_lstat(p, *args, **kwargs)
    monkeypatch.setattr(safe_files, "read_regular", read_regular)
    before, listing = _seen(path), _settings_dir_listing()
    monkeypatch.setattr(config.os, "lstat", lstat)
    assert config._settings_read(path, kind)[:2] == (config.UNUSABLE, None)
    assert reads_nothing()
    _no_writes(monkeypatch)
    assert write() is False
    monkeypatch.setattr(config.os, "lstat", real_lstat)
    assert _seen(path) == before and _settings_dir_listing() == listing
    assert [t[:2] for t in settings] == [(name, False)]


@pytest.mark.parametrize("name", list(SETTINGS_FILES))
def test_a_missing_settings_file_is_made(settings, name):
    """Nothing there (the settings folder there or not): read as nothing,
    written as before."""
    where, kind, write, reads_nothing = SETTINGS_FILES[name]
    path = where()
    path.parent.rmdir()
    assert config._settings_read(path, kind) == (config.MISSING, None, None)
    assert reads_nothing()
    assert write() is True and path.is_file() and not settings
    assert config._settings_read(path, kind)[0] == config.OK
    assert _settings_dir_listing() == [path.name]


def test_settings_are_still_read_leniently(settings):
    """NaN, keys given twice and values of the wrong kind are read as ever;
    a change keeps the rest, NaN written again as NaN."""
    config.APP_SETTINGS_FILE.write_text(
        '{"theme": "a", "theme": "carbon", "corner_radius": NaN, "layout": [1]}')
    assert config.get_text("theme") == "carbon" and config.get_text("layout") is None
    assert math.isnan(config.get_setting("corner_radius"))
    assert config.set_setting("language", "de") is True
    assert config.APP_SETTINGS_FILE.read_text() == (
        '{\n  "corner_radius": NaN,\n  "language": "de",\n  "layout": [\n    1\n  ],\n'
        '  "theme": "carbon"\n}')
    config.GAMES_FILE.write_text('[{"game": "steam:1", "auto": NaN}, "junk", {"game": 5}]')
    assert config.read_games() == ([{"game": "steam:1", "name": "steam:1",
                                     "preset": None, "auto": True}], config.OK)
    assert not settings


# -- how deep a settings file may be nested (MAX_SETTINGS_DEPTH) ---------------

@pytest.mark.parametrize("name", list(SETTINGS_FILES))
@pytest.mark.parametrize("depth", [63, 64, 65])
def test_settings_file_nesting_limit(settings, monkeypatch, name, depth):
    """Up to 64 levels (the file's object or list counted) are read; 65
    are refused before json.loads() is given them."""
    where, kind, _write, _reads = SETTINGS_FILES[name]
    raw = _deep(kind, depth)
    expected = json.loads(raw) if depth <= 64 else None     # before the spy
    where().write_bytes(raw)
    seen, refused = _loads_spy(monkeypatch, [raw.decode()] if depth > 64 else [])
    state, data, _why = config._settings_read(where(), kind)
    if depth <= 64:
        assert state == config.OK and data == expected
        assert seen == [len(raw)]
    else:
        assert (state, data) == (config.UNUSABLE, None) and seen == []
    assert not refused


def test_brackets_in_setting_strings_dont_count(settings, monkeypatch):
    """Brackets in strings (also escaped quotes before them) are no
    levels: 64 levels with them are read."""
    raw = ('{"key": "' + "[{" * 100 + chr(92) + '"[[", "x": '
           + "[" * 63 + "]" * 63 + "}")
    config.APP_SETTINGS_FILE.write_text(raw)
    seen, refused = _loads_spy(monkeypatch)
    assert config.get_text("key") == "[{" * 100 + '"[['
    assert config.get_setting("x") == _nest([], 62)
    assert seen == [len(raw)] * 2 and not refused


def test_a_recursion_error_reading_a_settings_file_makes_it_unusable(settings,
                                                                    monkeypatch):
    """Where json.loads() gives up with RecursionError within the limit,
    the file is unusable, not missing: left alone."""
    config.APP_SETTINGS_FILE.write_text('{"theme": "carbon"}')
    before = _seen(config.APP_SETTINGS_FILE)

    def too_deep(*args, **kwargs):
        raise RecursionError("maximum recursion depth exceeded")
    monkeypatch.setattr(config.json, "loads", too_deep)
    assert config._settings_read(config.APP_SETTINGS_FILE) == (
        config.UNUSABLE, None, "is nested too deeply")
    _no_writes(monkeypatch)
    assert config.set_setting("language", "de") is False
    assert _seen(config.APP_SETTINGS_FILE) == before


@pytest.mark.parametrize("name", ["app.json", "games.json", "axes.json"])
def test_nothing_nested_too_deeply_is_written(settings, monkeypatch, name):
    """Data that would make a file nested deeper than the limit, which
    reading would refuse, isn't written: False, the file as it was; 64
    levels are written. (slot_names.json only stores texts in objects.)"""
    where, kind, _write, _reads = SETTINGS_FILES[name]
    path = where()
    usable = b"{}" if kind is dict else b"[]"
    path.write_bytes(usable)

    def write(levels):          # the file levels deep, its object or list counted
        if name == "app.json":              # {"deep": lists}
            return config.set_setting("deep", _nest(1, levels - 1))
        if name == "games.json":            # [{"note": lists}]
            return config.save_games([dict(GAME, note=_nest(1, levels - 2))])
        # {"before_hidden": {"Pedals:1": lists}}
        return config.save_axis_roles({}, {"Pedals:1": _nest(1, levels - 2)})
    seen, refused = _loads_spy(monkeypatch)
    assert write(65) is False and path.read_bytes() == usable
    assert [t[:2] for t in settings] == [(name, False)]
    assert "nested too deeply" in settings[0][2]
    assert write(64) is True
    assert config._settings_read(path, kind)[0] == config.OK
    assert not refused


@pytest.mark.parametrize("value, why", [
    (object(), "is not JSON serializable"),
    ({1: "a", "b": "c"}, "can't be written"),           # keys can't be sorted
], ids=["no-json", "unsortable-keys"])
def test_settings_that_cant_be_written_as_json_are_not_written(settings, monkeypatch,
                                                               value, why):
    """json.dumps() refusing the data: False, the file as it was, told."""
    config.APP_SETTINGS_FILE.write_text('{"theme": "carbon"}')
    before = _seen(config.APP_SETTINGS_FILE)
    _no_writes(monkeypatch)
    assert config.set_setting("x", value) is False
    assert _seen(config.APP_SETTINGS_FILE) == before
    assert len(settings) == 1 and why in settings[0][2]


def test_a_recursion_error_writing_settings_writes_nothing(settings, monkeypatch):
    """Where json.dumps() gives up with RecursionError: False, nothing
    written; NaN is still written as before (allow_nan kept)."""
    config.GAMES_FILE.write_text("[]")

    def too_deep(*args, **kwargs):
        raise RecursionError("maximum recursion depth exceeded")
    monkeypatch.setattr(config.json, "dumps", too_deep)
    _no_writes(monkeypatch)
    assert config.save_games([dict(GAME)]) is False
    assert config.GAMES_FILE.read_text() == "[]"
    assert settings == [("games.json", False, "can't be written: nested too deeply")]


def test_nan_is_still_written(settings):
    assert config.set_setting("x", float("nan")) is True
    assert config.APP_SETTINGS_FILE.read_text() == '{\n  "x": NaN\n}'


def test_a_settings_write_that_fails_is_false(settings, monkeypatch):
    """write_file() failing (e.g. a full disk): False, told once for the
    same failure, the file as it was, no .part file left."""
    config.AXES_FILE.write_text('{"Pedals:1": "brake"}')
    before, listing = _seen(config.AXES_FILE), _settings_dir_listing()

    def disk_full(path, data):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(safe_files, "write_file", disk_full)
    assert config.save_axis_roles({"Pedals:1": "throttle"}) is False
    assert config.save_axis_roles({"Pedals:1": "throttle"}) is False
    assert _seen(config.AXES_FILE) == before and _settings_dir_listing() == listing
    assert settings == [("axes.json", False,
                         "can't be written: [Errno 28] No space left on device")]


# -- the state a holder read a file in (save_games(), save_axis_roles()) --------

def _games_held():
    games, loaded = config.read_games()
    return games, loaded


def _axes_held():
    roles, before, loaded = config.read_axis_roles()
    return (roles, before), loaded


HELD = {
    "games": (lambda: config.GAMES_FILE, _games_held,
              lambda data, loaded: config.save_games(data, loaded=loaded),
              [dict(GAME)], b'[{"game": "steam:9", "name": "Kept"}]', b"[1, "),
    "axes": (lambda: config.AXES_FILE, _axes_held,
             lambda data, loaded: config.save_axis_roles(*data, loaded=loaded),
             ({"Pedals:1": "brake"}, {}), b'{"Pedals:2": "throttle"}', b"{1, "),
}


@pytest.mark.parametrize("held", list(HELD))
def test_what_was_read_from_an_unusable_file_never_replaces_a_repaired_one(
        settings, monkeypatch, held):
    """Read while damaged, repaired meanwhile: the stand-in held isn't
    written over the repaired file, even though it can be used now; other
    readers don't change that. Read again, it is written as usual."""
    where, read, save, change, repaired, damaged = HELD[held]
    path = where()
    path.write_bytes(damaged)
    data, loaded = read()
    assert loaded == config.UNUSABLE
    path.write_bytes(repaired)                          # repaired outside
    before = _seen(path)
    # Other readers see it as it is now; the state held stays what it was
    assert config.read_games()[1] == config.OK or held != "games"
    assert config.read_axis_roles()[2] == config.OK or held != "axes"
    config.load_games()
    real = safe_files.write_file
    _no_writes(monkeypatch)
    assert save(change, loaded) is False
    assert _seen(path) == before
    assert [t[:2] for t in settings] == [(path.name, False)]
    assert "read it again first" in settings[0][2]
    monkeypatch.setattr(safe_files, "write_file", real)
    data, loaded = read()                               # read again
    assert loaded == config.OK
    assert save(change, loaded) is True
    assert read() == (change, config.OK)


@pytest.mark.parametrize("held", list(HELD))
def test_what_was_read_from_an_unusable_file_isnt_written_after_it_went(
        settings, monkeypatch, held):
    """Damaged, then removed outside: nothing is made from the stand-in;
    read again (missing), it is made."""
    where, read, save, change, _repaired, damaged = HELD[held]
    path = where()
    path.write_bytes(damaged)
    data, loaded = read()
    path.unlink()
    real = safe_files.write_file
    _no_writes(monkeypatch)
    assert save(change, loaded) is False and not os.path.lexists(path)
    monkeypatch.setattr(safe_files, "write_file", real)
    data, loaded = read()
    assert loaded == config.MISSING
    assert save(change, loaded) is True and read() == (change, config.OK)


@pytest.mark.parametrize("made", ["usable", "damaged", "broken-symlink"])
@pytest.mark.parametrize("held", list(HELD))
def test_what_was_read_while_missing_isnt_written_over_a_file_made_meanwhile(
        settings, monkeypatch, held, made):
    """AK3c: read while missing, a file (or any entry) made meanwhile: not
    written over; read again, written as usual if it can be used."""
    where, read, save, change, repaired, damaged = HELD[held]
    path = where()
    data, loaded = read()
    assert loaded == config.MISSING
    if made == "broken-symlink":
        _make_entry(path, made)
    else:
        path.write_bytes(repaired if made == "usable" else damaged)
    before = _seen(path)
    real = safe_files.write_file
    _no_writes(monkeypatch)
    assert save(change, loaded) is False and _seen(path) == before
    assert len(settings) == 1
    monkeypatch.setattr(safe_files, "write_file", real)
    data, loaded = read()
    if made == "usable":
        assert loaded == config.OK
        assert save(change, loaded) is True and read() == (change, config.OK)
    else:
        assert loaded == config.UNUSABLE
        assert save(change, loaded) is False and _seen(path) == before


@pytest.mark.parametrize("held", list(HELD))
def test_what_was_read_as_it_was_is_checked_again_before_writing(settings,
                                                                 monkeypatch, held):
    """Read as it was: written while the file can still be used, also made
    again if it went meanwhile; not over a file damaged meanwhile."""
    where, read, save, change, repaired, damaged = HELD[held]
    path = where()
    path.write_bytes(repaired)
    data, loaded = read()
    assert loaded == config.OK
    path.write_bytes(damaged)
    before = _seen(path)
    real = safe_files.write_file
    _no_writes(monkeypatch)
    assert save(change, loaded) is False and _seen(path) == before
    monkeypatch.setattr(safe_files, "write_file", real)
    path.unlink()                                       # gone meanwhile
    assert save(change, loaded) is True and read() == (change, config.OK)


@pytest.mark.parametrize("held", list(HELD))
def test_writing_without_a_state_checks_only_the_file_now(settings, monkeypatch, held):
    """No state given (callers not changed yet): the file as it is now is
    checked, as by the other settings writes; a state that is none of the
    three is a mistake."""
    where, read, save, change, repaired, damaged = HELD[held]
    path = where()
    path.write_bytes(damaged)
    assert save(change, None) is False and path.read_bytes() == damaged
    path.write_bytes(repaired)
    assert save(change, None) is True and read() == (change, config.OK)
    with pytest.raises(TypeError):
        save(change, "fine")


def test_axis_roles_are_read_once(settings, monkeypatch):
    """Roles, roles before hidden and the state come from one reading."""
    config.AXES_FILE.write_text(
        '{"Pedals:1": "hidden", "Pedals:2": 3, "before_hidden": {"Pedals:1": "brake"}}')
    seen, refused = _loads_spy(monkeypatch)
    assert config.read_axis_roles() == ({"Pedals:1": "hidden"},
                                        {"Pedals:1": "brake"}, config.OK)
    assert len(seen) == 1 and not refused


# -- telling a refusal (set_refusal_listener()) --------------------------------

def test_a_refusal_is_told_once_and_one_of_an_automatic_write_hides_none(
        settings, caplog):
    """The same refusal again is neither logged nor told again; one of an
    automatic write doesn't keep the same one asked for from being told,
    and the reverse; a changed file is a new refusal."""
    config.APP_SETTINGS_FILE.write_bytes(b"{nope")
    with caplog.at_level("WARNING", logger="understeer.config"):
        for _ in range(3):
            assert config.set_setting("update_checked", 1, automatic=True) is False
        assert config.set_setting("theme", "carbon") is False
        assert config.set_setting("theme", "dark") is False
        assert config.set_setting("update_checked", 2, automatic=True) is False
    assert [t[:2] for t in settings] == [("app.json", True), ("app.json", False)]
    assert len(caplog.records) == 2
    assert "(automatic)" in caplog.messages[0] and "(automatic)" not in caplog.messages[1]
    config.APP_SETTINGS_FILE.write_bytes(b"[1, 2]")     # damaged otherwise
    assert config.set_setting("theme", "carbon") is False
    assert [t[:2] for t in settings][2:] == [("app.json", False)]
    assert "holds no object" in settings[2][2]


def test_a_refusal_is_new_again_after_a_write(settings):
    """Written once the file could be used again, a later refusal is told
    again."""
    config.SLOT_NAMES_FILE.write_bytes(b"[")
    assert config.save_slot_name("0EB7:0020", 1, "A") is False
    config.SLOT_NAMES_FILE.write_bytes(b"{}")
    assert config.save_slot_name("0EB7:0020", 1, "A") is True
    config.SLOT_NAMES_FILE.write_bytes(b"[")
    assert config.save_slot_name("0EB7:0020", 1, "A") is False
    assert [t[:2] for t in settings] == [("slot_names.json", False)] * 2


def test_logging_and_telling_are_remembered_apart(settings, monkeypatch, caplog):
    """Refused while nobody listens: logged, told to nobody. Listened to
    later, the same refusal is told (not logged again)."""
    config.set_refusal_listener(None)
    config.AXES_FILE.write_bytes(b"{")
    with caplog.at_level("WARNING", logger="understeer.config"):
        assert config.save_axis_roles({"Pedals:1": "brake"}) is False
        told = []
        config.set_refusal_listener(lambda *a: told.append(a))
        assert config.save_axis_roles({"Pedals:1": "brake"}) is False
        assert config.save_axis_roles({"Pedals:1": "brake"}) is False
    assert len(caplog.records) == 1 and len(told) == 1
    assert told[0][0] == config.AXES_FILE and told[0][1] is False


# -- settings written as planned (an import, plan_settings()) ------------------

def _merge_into(old, new):
    return {**(old or {}), **new}


def test_a_plan_of_a_missing_file_makes_it_and_notes_the_write(settings):
    path = config.SLOT_NAMES_FILE
    plan = config.plan_settings(path, {"m": {"1": "A"}}, _merge_into, sort_keys=True)
    assert plan.state == config.MISSING and not path.exists()   # nothing written yet
    config._logged[(path, False)] = config._told[(path, False)] = ("before", None)
    path.parent.mkdir(parents=True, exist_ok=True)
    config.write_planned(plan, config.import_target(path))
    assert path.read_text() == json.dumps({"m": {"1": "A"}}, indent=2, sort_keys=True)
    assert stat.S_IMODE(os.lstat(path).st_mode) == 0o600      # written as an import writes
    assert (path, False) not in config._logged and (path, False) not in config._told
    assert settings == []


@pytest.mark.parametrize("raw", [b"{", b"", b"\xff", b"[]", b"[" * 65 + b"]" * 65],
                         ids=["no-json", "empty", "no-utf8", "no-object", "too-deep"])
def test_a_file_that_cant_be_used_is_never_planned_over(settings, raw):
    """Not taken as missing; merge() not even asked; nobody told."""
    path = config.APP_SETTINGS_FILE
    path.write_bytes(raw)
    asked = []
    with pytest.raises(config.SettingsFileError) as refused:
        config.plan_settings(path, {"a": 1}, lambda old, new: asked.append(old) or new)
    assert str(refused.value).startswith("app.json ")
    assert asked == [] and path.read_bytes() == raw and settings == []


def test_what_is_planned_is_checked(settings):
    """What comes in and what merge() makes: of the kind, JSON, not too deep."""
    deep = {}
    for _ in range(64):             # 65 objects in each other: small, built here
        deep = {"a": deep}
    for new, merge, why in (
            ([1], _merge_into, "app.json to import holds no object"),
            (deep, _merge_into, "app.json to import can't be written: nested too deeply"),
            ({"a": 1}, lambda old, new: [new], "app.json holds no object once merged"),
            ({"a": 1}, lambda old, new: deep, "app.json can't be written: nested too deeply"),
            ({"a": 1}, lambda old, new: {"x": {1}}, "app.json can't be written: ")):
        with pytest.raises(config.SettingsFileError) as refused:
            config.plan_settings(config.APP_SETTINGS_FILE, new, merge)
        assert str(refused.value).startswith(why)
    with pytest.raises(TypeError):
        config.plan_settings(config.APP_SETTINGS_FILE, {}, _merge_into, kind=str)
    assert not config.APP_SETTINGS_FILE.exists() and settings == []


def test_a_planned_write_is_refused_without_telling(settings):
    """Unusable since it was planned, or there now though it was missing:
    not written, and the listener not told (the caller tells)."""
    path = config.APP_SETTINGS_FILE
    path.write_text('{"layout": "compact"}')
    plan = config.plan_settings(path, {"theme": "dark"}, _merge_into, sort_keys=True)
    assert plan.state == config.OK
    path.write_bytes(b"{damaged")

    def write_planned(plan):
        return config.write_planned(plan, config.import_target(plan.path))
    for step in (config.check_planned, write_planned):
        with pytest.raises(config.SettingsFileError):
            step(plan)
    assert path.read_bytes() == b"{damaged"
    plan = config.plan_settings(config.AXES_FILE, {"P:1": "brake"}, _merge_into)
    config.AXES_FILE.write_text("{}")
    for step in (config.check_planned, write_planned):
        with pytest.raises(config.SettingsFileError, match="axes.json"):
            step(plan)
    assert config.AXES_FILE.read_text() == "{}"
    assert settings == []
    with pytest.raises(TypeError):
        config.check_planned(("not", "a", "plan"))


@pytest.mark.parametrize("error,noted", [("WriteRefused", False), ("WriteUnfinished", True)])
def test_a_planned_write_that_fails_raises_its_error(settings, monkeypatch, error, noted):
    """Not a SettingsFileError; noted as written (_written()) only once
    the file was replaced (WriteUnfinished: what followed failed)."""
    path = config.AXES_FILE
    plan = config.plan_settings(path, {"P:1": "brake"}, _merge_into)
    path.parent.mkdir(parents=True, exist_ok=True)
    target = config.import_target(path)
    given = []

    def full(target, data, folder=None):     # writes nothing
        given.append((target, data, folder))
        raise getattr(config, error)(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(config, "write_import_file", full)
    config._logged[(path, False)] = ("before", None)
    with pytest.raises(getattr(config, error)) as failed:
        config.write_planned(plan, target)
    assert failed.value.errno == errno.ENOSPC
    assert not isinstance(failed.value, config.SettingsFileError)
    assert given == [(target, plan.text, None)]
    assert ((path, False) not in config._logged) is noted
    assert not path.exists() and settings == []


def test_a_planned_write_takes_only_the_target_of_its_file(settings):
    plan = config.plan_settings(config.AXES_FILE, {"P:1": "brake"}, _merge_into)
    config.AXES_FILE.parent.mkdir(parents=True, exist_ok=True)
    for wrong in (None, config.AXES_FILE, config.import_target(config.APP_SETTINGS_FILE)):
        with pytest.raises(TypeError):
            config.write_planned(plan, wrong)
    assert not config.AXES_FILE.exists() and settings == []


# -- folders: kept in app.json --------------------------------------------------

def _two_presets_in_wrc():
    a = config.preset_path("Rally")
    b = config.preset_path("Climb")
    config.write_preset(a, "Rally", {"FF": 50}, "WRC")
    config.write_preset(b, "Climb", {"FF": 60}, "WRC")
    return {p: p.read_bytes() for p in (a, b)}


@pytest.mark.parametrize("step", ["rename", "merge", "delete", "new-empty"])
def test_folder_steps_needing_app_json_are_refused_before_anything_moves(
        settings, monkeypatch, step):
    """Renaming or deleting a folder and keeping an empty one need the
    folders kept: with app.json unusable, SettingsFileError before any
    preset is touched; app.json and every preset as they were."""
    presets = _two_presets_in_wrc()
    config.APP_SETTINGS_FILE.write_bytes(b"{nope")
    before = _seen(config.APP_SETTINGS_FILE)
    _no_writes(monkeypatch)
    with pytest.raises(config.SettingsFileError) as e:
        if step == "rename":
            config.rename_folder("WRC", "Gravel")
        elif step == "merge":
            config.rename_folder("WRC", None)
        elif step == "delete":
            config.delete_folder("WRC")
        else:
            config.add_folder("Empty", strict=True)
    assert isinstance(e.value, OSError) and "app.json" in str(e.value)
    assert {p: p.read_bytes() for p in presets} == presets
    assert _seen(config.APP_SETTINGS_FILE) == before
    assert [t[:2] for t in settings] == [("app.json", False)]


def test_a_failed_write_of_the_folders_stops_a_rename(settings, monkeypatch):
    """Not only checked: writing app.json failing stops renaming before
    any preset moves."""
    presets = _two_presets_in_wrc()
    config.APP_SETTINGS_FILE.write_text("{}")

    def write_file(target, data, folder=None):
        if target.path == config.APP_SETTINGS_FILE:
            raise OSError(28, "No space left on device")
        raise AssertionError(f"write attempted for {target.path}")
    monkeypatch.setattr(config, "write_import_file", write_file)
    with pytest.raises(config.SettingsFileError, match="No space left"):
        config.rename_folder("WRC", "Gravel")
    assert {p: p.read_bytes() for p in presets} == presets
    assert config.APP_SETTINGS_FILE.read_text() == "{}"


@pytest.mark.parametrize("operation", ["move", "rename", "merge", "keep"])
def test_folder_changes_only_edit_the_folder(home, operation):
    original = {
        "name": "Custom name", "folder": "WRC", "values": {"FF": 52, "Future": [1]},
        "author": {"name": "Rally driver", "badges": [None, "Club"]},
        "wheelbase": "CSL DD", "description": "Gravel", "format": 8,
    }
    first = _preset_bytes_file("A", json.dumps(original))
    second = _preset_bytes_file("B", json.dumps(dict(original, name=False)))
    unrelated = _preset_bytes_file("C", '{"folder":"Track","values":{}}\n')
    config.set_setting("language", "de")
    app = config.APP_SETTINGS_FILE
    before = _files()
    if operation == "move":
        assert config.set_preset_folder(first, "track")
        moved, folder = [first], "Track"
    elif operation == "keep":
        assert config.delete_folder("WRC") == 2
        moved, folder = [first, second], None
    else:
        folder = "Gravel" if operation == "rename" else "Track"
        assert config.rename_folder("WRC", folder) == 2
        moved = [first, second]
    for path in moved:
        expected = json.loads(before[path.name])
        if folder is None:
            expected.pop("folder")
        else:
            expected["folder"] = folder
        assert json.loads(path.read_bytes()) == expected
    assert unrelated.read_bytes() == before[unrelated.name]
    if operation == "move":
        assert second.read_bytes() == before[second.name]
    assert json.loads(app.read_bytes())["language"] == "de"
    assert set(_files()) == set(before) and _no_part_files()


@pytest.mark.parametrize("operation", ["rename", "merge", "keep"])
def test_invalid_last_folder_source_refuses_every_write(home, monkeypatch, operation):
    _two_presets_in_wrc()
    _preset_bytes_file("Z", '{"folder":"WRC","values":[5],"extra":true}')
    _preset_bytes_file("Unrelated", '{"folder":"Track","values":{}}\n')
    before = _files()

    def no_write(*_args):
        pytest.fail("an invalid visible preset reached a writer")

    monkeypatch.setattr(config, "write_import_file", no_write)
    monkeypatch.setattr(config, "make_import_folder", no_write)
    with pytest.raises(ValueError, match="Z.json holds no preset"):
        if operation == "keep":
            config.delete_folder("WRC")
        else:
            config.rename_folder("WRC", "Gravel" if operation == "rename" else "Track")
    assert _files() == before


def test_unreadable_preset_stays_visible_and_is_never_moved(home, monkeypatch):
    presets = _two_presets_in_wrc()
    unreadable = _preset_bytes_file("Unreadable", '{"folder":"WRC","values":{}}')
    original = unreadable.read_bytes()
    real_open = os.open

    def open_except_preset(path, *args, **kwargs):
        if path in (unreadable, unreadable.name):
            raise PermissionError(errno.EACCES, "cannot read test preset")
        return real_open(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(config.os, "open", open_except_preset)
        assert (None, [("Unreadable", unreadable)]) in config.list_presets_by_folder()
        with pytest.raises(PermissionError, match="cannot read test preset"):
            config.set_preset_folder(unreadable, "New")
        assert "New" not in config.list_folders()
        assert config.rename_folder("WRC", "Gravel") == 2
    assert unreadable.read_bytes() == original
    assert all(config.preset_folder(path) == "Gravel" for path in presets)


def test_folder_sources_changed_during_preflight_are_not_overwritten(home, monkeypatch):
    presets = _two_presets_in_wrc()
    changed = config.preset_path("Rally")
    before = _files()
    real_plan = config._plan_folder_list
    replacement = b'{"folder":"WRC","values":{"FF":90},"new":true}'

    def plan_then_edit(change):
        plan = real_plan(change)
        changed.write_bytes(replacement)
        return plan

    monkeypatch.setattr(config, "_plan_folder_list", plan_then_edit)
    with pytest.raises(OSError, match="preset changed since it was checked"):
        config.rename_folder("WRC", "Gravel")
    before[changed.name] = replacement
    assert _files() == before
    assert all(config.preset_folder(path) == "WRC" for path in presets)


@pytest.mark.parametrize("failure", ["io", "external edit", "after publish"])
def test_folder_change_stops_after_a_partial_write(home, monkeypatch, failure):
    _two_presets_in_wrc()
    second = config.preset_path("Rally")
    last = _preset_bytes_file("Z", '{"folder":"WRC","values":{},"id":"last"}')
    unrelated = _preset_bytes_file("Track", '{"folder":"Track","values":{}}')
    before = _files()
    real_write = config.write_import_file
    calls = []
    edited = b'{"folder":"WRC","values":{"FF":87},"new":true}'

    def write(target, data, folder=None):
        calls.append(target.path)
        if target.path == second:
            if failure == "io":
                raise config.WriteRefused(errno.ENOSPC, "disk full")
            if failure == "external edit":
                second.write_bytes(edited)
            if failure == "after publish":
                real_write(target, data, folder)
                raise config.WriteUnfinished(errno.EIO, "sync failed after replace")
        return real_write(target, data, folder)

    monkeypatch.setattr(config, "write_import_file", write)
    with pytest.raises(config.FolderChangeIncomplete) as exc:
        config.rename_folder("WRC", "Gravel")
    first = config.preset_path("Climb")
    assert calls == [config.APP_SETTINGS_FILE, first, second]
    assert (exc.value.moved, exc.value.total) == (
        2 if failure == "after publish" else 1, 3)
    assert config.preset_folder(first) == "Gravel"
    if failure == "after publish":
        assert config.preset_folder(second) == "Gravel"
    else:
        assert second.read_bytes() == (edited if failure == "external edit"
                                       else before[second.name])
    assert config.get_setting("preset_folders") == ["Gravel"]
    assert all(path.read_bytes() == before[path.name] for path in (last, unrelated))
    assert _no_part_files()


def test_folder_list_published_before_io_failure_is_reported(home, monkeypatch):
    presets = _two_presets_in_wrc()
    real_write = config.write_import_file

    def write(target, data, folder=None):
        assert target.path == config.APP_SETTINGS_FILE
        real_write(target, data, folder)
        raise config.WriteUnfinished(errno.EIO, "sync failed after replace")

    monkeypatch.setattr(config, "write_import_file", write)
    with pytest.raises(config.FolderChangeIncomplete, match="sync failed") as exc:
        config.delete_folder("WRC")
    assert (exc.value.moved, exc.value.total) == (0, 2)
    assert config.get_setting("preset_folders") is None
    assert {path: path.read_bytes() for path in presets} == presets


@pytest.mark.parametrize("app", [None, "{}", '{"preset_folders": ["Kept"]}'])
def test_no_folder_is_left_of_a_preset_that_couldnt_be_moved(home, monkeypatch, app):
    """V4: the new folder was kept in app.json before the preset was
    written, and stayed there empty if that failed."""
    presets = _two_presets_in_wrc()
    if app is not None:
        config.APP_SETTINGS_FILE.write_text(app)
    before, folders = _files(), config.list_folders()

    def write(target, data, folder=None):
        assert target.path == config.preset_path("Climb")
        raise config.WriteRefused(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(config, "write_import_file", write)
    with pytest.raises(config.WriteRefused, match="not permitted"):
        config.set_preset_folder(config.preset_path("Climb"), "Gravel")
    assert _files() == before and config.list_folders() == folders
    assert {path: path.read_bytes() for path in presets} == presets


def test_a_moved_preset_is_told_as_moved_if_app_json_isnt_synced(home, monkeypatch):
    """Written but not made durable: the preset is in the folder, and the
    folder kept."""
    _two_presets_in_wrc()
    real_write = config.write_import_file

    def write(target, data, folder=None):
        real_write(target, data, folder)
        if target.path == config.APP_SETTINGS_FILE:
            raise config.WriteUnfinished(errno.EIO, "sync failed after replace")

    monkeypatch.setattr(config, "write_import_file", write)
    path = config.preset_path("Climb")
    assert config.set_preset_folder(path, "Gravel") is True
    assert config.preset_folder(path) == "Gravel"
    assert config.get_setting("preset_folders") == ["Gravel", "WRC"]


def test_folder_change_leaves_existing_sidecars_alone(home):
    presets = _two_presets_in_wrc()
    preset = config.preset_path("Climb")
    sidecars = [path.with_suffix(".json.part")
                for path in (preset, config.APP_SETTINGS_FILE)]
    for path in sidecars:
        path.write_bytes(b"already here")
    assert config.rename_folder("WRC", "Gravel") == len(presets)
    assert [path.read_bytes() for path in sidecars] == [b"already here"] * 2


def test_keeping_a_folder_not_strictly_only_tells(settings):
    """Not strict (as when a preset is put back from the bin): the folder
    name is given back, app.json left as it is, the refusal told."""
    config.APP_SETTINGS_FILE.write_bytes(b"{nope")
    assert config.add_folder("Gravel", respell=False) == "Gravel"
    assert config.APP_SETTINGS_FILE.read_bytes() == b"{nope"
    assert [t[:2] for t in settings] == [("app.json", False)]


@pytest.mark.parametrize("step", ["write", "move", "save-new", "save-into"])
def test_a_preset_is_still_written_when_its_folder_cant_be_kept(settings, step):
    """Saving or moving a preset into a new folder writes the preset even
    if the folder can't be added to the folders kept; that it wasn't is
    told apart (False), app.json left as it is."""
    config.APP_SETTINGS_FILE.write_bytes(b"{nope")
    path = config.preset_path("Rally")
    if step == "write":
        assert config.write_preset(path, "Rally", {"FF": 50}, "Gravel") is False
    elif step == "move":
        config.write_preset(path, "Rally", {"FF": 50}, None)
        assert config.set_preset_folder(path, "Gravel") is False
    else:
        expected = config.NEW_PRESET
        if step == "save-into":
            config.write_preset(path, "Rally", {"FF": 50}, None)
            expected = path.read_bytes()
        data = config.update_preset(path, "Rally", {"FF": 70}, expected, "Gravel")
        assert data.folder_kept is False and isinstance(data, dict)
        assert data == json.loads(path.read_text())
    assert config.preset_folder(path) == "Gravel"
    assert config.list_presets_by_folder() == [("Gravel", [("Rally", path)])]
    assert config.APP_SETTINGS_FILE.read_bytes() == b"{nope"
    assert settings and all(t[:2] == ("app.json", False) for t in settings)


@pytest.mark.parametrize("step", ["write", "move", "save", "keep"])
def test_a_preset_in_a_folder_kept_is_a_whole_success(settings, step):
    """With app.json usable: True / folder_kept True, the folder kept;
    nothing told."""
    path = config.preset_path("Rally")
    if step == "write":
        assert config.write_preset(path, "Rally", {"FF": 50}, "Gravel") is True
    elif step == "move":
        config.write_preset(path, "Rally", {"FF": 50})
        assert config.set_preset_folder(path, "Gravel") is True
    elif step == "save":
        data = config.update_preset(path, "Rally", {"FF": 70}, config.NEW_PRESET,
                                    "Gravel")
        assert data.folder_kept is True
    else:
        config.write_preset(path, "Rally", {"FF": 50}, "Gravel")
        assert config.write_preset(path, "Rally", {"FF": 60}) is True   # stays there
        assert config.write_preset(path, "Rally", {"FF": 60}, None) is True
    assert "Gravel" in config.list_folders() and not settings


# -- checking before a change (JSON-3b.2c) ------------------------------------
# A change that needs a settings file (and does more first: the bin,
# pictures, presets) is checked before it starts, by the rules writing
# uses; the check writes nothing and is told as writing is, once.
# file: the check, as the windows make it (with the state held, if any)
CHECKS = {
    "app.json": lambda loaded=None: config.settings_writable(),
    "games.json": lambda loaded=None: config.games_writable(loaded),
    "axes.json": lambda loaded=None: config.axis_roles_writable(loaded),
    "slot_names.json": lambda loaded=None: config._writable(config.SLOT_NAMES_FILE),
}


@pytest.mark.parametrize("content", ["damaged", "wrong-kind", "nested-100000"])
@pytest.mark.parametrize("name", list(SETTINGS_FILES))
def test_a_check_before_a_change_refuses_as_writing_would(settings, monkeypatch,
                                                          name, content):
    """An unusable file: the check is False, writes and parses nothing
    extreme, leaves the file as it was, is told once; writing then is
    refused the same and not told again."""
    where, kind, write, _nothing = SETTINGS_FILES[name]
    path = where()
    path.write_bytes(UNUSABLE_CONTENT[content](kind))
    before, listing = _seen(path), _settings_dir_listing()
    _no_writes(monkeypatch)
    _seen_texts, refused = _loads_spy(monkeypatch)
    assert CHECKS[name]() is False
    assert _seen(path) == before and _settings_dir_listing() == listing
    assert [t[:2] for t in settings] == [(name, False)]
    assert write() is False
    assert _seen(path) == before and len(settings) == 1 and not refused


@pytest.mark.parametrize("state", ["missing", "usable"])
@pytest.mark.parametrize("name", list(SETTINGS_FILES))
def test_a_check_before_a_change_passes_where_writing_would(settings, monkeypatch,
                                                            name, state):
    """Missing or usable: True, nothing written or told."""
    where, kind, _write, _nothing = SETTINGS_FILES[name]
    path = where()
    if state == "usable":
        path.write_bytes(b"{}" if kind is dict else b"[]")
    before = _seen(path) if state == "usable" else None
    _no_writes(monkeypatch)
    assert CHECKS[name]() is True
    if state == "usable":
        assert _seen(path) == before
    else:
        assert not os.path.lexists(path)
    assert not settings


@pytest.mark.parametrize("case", ["repaired", "made-meanwhile", "as-read"])
@pytest.mark.parametrize("held", list(HELD))
def test_a_check_keeps_to_the_state_held(settings, monkeypatch, held, case):
    """With the state the games or roles were read in, as writing them:
    read while unusable, repaired since: False; read while missing, made
    since: False; read as it is: True. Nothing written either way."""
    where, read, _save, _change, repaired, damaged = HELD[held]
    path = where()
    name = "games.json" if held == "games" else "axes.json"
    if case == "repaired":
        path.write_bytes(damaged)
    elif case == "as-read":
        path.write_bytes(repaired)
    _data, loaded = read()
    if case != "as-read":
        path.write_bytes(repaired)                      # changed outside
    before = _seen(path)
    _no_writes(monkeypatch)
    assert CHECKS[name](loaded) is (case == "as-read")
    assert _seen(path) == before
    if case == "as-read":
        assert not settings
    else:
        assert [t[:2] for t in settings] == [(name, False)]
        assert "read it again first" in settings[0][2]


def test_a_check_tells_automatic_apart(settings, monkeypatch):
    """A check for a change nobody asked for (e.g. a cover found by
    itself) is told as automatic; it doesn't hide one asked for."""
    config.GAMES_FILE.write_bytes(b"[1, ")
    _no_writes(monkeypatch)
    assert config.games_writable(automatic=True) is False
    assert config.settings_writable(automatic=True) is True
    assert config.games_writable() is False
    assert [t[:2] for t in settings] == [("games.json", True), ("games.json", False)]
    assert config.save_games([dict(GAME)], automatic=True) is False
    assert len(settings) == 2 and config.GAMES_FILE.read_bytes() == b"[1, "


def test_a_check_with_a_state_it_doesnt_know_raises(settings, monkeypatch):
    _no_writes(monkeypatch)
    with pytest.raises(TypeError):
        config.games_writable("fine")
    with pytest.raises(TypeError):
        config.axis_roles_writable(True)
    assert not settings


def test_a_listener_that_fails_changes_nothing_written(settings, monkeypatch, caplog):
    """The listener raising: the write is refused as before (False, the
    file as it was), the error only logged; not told again."""
    calls = []

    def fails(path, automatic, why):
        calls.append(path.name)
        raise RuntimeError("test: the window is gone")
    config.set_refusal_listener(fails)
    config.APP_SETTINGS_FILE.write_bytes(b'{"theme": ')
    before = _seen(config.APP_SETTINGS_FILE)
    _no_writes(monkeypatch)
    with caplog.at_level("WARNING", logger="understeer.config"):
        assert config.set_setting("theme", "carbon") is False
        assert config.settings_writable() is False
    assert _seen(config.APP_SETTINGS_FILE) == before
    assert calls == ["app.json"]
    assert "test: the window is gone" in caplog.text


# -- pictures chosen for games: the old one goes once the new one is saved ---
# (JSON-3b.2c.2) A new picture is copied under a name of its own, never over
# a file there; a picture is deleted only right in its folder and only
# while no game has it.
@pytest.fixture
def covers(home, monkeypatch):
    """The folder of pictures chosen for games, in the temporary home."""
    folder = config.CONFIG_DIR / "covers"
    monkeypatch.setattr(config, "CUSTOM_COVER_DIR", folder)
    return folder


def _covers_held(folder):
    """(name, bytes) of every entry in the folder of pictures."""
    return sorted((p.name, p.read_bytes()) for p in folder.iterdir()) \
        if folder.is_dir() else []


def _game_with_cover(tmp_path):
    game = {"game": "steam:1", "name": "A", "preset": None, "auto": True}
    old = tmp_path / "old.png"
    old.write_bytes(b"old picture")
    set_game_cover(game, old)
    return game


@pytest.mark.parametrize("suffix", [".png", ".jpg"])
def test_a_copied_picture_replaces_nothing(covers, tmp_path, suffix):
    """The same suffix as the old picture or another: a new name of its
    own each time; the game and the old picture as they were; nothing
    else left (no *.part)."""
    game = _game_with_cover(tmp_path)
    held, before = dict(game), _covers_held(covers)
    source = tmp_path / f"new{suffix}"
    source.write_bytes(b"new picture")
    path, seen = config.copy_game_cover(game, source)
    again, _seen = config.copy_game_cover(game, source)
    assert game == held
    assert path.parent == covers and path.suffix == suffix
    assert seen == safe_files.file_seen(path)
    assert len({path.name, again.name, held["cover"]}) == 3
    assert _covers_held(covers) == sorted(
        before + [(path.name, b"new picture"), (again.name, b"new picture")])


def test_a_new_file_replaces_nothing(covers):
    """write_new_file() with the name taken: FileExistsError, the file
    there as it was, no *.part left."""
    covers.mkdir(parents=True)
    taken = covers / "taken.png"
    taken.write_bytes(b"someone's")
    with pytest.raises(FileExistsError):
        safe_files.write_new_file(taken, b"mine")
    assert _covers_held(covers) == [("taken.png", b"someone's")]


def test_a_picture_changed_since_it_was_known_stays(covers, tmp_path):
    """With what it was seen as: deleted only while it is still that
    file; one changed or put there meanwhile stays (False)."""
    game = _game_with_cover(tmp_path)
    path, seen = config.copy_game_cover(game, tmp_path / "old.png")
    path.unlink()
    path.write_bytes(b"put there meanwhile, longer")
    assert config.delete_game_cover(path, [], seen) is False
    assert path.read_bytes() == b"put there meanwhile, longer"
    assert config.delete_game_cover(path, [], safe_files.file_seen(path)) is True
    assert not os.path.lexists(path)


def test_a_picture_not_copied_leaves_all_as_it_was(covers, tmp_path, monkeypatch):
    """Its name can't be linked (e.g. taken meanwhile): OSError; the game,
    the old picture and the folder as they were, no *.part left."""
    game = _game_with_cover(tmp_path)
    held, before = dict(game), _covers_held(covers)
    source = tmp_path / "new.png"
    source.write_bytes(b"new picture")

    def taken(*_args, **_kwargs):
        raise FileExistsError(17, "test: the name is taken")
    monkeypatch.setattr(config.os, "link", taken)
    with pytest.raises(OSError):
        config.copy_game_cover(game, source)
    assert game == held and _covers_held(covers) == before


def test_a_picture_goes_only_when_nothing_has_it(covers, tmp_path, monkeypatch):
    """Not outside its folder, not while a game has it, kept (False) if
    deleting fails; else gone (True), also if it was gone already."""
    game = _game_with_cover(tmp_path)
    path = config.game_cover_path(game)
    elsewhere = tmp_path / "elsewhere.png"
    elsewhere.write_bytes(b"not a game's")
    assert config.delete_game_cover(elsewhere) is False
    assert elsewhere.read_bytes() == b"not a game's"
    assert config.delete_game_cover(path, [dict(game)]) is False and path.is_file()
    real_unlink = pathlib.Path.unlink

    def fails(self, *_args, **_kwargs):
        raise PermissionError(13, "test: can't be deleted")
    monkeypatch.setattr(pathlib.Path, "unlink", fails)
    assert config.delete_game_cover(path, []) is False and path.is_file()
    monkeypatch.setattr(pathlib.Path, "unlink", real_unlink)
    assert config.delete_game_cover(path, [{"game": "steam:2"}]) is True
    assert not os.path.lexists(path)
    assert config.delete_game_cover(path) is True


# -- 10.5c.2: the settings and preset parsers an import shares ---------------
SETTINGS_BYTES = [b'{"a": 1}', b'{"a": NaN, "a": 2, "b": Infinity}', b"[1, [2]]",
                  b"{not json", b"", b"\xff\xfe", b"5", b"[" * 64 + b"]" * 64,
                  b"[" * 65 + b"]" * 65, b'"[[[[["']


@pytest.mark.parametrize("kind", [dict, list])
@pytest.mark.parametrize("raw", SETTINGS_BYTES)
def test_settings_bytes_are_parsed_as_a_settings_file_is_read(tmp_path, raw, kind):
    """parse_settings() reads bytes as _settings_read() reads a file of
    them: the same data, or ValueError with its why."""
    path = tmp_path / "x.json"
    path.write_bytes(raw)
    state, data, why = config._settings_read(path, kind)
    if state == config.OK:
        parsed = config.parse_settings(raw, kind, "x.json")
        assert json.dumps(parsed) == json.dumps(data)      # NaN as NaN
    else:
        assert state == config.UNUSABLE
        with pytest.raises(ValueError) as refused:
            config.parse_settings(raw, kind, "x.json")
        assert str(refused.value) == f"x.json {why}"


PRESET_BYTES = [b'{"name": "A", "values": {"FF": 5}}', b'{"values": {}}', b"{}",
                b'{"name": "A", "name": "B", "values": {"FF": NaN, "x": Infinity}}',
                b"[]", b"5", b'{"values": []}', b'{"values": 5}', b"{not json",
                b"", b"\xff\xfe",
                b'{"values": {}, "x": ' + b"[" * 63 + b"]" * 63 + b"}",
                b'{"values": {}, "x": ' + b"[" * 64 + b"]" * 64 + b"}"]


@pytest.mark.parametrize("raw", PRESET_BYTES)
def test_preset_bytes_are_checked_as_a_preset_file_is_read(tmp_path, raw):
    """check_preset() takes what read_preset() takes, refuses what it
    refuses (ValueError); parse_preset() stays as strict as it was."""
    path = tmp_path / "x.json"
    path.write_bytes(raw)
    try:
        name, values = config.read_preset(path)
    except ValueError:
        with pytest.raises(ValueError):
            config.check_preset(raw, "x.json")
    else:
        data = config.check_preset(raw, "x.json")
        assert json.dumps(data.get("values", {})) == json.dumps(values)
        assert data.get("name", "x") == name


@pytest.fixture
def never_parsed(monkeypatch):
    """json.loads() of config raises, parses nothing; each text noted."""
    given = []

    class Parser:
        @staticmethod
        def loads(text, **_kwargs):
            given.append(text)
            raise AssertionError("test: parsed")
        dumps = staticmethod(json.dumps)
    monkeypatch.setattr(config, "json", Parser)
    return given


def test_too_deep_is_refused_before_it_is_parsed(never_parsed):
    with pytest.raises(ValueError, match="^x.json is nested too deeply$"):
        config.parse_settings(b"[" * 65 + b"]" * 65, list, "x.json")
    deep = b'{"values": {}, "x": ' + b"{" * 64 + b"}" * 64 + b"}"
    with pytest.raises(ValueError, match="^x.json is nested too deeply to be a preset$"):
        config.check_preset(deep, "x.json")
    assert never_parsed == []


def test_a_recursion_error_of_the_parser_is_a_value_error(monkeypatch):
    class Parser:
        @staticmethod
        def loads(text, **_kwargs):     # parses nothing
            raise RecursionError("test: maximum recursion depth exceeded")
        dumps = staticmethod(json.dumps)
    monkeypatch.setattr(config, "json", Parser)
    with pytest.raises(ValueError, match="^x.json is nested too deeply$"):
        config.parse_settings(b"{}", dict, "x.json")
    with pytest.raises(ValueError, match="^x.json is nested too deeply to be a preset$"):
        config.check_preset(b'{"values": {}}', "x.json")


# -- 10.5d.2a: the import's own way of writing ----------------------------------
@pytest.fixture
def importing(home):
    """CONFIG_DIR/settings there; its path."""
    folder = config.CONFIG_DIR / "settings"
    folder.mkdir(parents=True)
    return folder


@pytest.fixture
def opened(monkeypatch):
    """os.open() watched (every call noted): only a folder (O_DIRECTORY)
    or a new file (O_CREAT, O_EXCL, O_NOFOLLOW: never one there, so never
    a FIFO that could block) is opened; anything else raises
    AssertionError and opens nothing."""
    calls = []
    real = os.open

    def spy(path, flags, mode=0o777, *, dir_fd=None):
        calls.append((str(path), flags))
        new = (flags & os.O_CREAT and flags & os.O_EXCL and flags & os.O_NOFOLLOW)
        if not (flags & os.O_DIRECTORY or new):
            raise AssertionError(f"test: {path} opened as it is (flags {flags:#o})")
        return real(path, flags, mode, dir_fd=dir_fd)
    monkeypatch.setattr(os, "open", spy)
    return calls


@pytest.fixture
def umask():
    """Set the umask for the test (umask(mask)), the old one back after."""
    old = os.umask(0o022)
    yield os.umask
    os.umask(old)


def _listing(folder):
    """{name: (type, inode, bytes of a regular file)} of what is in folder,
    nothing followed or opened but regular files."""
    found = {}
    for name in os.listdir(folder):
        st = os.lstat(folder / name)
        data = (folder / name).read_bytes() if stat.S_ISREG(st.st_mode) else None
        found[name] = (stat.S_IFMT(st.st_mode), st.st_ino, data)
    return found


@pytest.mark.parametrize("mask", [0o000, 0o022, 0o077])
def test_a_new_file_is_written_with_0600(importing, opened, umask, mask):
    umask(mask)
    path = importing / "axes.json"
    target = config.import_target(path)
    assert target.folder is not None and target.seen is None and target.mode is None
    config.write_import_file(target, '{"a": 1}')
    assert path.read_bytes() == b'{"a": 1}'
    assert stat.S_IMODE(os.lstat(path).st_mode) == 0o600
    assert os.listdir(importing) == ["axes.json"]          # no temporary file left


@pytest.mark.parametrize("before,after", [(0o644, 0o644), (0o640, 0o640), (0o600, 0o600),
                                          (0o4755, 0o755), (0o2750, 0o750)],
                         ids=["644", "640", "600", "setuid", "setgid"])
def test_a_file_there_keeps_its_permission_bits_without_special_ones(
        importing, opened, before, after):
    path = importing / "axes.json"
    path.write_bytes(b"{}")
    os.chmod(path, before)
    assert stat.S_IMODE(os.lstat(path).st_mode) == before     # the fixture
    old = os.lstat(path).st_ino
    config.write_import_file(config.import_target(path), b'{"b": 2}')
    assert path.read_bytes() == b'{"b": 2}'
    assert stat.S_IMODE(os.lstat(path).st_mode) == after
    assert os.lstat(path).st_ino != old                       # replaced, not written into
    assert os.listdir(importing) == ["axes.json"]


def _foreign(folder, name, kind, outside):
    path = folder / name
    if kind == "regular":
        path.write_bytes(b"someone else's")
    elif kind == "symlink":
        path.symlink_to(outside)
    elif kind == "hardlink":
        os.link(outside, path)
    else:
        os.mkfifo(path)
    return path


@pytest.mark.parametrize("kind", ["regular", "symlink", "hardlink", "fifo"])
@pytest.mark.parametrize("name", ["axes.json.part", ".understeer-import-foreign.part"])
def test_a_temporary_file_there_already_is_left_alone(
        importing, opened, tmp_path, kind, name):
    """Neither opened (opened: no FIFO can block) nor changed nor deleted."""
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    path = importing / "axes.json"
    path.write_bytes(b"{}")
    _foreign(importing, name, kind, outside)
    before = _listing(importing)
    config.write_import_file(config.import_target(path), b'{"c": 3}')
    after = _listing(importing)
    assert after.pop("axes.json")[2] == b'{"c": 3}'
    before.pop("axes.json")
    assert after == before
    assert outside.read_bytes() == b"outside"
    assert all(not p.endswith(name) for p, _flags in opened)


def test_a_name_taken_for_the_temporary_file_is_never_opened(
        importing, opened, tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    _foreign(importing, "c1.part", "fifo", outside)
    _foreign(importing, "c2.part", "symlink", outside)
    _foreign(importing, "c3.part", "regular", outside)
    names = iter(["c1.part", "c2.part", "c3.part", "free.part"])
    monkeypatch.setattr(safe_files, "_temp_name", lambda: next(names))
    path = importing / "axes.json"
    before = _listing(importing)
    config.write_import_file(config.import_target(path), b"{}")
    after = _listing(importing)
    assert after.pop("axes.json")[2] == b"{}"
    assert after == before                                  # free.part was renamed
    assert outside.read_bytes() == b"outside"
    tried = [p for p, flags in opened if flags & os.O_EXCL]
    assert tried == ["c1.part", "c2.part", "c3.part", "free.part"]


def test_no_free_name_for_the_temporary_file_refuses(importing, opened, tmp_path,
                                                     monkeypatch):
    _foreign(importing, "c1.part", "fifo", tmp_path)
    monkeypatch.setattr(safe_files, "TEMP_TRIES", 3)
    monkeypatch.setattr(safe_files, "_temp_name", lambda: "c1.part")
    path = importing / "axes.json"
    path.write_bytes(b"old")
    before = _listing(importing)
    with pytest.raises(config.WriteRefused):
        config.write_import_file(config.import_target(path), b"new")
    assert _listing(importing) == before
    assert [p for p, flags in opened if flags & os.O_EXCL] == ["c1.part"] * 3


@pytest.mark.parametrize("kind", ["symlink", "fifo", "folder", "broken-symlink"])
def test_a_target_that_isnt_a_regular_file_is_refused(importing, opened, tmp_path, kind):
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    path = importing / "axes.json"
    if kind == "symlink":
        path.symlink_to(outside)
    elif kind == "broken-symlink":
        path.symlink_to(tmp_path / "nowhere")
    elif kind == "fifo":
        os.mkfifo(path)
    else:
        path.mkdir()
    before = _listing(importing)
    with pytest.raises(OSError):
        config.import_target(path)
    assert _listing(importing) == before
    assert outside.read_bytes() == b"outside" and not (tmp_path / "nowhere").exists()


def test_a_target_that_became_a_symlink_is_refused(importing, opened, tmp_path):
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    path = importing / "axes.json"
    target = config.import_target(path)
    path.symlink_to(outside)
    with pytest.raises(config.WriteRefused):
        config.write_import_file(target, b"new")
    assert path.is_symlink() and outside.read_bytes() == b"outside"
    assert os.listdir(importing) == ["axes.json"]


@pytest.mark.parametrize("kind", ["settings-symlink", "settings-file",
                                  "config-symlink", "outside"])
def test_a_folder_that_isnt_one_of_ours_is_refused(home, opened, tmp_path, kind):
    """F2: CONFIG_DIR itself a symlink too."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    cfg = config.CONFIG_DIR
    if kind == "config-symlink":
        cfg.parent.mkdir(parents=True)
        cfg.symlink_to(elsewhere)
        (elsewhere / "settings").mkdir()
        path = cfg / "settings" / "axes.json"
    elif kind == "outside":
        path = elsewhere / "axes.json"
    else:
        cfg.mkdir(parents=True)
        if kind == "settings-symlink":
            (cfg / "settings").symlink_to(elsewhere)
        else:
            (cfg / "settings").write_bytes(b"a file")
        path = cfg / "settings" / "axes.json"
    with pytest.raises(OSError):
        config.import_target(path)
    if kind != "outside":
        with pytest.raises(OSError):
            config.import_folder(path.parent)
    assert sorted(p.name for p in elsewhere.rglob("*")) == (
        ["settings"] if kind == "config-symlink" else [])


@pytest.mark.parametrize("mask", [0o000, 0o022])
def test_missing_folders_are_made_with_0700(home, opened, umask, mask):
    """CONFIG_DIR and settings/ missing: each made in turn, then the file."""
    umask(mask)
    cfg = config.CONFIG_DIR
    cfg.parent.mkdir(parents=True)
    path = cfg / "settings" / "axes.json"
    target = config.import_target(path)
    assert target == config.ImportTarget(path, None, None, None)
    with pytest.raises(config.WriteRefused):
        config.write_import_file(target, b"{}")         # its folder isn't there
    assert not cfg.exists()
    top, settings = config.import_folder(cfg), config.import_folder(cfg / "settings")
    assert top.parent is not None and top.seen is None
    assert settings == config.FolderTarget(cfg / "settings", None, None)
    with pytest.raises(config.WriteRefused):
        config.make_import_folder(settings)             # the folder above is missing
    made = config.make_import_folder(settings, config.make_import_folder(top))
    config.write_import_file(target, b"{}", made)
    assert path.read_bytes() == b"{}"
    for folder in (cfg, cfg / "settings"):
        assert stat.S_IMODE(os.lstat(folder).st_mode) == 0o700
    assert stat.S_IMODE(os.lstat(path).st_mode) == 0o600


def test_a_folder_there_now_is_not_made_again(importing, opened):
    target = config.import_folder(config.CONFIG_DIR / "covers")
    (config.CONFIG_DIR / "covers").mkdir()
    os.chmod(config.CONFIG_DIR / "covers", 0o755)         # whatever the umask is
    with pytest.raises(config.WriteRefused):
        config.make_import_folder(target)
    assert stat.S_IMODE(os.lstat(config.CONFIG_DIR / "covers").st_mode) == 0o755
    with pytest.raises(config.WriteRefused):
        config.make_import_folder(config.import_folder(config.CONFIG_DIR / "covers"))


@pytest.mark.parametrize("change", ["file-changed", "file-appeared", "file-gone",
                                    "folder-replaced"])
def test_a_target_changed_since_it_was_checked_is_not_written(
        importing, opened, change):
    path = importing / "axes.json"
    if change != "file-appeared":
        path.write_bytes(b"old")
    target = config.import_target(path)
    if change == "file-changed":
        path.write_bytes(b"someone else's")
    elif change == "file-appeared":
        path.write_bytes(b"someone else's")
    elif change == "file-gone":
        path.unlink()
    else:
        importing.rename(importing.with_name("settings.old"))
        importing.mkdir()
        path.write_bytes(b"old")
    before = _listing(importing)
    with pytest.raises(config.WriteRefused):
        config.write_import_file(target, b"new")
    assert _listing(importing) == before


def test_a_change_right_before_the_replace_is_not_written_over(
        importing, opened, monkeypatch):
    """Checked again after the temporary file is written (here changed
    while it is made durable): not replaced, our temporary file gone."""
    path = importing / "axes.json"
    path.write_bytes(b"old")
    target = config.import_target(path)
    real_fsync, replaced = os.fsync, []

    def fsync(fd):
        if not path.read_bytes().startswith(b"someone"):
            path.write_bytes(b"someone else's, longer")
        return real_fsync(fd)
    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", lambda *a, **k: replaced.append(a))
    with pytest.raises(config.WriteRefused):
        config.write_import_file(target, b"new")
    assert replaced == []
    assert path.read_bytes() == b"someone else's, longer"
    assert os.listdir(importing) == ["axes.json"]


def _fails(*_args, **_kwargs):
    raise OSError(errno.ENOSPC, "No space left on device")


@pytest.mark.parametrize("call", ["write", "fchmod", "fsync", "replace"])
def test_a_failure_before_the_replace_changes_nothing(importing, opened, monkeypatch,
                                                      call):
    path = importing / "axes.json"
    path.write_bytes(b"old")
    target = config.import_target(path)
    before = _listing(importing)
    monkeypatch.setattr(os, call, _fails)
    with pytest.raises(config.WriteRefused) as refused:
        config.write_import_file(target, b"new")
    assert refused.value.errno == errno.ENOSPC
    assert not isinstance(refused.value, config.WriteUnfinished)
    monkeypatch.undo()
    assert _listing(importing) == before                  # our temporary file gone


def test_a_failure_after_the_replace_is_told_apart(importing, opened, monkeypatch):
    """The folder's fsync() fails: the file holds the new data."""
    path = importing / "axes.json"
    path.write_bytes(b"old")
    target = config.import_target(path)
    real_fsync, calls = os.fsync, []

    def fsync(fd):
        calls.append(fd)
        if len(calls) == 2:                         # the folder, after the replace
            _fails()
        return real_fsync(fd)
    monkeypatch.setattr(os, "fsync", fsync)
    with pytest.raises(config.WriteUnfinished) as unfinished:
        config.write_import_file(target, b"new")
    assert unfinished.value.errno == errno.ENOSPC
    assert not isinstance(unfinished.value, config.WriteRefused)
    assert path.read_bytes() == b"new"
    assert os.listdir(importing) == ["axes.json"]


def test_only_our_own_temporary_file_is_deleted(importing, opened, monkeypatch, caplog):
    """Ours replaced by someone else's under its name before the replace
    fails: that one stays."""
    path = importing / "axes.json"
    path.write_bytes(b"old")
    target = config.import_target(path)
    real_open = os.open

    def replace(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
        os.unlink(src, dir_fd=src_dir_fd)
        fd = real_open(src, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                       0o600, dir_fd=src_dir_fd)
        os.write(fd, b"someone else's")
        os.close(fd)
        _fails()
    monkeypatch.setattr(os, "replace", replace)
    with caplog.at_level("WARNING", logger="understeer.config"):
        with pytest.raises(config.WriteRefused):
            config.write_import_file(target, b"new")
    others = [n for n in os.listdir(importing) if n != "axes.json"]
    assert len(others) == 1 and others[0].startswith(".understeer-import-")
    assert (importing / others[0]).read_bytes() == b"someone else's"
    assert path.read_bytes() == b"old"
    assert any(m.startswith("Not deleted") for m in caplog.messages)


def test_what_isnt_a_target_or_data_is_refused_before_anything(importing, opened):
    path = importing / "axes.json"
    with pytest.raises(TypeError):
        config.write_import_file(path, b"{}")
    with pytest.raises(TypeError):
        config.write_import_file(config.import_target(path), {"a": 1})
    with pytest.raises(TypeError):
        config.make_import_folder(importing)
    assert os.listdir(importing) == []
    assert not [p for p, flags in opened if flags & os.O_CREAT]
    assert issubclass(config.WriteRefused, OSError)
    assert issubclass(config.WriteUnfinished, OSError)
    assert not issubclass(config.WriteRefused, config.WriteUnfinished)
    assert not issubclass(config.WriteUnfinished, config.WriteRefused)


# -- 10.5d.2b: reading what is copied; the temporary file checked again ---------
def test_a_target_is_read_within_its_limit(importing):
    path = importing / "axes.json"
    path.write_bytes(b"0123456789")
    target = config.import_target(path)
    assert config.read_import_target(target, 10) == b"0123456789"     # at the limit
    with pytest.raises(OSError) as refused:
        config.read_import_target(target, 9)
    assert refused.value.errno == errno.EFBIG
    with pytest.raises(TypeError):
        config.read_import_target(config.import_target(importing / "app.json"), 10)


def test_the_limit_holds_for_what_is_read_not_what_stat_said(importing, monkeypatch):
    """The file gives more than its size said: refused once one byte more
    than the limit is read (os.read() here gives bytes of its own, never
    the file's)."""
    path = importing / "axes.json"
    path.write_bytes(b"0123456789")
    target = config.import_target(path)
    asked = []

    def more(fd, n):
        asked.append(n)
        return b"x" * n
    monkeypatch.setattr(os, "read", more)
    with pytest.raises(OSError) as refused:
        config.read_import_target(target, 10)
    assert refused.value.errno == errno.EFBIG
    assert asked == [11]


@pytest.mark.parametrize("change", ["while-read", "before", "symlink", "folder"])
def test_a_target_changed_isnt_read_as_it_was(importing, tmp_path, monkeypatch, change):
    path = importing / "axes.json"
    path.write_bytes(b"{}")
    target = config.import_target(path)
    if change == "before":
        path.write_bytes(b'{"a": 1}')
    elif change == "symlink":
        (tmp_path / "outside").write_bytes(b"outside")
        path.unlink()
        path.symlink_to(tmp_path / "outside")
    elif change == "folder":
        importing.rename(importing.with_name("settings.old"))
        importing.mkdir()
        path.write_bytes(b"{}")
    else:
        real = os.read

        def growing(fd, n):
            if path.read_bytes() == b"{}":
                path.write_bytes(b'{"grown": true}')
            return real(fd, n)
        monkeypatch.setattr(os, "read", growing)
    with pytest.raises(OSError):
        config.read_import_target(target, 1000)


def test_a_temporary_file_no_longer_ours_isnt_put_in_place(importing, opened, monkeypatch):
    """Ours replaced by someone else's under its name after it was written:
    not replaced with it, that one left, the target as it was."""
    path = importing / "axes.json"
    path.write_bytes(b"old")
    target = config.import_target(path)
    real_fsync, replaced = os.fsync, []

    def fsync(fd):
        for name in os.listdir(importing):
            if name.startswith(".understeer-import-"):
                (importing / name).unlink()
                (importing / name).write_bytes(b"someone else's")
        return real_fsync(fd)
    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", lambda *a, **k: replaced.append(a))
    with pytest.raises(config.WriteRefused, match="temporary file was replaced"):
        config.write_import_file(target, b"new")
    assert replaced == []
    assert path.read_bytes() == b"old"
    others = [n for n in os.listdir(importing) if n != "axes.json"]
    assert len(others) == 1 and (importing / others[0]).read_bytes() == b"someone else's"


# -- 10.5i.2: our temporary file told by its descriptor, open until the end -----
class _OwnTemp:
    """The temporary file of our own (made by os.open() with O_CREAT, its
    name starting with prefix) watched through os.open(), os.close(),
    os.stat(), os.replace(), os.link() and os.unlink(), each wrapping
    what is there when made. events: (what, open) for each os.stat()
    ("stat"), os.replace() ("replace"), os.link() ("link") and
    os.unlink() ("unlink") of its name and each os.close() ("close") of
    its descriptor; open: whether that was still open then (not closed,
    fstat() of it the file made). lives: each descriptor os.open()
    gave, one entry for each time its number is given ({"fd", "path",
    "made": (device, inode) as opened, "closed": times closed}); live:
    {number: entry} of those still open; problems: what doesn't fit
    (_closing())."""

    def __init__(self, monkeypatch, prefix):
        self.prefix, self.events = prefix, []
        self.lives, self.live, self.problems = [], {}, []
        self.name = self.fd = self.made = None
        self.closed = False
        self._real = {n: getattr(os, n) for n in
                      ("open", "close", "stat", "replace", "link", "unlink", "fstat")}
        for n in ("open", "close", "stat", "replace", "link", "unlink"):
            monkeypatch.setattr(os, n, getattr(self, "_" + n))

    def is_open(self):
        if self.fd is None or self.closed:
            return False
        try:
            st = self._real["fstat"](self.fd)
        except OSError:
            return False
        return (st.st_dev, st.st_ino) == self.made

    def closed_once(self):
        """At least one descriptor opened, none still open, each closed
        exactly once, no problem seen."""
        return (bool(self.lives) and not self.live and not self.problems
                and all(life["closed"] == 1 for life in self.lives))

    def _identity(self, fd):
        st = self._real["fstat"](fd)
        return st.st_dev, st.st_ino

    def _note(self, what, name):
        if self.name is not None and str(name) == self.name:
            self.events.append((what, self.is_open()))

    def _open(self, path, flags, mode=0o777, *, dir_fd=None):
        fd = self._real["open"](path, flags, mode, dir_fd=dir_fd)
        try:                            # the descriptor is given back in any case
            self._opened(fd, path, flags)
        except BaseException as e:
            self.problems.append(("not watched when opened", fd, str(path), repr(e)))
        return fd

    def _opened(self, fd, path, flags):
        try:
            made = self._identity(fd)
        except OSError as e:
            made = None
            self.problems.append(("no identity when opened", fd, str(path), repr(e)))
        if fd in self.live:             # closed some other way, its number given again
            self.problems.append(("opened while still open", fd, str(path)))
        life = {"fd": fd, "path": str(path), "made": made, "closed": 0}
        self.lives.append(life)
        self.live[fd] = life
        if fd == self.fd:
            self.fd = None              # its number given again: no longer ours
        if flags & os.O_CREAT and os.path.basename(str(path)).startswith(self.prefix):
            self.name, self.fd, self.made = str(path), fd, made
            self.closed = False

    def _close(self, fd):
        try:                            # closed in any case, as asked
            self._closing(fd)
        except BaseException as e:
            self.problems.append(("not watched when closed", fd, repr(e)))
        return self._real["close"](fd)

    def _closing(self, fd):
        """Book the close of fd, right before it is closed: to the one
        opened under its number and still open if it is that file (device
        and inode as opened), else a problem. A descriptor of something
        not opened here (e.g. a pipe of subprocess) is no one's: not
        booked. A number not open at all: closed twice (or never opened),
        a problem. Not told apart: closed twice once the number was given
        to something not opened here."""
        if fd == self.fd:
            self.events.append(("close", self.is_open()))
            self.closed = True
        try:
            now = self._identity(fd)
        except OSError:
            now = None
        life = self.live.pop(fd, None)
        if life is None:
            if now is None:
                self.problems.append(("closed, not open", fd))
            return
        life["closed"] += 1
        if now is None or now != life["made"]:
            self.problems.append(("closed, not the file opened", fd, life["path"]))

    def _stat(self, path, *args, **kwargs):
        self._note("stat", path)
        return self._real["stat"](path, *args, **kwargs)

    def _replace(self, src, dst, **kwargs):
        self._note("replace", src)
        return self._real["replace"](src, dst, **kwargs)

    def _link(self, src, dst, **kwargs):
        self._note("link", src)
        return self._real["link"](src, dst, **kwargs)

    def _unlink(self, path, **kwargs):
        self._note("unlink", path)
        return self._real["unlink"](path, **kwargs)


def _put_theirs(folder, prefix, real_open, real_unlink, real_close):
    """Someone else's file put in place of ours (name starting with
    prefix) in folder: ours deleted, a new one made under its name (as a
    file number freed may be given again at once)."""
    for name in os.listdir(folder):
        if name.startswith(prefix):
            real_unlink(folder / name)
            fd = real_open(folder / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                           0o600)
            os.write(fd, b"someone else's")
            real_close(fd)


def test_our_temporary_file_stays_open_until_it_is_put_in_place(importing, opened,
                                                                 monkeypatch):
    """Its descriptor open while its name is checked as ours and while it
    is put in place, closed once after that; every descriptor once."""
    path = importing / "axes.json"
    path.write_bytes(b"old")
    target = config.import_target(path)
    temp = _OwnTemp(monkeypatch, ".understeer-import-")
    config.write_import_file(target, b"new")
    assert temp.events == [("stat", True), ("replace", True), ("close", True)]
    assert temp.closed_once()
    assert path.read_bytes() == b"new" and os.listdir(importing) == ["axes.json"]


@pytest.mark.parametrize("call", ["write", "fchmod", "fsync", "replace"])
def test_our_temporary_file_stays_open_until_it_is_deleted(importing, opened, monkeypatch,
                                                           call):
    """A failure before the replace: deleted, told as ours by its
    descriptor still open; that closed once after, every one once."""
    path = importing / "axes.json"
    path.write_bytes(b"old")
    target = config.import_target(path)
    before = _listing(importing)
    monkeypatch.setattr(os, call, _fails)
    temp = _OwnTemp(monkeypatch, ".understeer-import-")
    with pytest.raises(config.WriteRefused) as refused:
        config.write_import_file(target, b"new")
    assert refused.value.errno == errno.ENOSPC
    checked = [("stat", True), ("replace", True)] if call == "replace" else []
    assert temp.events == checked + [("stat", True), ("unlink", True), ("close", True)]
    assert temp.closed_once()
    monkeypatch.undo()
    assert _listing(importing) == before


@pytest.mark.parametrize("when", ["before-the-check", "at-the-replace"])
def test_a_file_put_in_place_of_ours_is_neither_put_in_place_nor_deleted(
        importing, opened, monkeypatch, caplog, when):
    """Someone else's under the name of ours (right before the last check,
    or right before the replace fails): not put in place, not deleted;
    ours told by its descriptor, open all along."""
    path = importing / "axes.json"
    path.write_bytes(b"old")
    target = config.import_target(path)
    real = (os.open, os.unlink, os.close)
    real_fsync, replaced = os.fsync, []

    def fsync(fd):
        if when == "before-the-check" and not replaced:
            replaced.append(fd)
            _put_theirs(importing, ".understeer-import-", *real)
        return real_fsync(fd)

    def replace(*_args, **_kwargs):
        _put_theirs(importing, ".understeer-import-", *real)
        _fails()
    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace if when == "at-the-replace" else _fails)
    temp = _OwnTemp(monkeypatch, ".understeer-import-")
    with caplog.at_level("WARNING", logger="understeer.config"):
        with pytest.raises(config.WriteRefused) as refused:
            config.write_import_file(target, b"new")
    if when == "before-the-check":
        assert "temporary file was replaced" in str(refused.value)
        assert temp.events == [("stat", True), ("stat", True), ("close", True)]
    else:
        assert temp.events == [("stat", True), ("replace", True), ("stat", True),
                               ("close", True)]
    assert temp.closed_once()
    others = [n for n in os.listdir(importing) if n != "axes.json"]
    assert len(others) == 1 and others[0].startswith(".understeer-import-")
    assert (importing / others[0]).read_bytes() == b"someone else's"
    assert path.read_bytes() == b"old"
    assert any(m.startswith("Not deleted") for m in caplog.messages)


@pytest.mark.parametrize("case", ["fstat-fails", "symlink", "gone"])
def test_without_proof_of_our_own_nothing_is_deleted(importing, opened, tmp_path,
                                                     monkeypatch, caplog, case):
    """The replace fails, then ours can't be told (its descriptor's
    fstat() fails), a symlink is there instead or nothing: nothing
    deleted, why logged."""
    path = importing / "axes.json"
    path.write_bytes(b"old")
    target = config.import_target(path)
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    real_fstat, failed = os.fstat, []

    def replace(src, _dst, *, src_dir_fd=None, dst_dir_fd=None):
        failed.append(src)
        if case != "fstat-fails":
            os.unlink(src, dir_fd=src_dir_fd)
        if case == "symlink":
            os.symlink(outside, src, dir_fd=src_dir_fd)
        _fails()

    def fstat(fd):
        if failed and case == "fstat-fails":
            raise OSError(errno.EIO, "test: can't be told")
        return real_fstat(fd)
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(os, "fstat", fstat)
    with caplog.at_level("WARNING", logger="understeer.config"):
        with pytest.raises(config.WriteRefused) as refused:
            config.write_import_file(target, b"new")
    assert refused.value.errno == errno.ENOSPC
    monkeypatch.undo()
    assert path.read_bytes() == b"old" and outside.read_bytes() == b"outside"
    others = [n for n in os.listdir(importing) if n != "axes.json"]
    if case == "gone":
        assert others == [] and caplog.messages == []
        return
    [name] = others
    assert name.startswith(".understeer-import-") and name == failed[0]
    if case == "fstat-fails":
        assert (importing / name).read_bytes() == b"new"        # ours, not told: left
        assert any(m.startswith("Could not delete") for m in caplog.messages)
    else:
        assert os.readlink(importing / name) == str(outside)
        assert any(m.startswith("Not deleted") for m in caplog.messages)


@pytest.mark.parametrize("which", ["temporary", "folder"])
def test_a_close_failing_after_the_replace_is_unfinished(importing, opened, monkeypatch,
                                                         which):
    """Closing the temporary file or the folder fails (closed even so) once
    the file was put in place: WriteUnfinished, no WriteRefused; closing
    never tried again."""
    path = importing / "axes.json"
    path.write_bytes(b"old")
    target = config.import_target(path)
    temp = _OwnTemp(monkeypatch, ".understeer-import-")
    real_close, failed = os.close, []

    def close(fd):
        real_close(fd)
        if (not failed and ("replace", True) in temp.events
                and (fd == temp.fd) == (which == "temporary")):
            failed.append(fd)
            raise OSError(errno.EIO, "test: closing failed")
    monkeypatch.setattr(os, "close", close)
    with pytest.raises(config.WriteUnfinished) as unfinished:
        config.write_import_file(target, b"new")
    assert unfinished.value.errno == errno.EIO
    assert not isinstance(unfinished.value, config.WriteRefused)
    assert len(failed) == 1 and temp.closed_once()
    assert temp.events == [("stat", True), ("replace", True), ("close", True)]
    assert path.read_bytes() == b"new" and os.listdir(importing) == ["axes.json"]


def test_a_close_failing_after_an_error_doesnt_hide_it(importing, opened, monkeypatch,
                                                       caplog):
    """The replace fails, then closing the temporary file and the folder
    too (closed even so): WriteRefused of the replace, each closing
    error logged, never tried again; ours deleted."""
    path = importing / "axes.json"
    path.write_bytes(b"old")
    target = config.import_target(path)
    before = _listing(importing)
    failed = []

    def replace(*_args, **_kwargs):
        failed.append("replace")
        _fails()
    monkeypatch.setattr(os, "replace", replace)
    temp = _OwnTemp(monkeypatch, ".understeer-import-")
    real_close = os.close

    def close(fd):
        real_close(fd)
        if failed:
            failed.append(fd)
            raise OSError(errno.EIO, "test: closing failed")
    monkeypatch.setattr(os, "close", close)
    with caplog.at_level("WARNING", logger="understeer.config"):
        with pytest.raises(config.WriteRefused) as refused:
            config.write_import_file(target, b"new")
    assert refused.value.errno == errno.ENOSPC
    assert len(failed) == 3 and temp.closed_once()              # temporary file, folder
    assert sum(m.startswith("Could not close") for m in caplog.messages) == 2
    monkeypatch.undo()
    assert _listing(importing) == before


def _unexpected_replace(*_args, **_kwargs):
    raise AssertionError("an exclusive preset publication must not replace a path")


@pytest.mark.parametrize("place", ["restore", "existing-trash", "new-trash"])
def test_publish_preset_bytes_syncs_and_records_final_identity(home, monkeypatch, place):
    root = config.CONFIG_DIR
    root.mkdir(parents=True)
    folder = root if place == "restore" else root / "trash"
    path = folder / ("A.json" if place == "restore" else "A.preset-trash")
    if place == "existing-trash":
        folder.mkdir()
    raw = b"\xff\nall bytes"
    calls = []
    real_fsync, real_link = os.fsync, os.link

    def fsync(fd):
        st = os.fstat(fd)
        calls.append(("sync", st.st_dev, st.st_ino))
        return real_fsync(fd)

    def link(source, target, *, src_dir_fd, dst_dir_fd, follow_symlinks):
        assert src_dir_fd == dst_dir_fd and not follow_symlinks
        assert os.path.samestat(os.fstat(dst_dir_fd), folder.stat())
        own = os.stat(source, dir_fd=src_dir_fd, follow_symlinks=False)
        assert stat.S_IMODE(own.st_mode) == 0o600 and own.st_nlink == 1
        assert source.endswith(".part") and target == path.name and "/" not in source
        calls.append(("link", own.st_dev, own.st_ino))
        return real_link(source, target, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd,
                         follow_symlinks=follow_symlinks)

    with monkeypatch.context() as m:
        m.setattr(os, "fsync", fsync)
        m.setattr(os, "link", link)
        m.setattr(os, "replace", _unexpected_replace)
        result = config.publish_preset_bytes(path, raw)
    st = path.stat()
    assert result.state is config.PublicationState.CONFIRMED and result.error is None
    assert result.target == config.import_target(path)
    assert st.st_nlink == 1 and path.read_bytes() == raw
    assert set(folder.iterdir()) == {path}
    directory = folder.stat()
    expected = [("sync", st.st_dev, st.st_ino), ("link", st.st_dev, st.st_ino),
                ("sync", directory.st_dev, directory.st_ino)]
    if place == "new-trash":
        parent = root.stat()
        expected.append(("sync", parent.st_dev, parent.st_ino))
    assert calls == expected


@pytest.mark.parametrize("occupied", ["existing", "dangling-symlink", "at-link"])
def test_publish_preset_bytes_preserves_occupied_targets(home, monkeypatch, occupied):
    root = config.CONFIG_DIR
    root.mkdir(parents=True)
    path, missing = root / "A.json", root / "missing"
    if occupied == "existing":
        path.write_bytes(b"occupied")
    elif occupied == "dangling-symlink":
        path.symlink_to(missing)
    held = [path.lstat()] if occupied != "at-link" else []
    links = []
    real_link = os.link

    def link(source, target, **kwargs):
        assert occupied == "at-link" and target == path.name
        assert kwargs["src_dir_fd"] == kwargs["dst_dir_fd"] and not kwargs["follow_symlinks"]
        path.write_bytes(b"occupied")
        held.append(path.lstat())
        links.append((source, target))
        return real_link(source, target, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(os, "link", link)
        m.setattr(os, "replace", _unexpected_replace)
        result = config.publish_preset_bytes(path, b"other bytes")
    assert result.state is config.PublicationState.COLLISION
    assert result.target is None and isinstance(result.error, FileExistsError)
    assert len(links) == (occupied == "at-link")
    assert safe_files.target_identity(path.lstat()) == safe_files.target_identity(held[0])
    if occupied == "dangling-symlink":
        assert path.is_symlink() and path.readlink() == missing and not missing.exists()
    else:
        assert path.read_bytes() == b"occupied"
    assert set(root.iterdir()) == {path}


@pytest.mark.parametrize("fault", [
    "short-write", "write", "flush", "file-fsync", "close", "link", "directory-fsync",
    "parent-fsync", "after-link", "verification", "cleanup",
])
def test_publish_preset_bytes_reports_operation_failures(home, monkeypatch, fault):
    root = config.CONFIG_DIR
    root.mkdir(parents=True)
    path = root / "trash" / "A.preset-trash"
    raw = b"\xfffull payload"
    links = []
    real_fdopen, real_fsync, real_link, real_unlink = os.fdopen, os.fsync, os.link, os.unlink
    verify = config._verified_preset_link

    def refuse():
        raise OSError(errno.EIO, f"synthetic {fault} failure")

    class Stream:
        def __init__(self, fd, mode, closefd):
            assert mode == "wb" and not closefd
            self.out = real_fdopen(fd, mode, closefd=closefd)

        def __enter__(self):
            self.out.__enter__()
            return self

        def __exit__(self, *exc):
            self.out.__exit__(*exc)
            if fault == "close":
                refuse()

        def write(self, data):
            if fault == "write":
                refuse()
            return self.out.write(data[:1] if fault == "short-write" else data)

        def flush(self):
            if fault == "flush":
                refuse()
            self.out.flush()

    def fsync(fd):
        st = os.fstat(fd)
        if ((fault == "file-fsync" and stat.S_ISREG(st.st_mode))
                or (fault == "directory-fsync" and os.path.samestat(st, path.parent.stat()))
                or (fault == "parent-fsync" and os.path.samestat(st, root.stat()))):
            refuse()
        return real_fsync(fd)

    def link(source, target, **kwargs):
        assert target == path.name and kwargs["src_dir_fd"] == kwargs["dst_dir_fd"]
        links.append(target)
        if fault == "link":
            refuse()
        real_link(source, target, **kwargs)
        if fault == "after-link":
            refuse()

    def checked_link(*args):
        if fault == "verification":
            refuse()
        return verify(*args)

    def unlink(name, *, dir_fd=None):
        if fault == "cleanup" and name.endswith(".part") and dir_fd is not None:
            assert os.path.samestat(os.fstat(dir_fd), path.parent.stat())
            refuse()
        return real_unlink(name, dir_fd=dir_fd)

    with monkeypatch.context() as m:
        m.setattr(os, "fdopen", Stream)
        m.setattr(os, "fsync", fsync)
        m.setattr(os, "link", link)
        m.setattr(os, "unlink", unlink)
        m.setattr(os, "replace", _unexpected_replace)
        m.setattr(config, "_verified_preset_link", checked_link)
        result = config.publish_preset_bytes(path, raw)
    assert isinstance(result.error, OSError)
    if fault in {"directory-fsync", "parent-fsync", "after-link", "verification", "cleanup"}:
        assert links == [path.name] and path.read_bytes() == raw
        if fault == "verification":
            assert result.state is config.PublicationState.UNKNOWN and result.target is None
        else:
            assert result.state is config.PublicationState.UNFINISHED
            assert result.target == config.import_target(path)
    else:
        assert result.state is config.PublicationState.UNPUBLISHED and result.target is None
        assert not path.exists()
        assert links == ([path.name] if fault == "link" else [])
    parts = list(path.parent.glob("*.part"))
    if fault == "cleanup":
        [part] = parts
        assert part.read_bytes() == raw and part.samefile(path)
        assert set(path.parent.iterdir()) == {path, part}
    else:
        assert not parts and set(path.parent.iterdir()) == ({path} if path.exists() else set())


@pytest.mark.parametrize("when", ["directory", "before-link", "during-link"])
def test_publish_preset_bytes_refuses_swapped_names(home, monkeypatch, when):
    root = config.CONFIG_DIR
    folder = root / "trash"
    folder.mkdir(parents=True)
    path = folder / "A.preset-trash"
    bytes_made, bytes_planted = b"ours", b"foreign"
    held, moved = folder / "held", root / "moved"
    parts, planted, links = [], [], []
    real_fsync, real_link = os.fsync, os.link

    def plant(part):
        part.replace(held)
        part.write_bytes(bytes_planted)
        parts.append(part)
        planted.append(part.stat())

    def fsync(fd):
        real_fsync(fd)
        if stat.S_ISREG(os.fstat(fd).st_mode):
            if when == "directory":
                folder.replace(moved)
                folder.mkdir()
                path.write_bytes(bytes_planted)
                planted.append(path.stat())
            elif when == "before-link":
                [part] = folder.glob("*.part")
                plant(part)

    def link(source, target, **kwargs):
        assert when == "during-link" and target == path.name
        assert os.path.samestat(os.fstat(kwargs["src_dir_fd"]), folder.stat())
        plant(folder / source)
        links.append(target)
        return real_link(source, target, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(os, "fsync", fsync)
        m.setattr(os, "link", link)
        result = config.publish_preset_bytes(path, bytes_made)
    assert result.error is not None and result.target is None
    if when == "directory":
        assert result.state is config.PublicationState.UNPUBLISHED
        assert path.read_bytes() == bytes_planted and os.path.samestat(path.stat(), planted[0])
        assert set(folder.iterdir()) == {path} and not list(moved.iterdir())
    else:
        [part] = parts
        assert part.read_bytes() == bytes_planted and os.path.samestat(part.stat(), planted[0])
        assert held.read_bytes() == bytes_made
        if when == "during-link":
            assert result.state is config.PublicationState.UNKNOWN and links == [path.name]
            assert path.read_bytes() == bytes_planted and part.samefile(path)
            assert set(folder.iterdir()) == {path, part, held}
        else:
            assert result.state is config.PublicationState.UNPUBLISHED and not links
            assert set(folder.iterdir()) == {part, held}


@pytest.mark.parametrize("member", ["none", "present", "damaged", "symlink", "late"])
def test_forget_empty_folder_only_edits_kept_list(home, monkeypatch, member):
    root = config.CONFIG_DIR
    config.add_folder("Forget", strict=True)
    config.add_folder("Other", strict=True)
    assert config.set_setting("layout", "full")
    settings = config.APP_SETTINGS_FILE
    before = settings.read_bytes(), config.import_target(settings)
    unaffected = root / "Other.json"
    unaffected.write_bytes(b'{"name":"Other", "folder":"Other","future":[1,2]}\r\n')
    unaffected_before = unaffected.read_bytes(), config.import_target(unaffected)
    suspect = root / "Member.json"
    raw = b'{"folder":"fORGET","future":1}\n'
    if member == "present":
        suspect.write_bytes(raw)
    elif member == "damaged":
        suspect.write_bytes(b'{"folder":"Forget",')
    elif member == "symlink":
        suspect.symlink_to(unaffected)
    old_plan = config._plan_folder_list

    def plan(change):
        planned = old_plan(change)
        if member == "late":
            suspect.write_bytes(raw)
        return planned

    with monkeypatch.context() as m:
        m.setattr(config, "_plan_folder_list", plan)
        removed = config.forget_empty_preset_folder("Forget")
    assert (unaffected.read_bytes(), config.import_target(unaffected)) == unaffected_before
    if member == "none":
        assert removed
        assert json.loads(settings.read_bytes()) == {"layout": "full", "preset_folders": ["Other"]}
    else:
        assert not removed and (settings.read_bytes(), config.import_target(settings)) == before
        if member == "symlink":
            assert suspect.is_symlink() and suspect.readlink() == unaffected
        else:
            assert suspect.read_bytes() == (b'{"folder":"Forget",' if member == "damaged" else raw)


def test_forget_empty_folder_reports_a_late_settings_failure(home, monkeypatch):
    config.add_folder("Keep", strict=True)
    path = config.APP_SETTINGS_FILE
    before = path.read_bytes(), config.import_target(path)
    old_write = config._write_folder_list

    def fail_write(plan, target, missing):
        assert plan.path == path and target == before[1] and not missing
        raise config.SettingsFileError("synthetic folder list failure")

    with monkeypatch.context() as m:
        m.setattr(config, "_write_folder_list", fail_write)
        with pytest.raises(config.SettingsFileError, match="synthetic folder list failure"):
            config.forget_empty_preset_folder("Keep")
    assert config._write_folder_list is old_write
    assert (path.read_bytes(), config.import_target(path)) == before
    assert config.list_folders() == ["Keep"]


# -- BETA5-4b.3b: exclusive publication and bound reads for a game's files ----
@pytest.mark.parametrize("kind", ["regular", "symlink", "fifo", "directory", "missing"])
def test_read_bound_file_reads_only_plain_regular_files(covers, tmp_path, kind):
    covers.mkdir(parents=True)
    path = covers / "pic.png"
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"outside")
    if kind == "regular":
        path.write_bytes(b"picture")
    elif kind == "symlink":
        path.symlink_to(outside)
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind == "directory":
        path.mkdir()
    before = outside.read_bytes(), safe_files.file_seen(outside)
    if kind == "regular":
        target, data = config.read_bound_file(path)
        assert data == b"picture" and target.seen == config.import_target(path).seen
    elif kind == "missing":
        with pytest.raises(FileNotFoundError):
            config.read_bound_file(path)
    else:
        with pytest.raises(OSError) as raised:
            config.read_bound_file(path)
        assert not isinstance(raised.value, FileNotFoundError)
        assert os.path.lexists(path)
    assert (outside.read_bytes(), safe_files.file_seen(outside)) == before


@pytest.mark.parametrize("stored, kept", [
    (3047947957, True), (0, False), (-1, False), (2 ** 32, False), (True, False),
    ("5", False), (5.0, False), (None, False)])
def test_the_steam_entry_of_a_game_is_read_only_if_valid(games, stored, kept):
    entry = {"game": "process:a", "name": "A", "preset": None, "auto": True}
    _games_file(games, [dict(entry, shortcut=stored)])
    assert config.load_games() == [dict(entry, shortcut=stored) if kept else entry]


@pytest.mark.parametrize("fail_sync", [False, True])
def test_prepared_games_write_syncs_after_publishing_the_exact_bytes(
        games, monkeypatch, fail_sync):
    before = [{"game": "old:1", "name": "Old", "preset": None, "auto": True}]
    _games_file(games, before)
    old = config.import_target(games)
    entries = [{"game": "new:1", "name": "Tést", "preset": "Race.json", "auto": False,
                "cover": "picture.png", "steamgriddb": 42}]
    data = config.prepare_games(entries)
    sync = os.fsync
    states = []

    def observe(fd):
        if os.path.samestat(os.fstat(fd), games.parent.stat()):
            states.append(games.read_bytes())
            if fail_sync:
                raise OSError(errno.EIO, "synthetic settings directory sync failure")
        return sync(fd)

    with monkeypatch.context() as m:
        m.setattr(os, "fsync", observe)
        result = config.save_prepared_games(data, config.OK)
    assert result is not fail_sync
    assert states == [data] and games.read_bytes() == data
    assert config.read_games() == (entries, config.OK)
    assert config.import_target(games).seen[:2] != old.seen[:2]
    assert set(games.parent.iterdir()) == {games}


def test_publish_game_bytes_makes_new_files_in_its_folders_only(covers):
    item = config.CONFIG_DIR / "trash" / "1-abc.json"
    copy = config.CONFIG_DIR / "trash" / "1-abc.cover.png"
    picture = covers / "0123456789abcdef-01234567.png"
    for path, data in ((item, b"{}"), (copy, b"png"), (picture, b"png2")):
        published = config.publish_game_bytes(path, data)
        assert published.state is config.PublicationState.CONFIRMED
        assert published.error is None and published.target.path == path
        assert path.read_bytes() == data
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert sorted(p.name for p in item.parent.iterdir()) == ["1-abc.cover.png", "1-abc.json"]
    assert [p.name for p in covers.iterdir()] == [picture.name]
    assert not any(p.name.startswith(".understeer") for p in item.parent.iterdir())


@pytest.mark.parametrize("case", ["taken", "outside", "other-name", "substring",
                                   "reserved-suffix", "invalid-cover", "dotted-id"])
def test_publish_game_bytes_replaces_and_makes_nothing_else(covers, case):
    covers.mkdir(parents=True)
    taken = covers / "0123456789abcdef-01234567.png"
    taken.write_bytes(b"foreign")
    path = {"taken": taken,
            "outside": config.CONFIG_DIR / "other.json",
            "other-name": config.CONFIG_DIR / "trash" / "1-abc.preset-trash",
            "substring": config.CONFIG_DIR / "trash" / "1-abc.coverflow.png",
            "reserved-suffix": config.CONFIG_DIR / "trash" / "1-abc.cover.preset-trash",
            "invalid-cover": covers / "unbound.png",
            "dotted-id": config.CONFIG_DIR / "trash" / "1.other.json"}[case]
    before = sorted((p.name, p.read_bytes()) for p in config.CONFIG_DIR.rglob("*") if p.is_file())
    published = config.publish_game_bytes(path, b"new")
    expected = (config.PublicationState.COLLISION if case == "taken"
                else config.PublicationState.UNPUBLISHED)
    assert published.state is expected and published.target is None
    assert isinstance(published.error, OSError)
    assert sorted((p.name, p.read_bytes()) for p in config.CONFIG_DIR.rglob("*") if p.is_file()) == before
    assert not (config.CONFIG_DIR / "trash").exists()
    assert taken.read_bytes() == b"foreign"


@pytest.mark.parametrize("failure", [None, "home", "config"])
def test_game_writer_syncs_new_config_parents(covers, tmp_path, monkeypatch, failure):
    root = config.CONFIG_DIR
    foreign = tmp_path / "foreign"
    foreign.write_bytes(b"untouched")
    before = foreign.read_bytes(), config.import_folder(root).seen, foreign.stat().st_ino
    item = root / "trash" / "1-abc.json"
    real_sync = os.fsync
    synced = []

    def sync(fd):
        observed = os.fstat(fd)
        for label, path in (("home", tmp_path), ("config", root.parent),
                            ("root", root), ("trash", item.parent)):
            if path.exists() and os.path.samestat(observed, path.stat()):
                synced.append(label)
                if label == failure:
                    raise OSError(errno.EIO, "synthetic directory sync failure")
                break
        return real_sync(fd)

    with monkeypatch.context() as m:
        m.setattr(os, "fsync", sync)
        result = config.publish_game_bytes(item, b"record")
    assert before[1] is None
    assert (foreign.read_bytes(), foreign.stat().st_ino) == (before[0], before[2])
    if failure is None:
        assert synced == ["home", "config", "trash", "root"]
        assert result.state is config.PublicationState.CONFIRMED
        assert item.read_bytes() == b"record" and result.target == config.import_target(item)
        assert set(item.parent.iterdir()) == {item}
    else:
        assert synced == (["home"] if failure == "home" else ["home", "config"])
        assert result.state is config.PublicationState.UNPUBLISHED
        assert isinstance(result.error, OSError) and result.target is None
        assert not item.parent.exists() and not covers.exists()


def test_publish_preset_bytes_still_refuses_a_games_name(home):
    published = config.publish_preset_bytes(config.CONFIG_DIR / "trash" / "1-abc.json", b"{}")
    assert published.state is config.PublicationState.UNPUBLISHED
    assert published.target is None and isinstance(published.error, OSError)
    assert not (config.CONFIG_DIR / "trash").exists()
