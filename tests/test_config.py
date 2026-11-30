import json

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
def test_a_file_that_cant_be_read_as_a_preset_is_left_as_it_is(home, content):
    path = config.preset_path("Bad")
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    with pytest.raises(ValueError):
        config.read_preset_file(path)
    with pytest.raises(ValueError):
        config.update_preset(path, "Bad", {"FF": 1}, content, "Folder")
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
