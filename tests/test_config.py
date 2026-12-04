import json
import math
import os
import pathlib
import stat

import pytest

from understeer import config


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Point the config folders at a temporary home directory."""
    cfg = tmp_path / ".config" / "Understeer"
    monkeypatch.setattr(config, "CONFIG_DIR", cfg)
    monkeypatch.setattr(config, "OLD_CONFIG_DIR", tmp_path / ".config" / "SimPower")
    monkeypatch.setattr(config, "AXES_FILE", cfg / "settings" / "axes.json")
    monkeypatch.setattr(config, "SLOT_NAMES_FILE", cfg / "settings" / "slot_names.json")
    monkeypatch.setattr(config, "SLOT_COUNTS_FILE", cfg / "settings" / "slot_counts.json")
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
    assert config.load_axis_roles() == {"Pedals:1": "hidden"}
    assert config.load_roles_before_hidden() == {"Pedals:1": "handbrake"}
    config.save_axis_roles({"Pedals:1": "handbrake"}, {})
    assert config.load_roles_before_hidden() == {}
    assert "before_hidden" not in config.AXES_FILE.read_text()


def test_broken_roles_before_hidden_are_ignored(home):
    config.AXES_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.AXES_FILE.write_text('{"Pedals:1": "hidden", "before_hidden": ["x"]}')
    assert config.load_roles_before_hidden() == {}
    config.AXES_FILE.write_text(
        '{"before_hidden": {"Pedals:1": 3, "Pedals:2": "brake", "Pedals:3": ""}}')
    assert config.load_roles_before_hidden() == {"Pedals:2": "brake"}
    assert config.load_axis_roles() == {}


def test_axis_roles_are_no_preset(home):
    assert config.load_axis_roles() == {}
    config.save_axis_roles({"Pedals:1": "brake"})
    assert config.load_axis_roles() == {"Pedals:1": "brake"}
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
    config.SLOT_NAMES_FILE.parent.mkdir(parents=True)
    config.SLOT_NAMES_FILE.write_text("[1, 2")
    assert config.load_slot_names("0EB7:0020") == {}
    config.save_slot_name("0EB7:0020", 3, "Rain")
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
    assert config.load_axis_roles() == {"Pedals:2": "brake"}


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
    config.write_file(path, '{"a": 1}')
    config.write_file(path, b'{"a": 2}')
    assert path.read_text() == '{"a": 2}'
    assert [p.name for p in path.parent.iterdir()] == ["app.json"]


def _disk_full(self, target):
    raise OSError(28, "No space left on device")


def test_failed_write_keeps_old_file(home, monkeypatch):
    config.set_setting("language", "de")
    with monkeypatch.context() as m:
        m.setattr(config.pathlib.Path, "replace", _disk_full)
        config.set_setting("language", "en")     # must not raise
    assert config.get_setting("language") == "de"
    assert not list(config.APP_SETTINGS_FILE.parent.glob("*.part"))


def test_failed_save_is_logged(home, monkeypatch, caplog):
    def denied(path, data):
        raise OSError(13, "Permission denied")
    monkeypatch.setattr(config, "write_file", denied)
    with caplog.at_level("WARNING", logger="understeer.config"):
        config.save_axis_roles({"x": "brake"})
    assert "Could not save" in caplog.text
    assert "Permission denied" in caplog.text


def test_write_preset_raises(home, monkeypatch):
    monkeypatch.setattr(config.pathlib.Path, "replace", _disk_full)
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
        "note": {"by": "a newer version"}}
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
    assert json.loads(path.read_text()) == {"name": "Odd", "values": {"FF": 2}}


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


def _write_fails(self, *args, **kwargs):
    raise OSError(28, "No space left on device")


@pytest.mark.parametrize("failing", ["write_text", "replace"])
def test_a_failed_save_keeps_the_preset(home, monkeypatch, failing):
    path, raw = _preset_file()
    new = config.preset_path("New")
    with monkeypatch.context() as m:
        m.setattr(config.pathlib.Path, failing, _write_fails)
        with pytest.raises(OSError):
            config.update_preset(path, "Rally", {"FF": 1}, raw, "Folder")
        with pytest.raises(OSError):
            config.update_preset(new, "New", {"FF": 1}, config.NEW_PRESET, "Folder")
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
    """A stand-in for config.write_file that only records being called."""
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
    monkeypatch.setattr(config, "write_file", _never_written(written))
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
        m.setattr(config, "write_file", _never_written(written))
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
    """config.write_file fails for target, after meanwhile(); the rest is
    written as before."""
    real = config.write_file

    def write_file(path, data):
        if pathlib.Path(path) == target:
            if meanwhile is not None:
                meanwhile()
            raise OSError(28, "No space left on device")
        return real(path, data)
    monkeypatch.setattr(config, "write_file", write_file)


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
    real = config.write_file
    monkeypatch.setattr(config, "write_file",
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
        m.setattr(config, "write_file", lambda *a: called.append(a))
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


def test_rename_isnt_undone_with_a_part_file_left(games, monkeypatch):
    """Writing games.json fails and leaves games.json.part (it wasn't
    there): the new file is taken away again, but renaming isn't told as
    undone; the .part file is told as left, and not removed here."""
    old, raw, new, before = _setup(games)
    part = games.with_name("games.json.part")
    _write_fails_for(monkeypatch, games, lambda: part.write_bytes(b"half"))
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "removed", "unchanged", "kept")
    assert e.value.part_left == part and not e.value.part_unsure
    assert not e.value.undone and part.read_bytes() == b"half"
    after = _files()
    assert after.pop("settings/games.json.part") == b"half" and after == before


def test_rename_isnt_undone_with_a_part_file_there_before(games, monkeypatch):
    """A games.json.part was there before writing games.json failed: not
    known to be ours, nor as it was: not told as left by renaming, nor
    as undone; it isn't removed here."""
    old, raw, new, before = _setup(games)
    part = games.with_name("games.json.part")
    part.write_bytes(b"theirs")
    _write_fails_for(monkeypatch, games)
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert _incomplete(e, "removed", "unchanged", "kept")
    assert e.value.part_left is None and e.value.part_unsure
    assert not e.value.undone and part.read_bytes() == b"theirs"


def test_rename_tells_the_first_error_of_writing_games(games, monkeypatch):
    """write_file() fails, then fails to clean up after it: the first
    error is told as the cause, the second noted."""
    old, raw, new, before = _setup(games)
    real = config.write_file

    def write_file(path, data):
        if pathlib.Path(path) == games:
            try:
                raise OSError(28, "No space left on device")
            except OSError:
                raise OSError(13, "Permission denied")  # in the context of it
        return real(path, data)
    monkeypatch.setattr(config, "write_file", write_file)
    with pytest.raises(config.PresetRenameIncomplete) as e:
        config.rename_preset(old, "Stage")
    assert "No space left" in e.value.reason
    assert any("Permission denied" in n for n in e.value.notes)
    assert old.read_bytes() == raw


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
# read_preset() and the list of presets (_listed(), for _scan() and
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
