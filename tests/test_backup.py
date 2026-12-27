import errno
import hashlib
import json
import os
import pathlib
import re
import stat
import struct
import zipfile
import zlib

import pytest

from game_files import set_game_cover
from understeer import backup, config, safe_files
from understeer import log as session_log


@pytest.fixture
def home(tmp_path, monkeypatch):
    cfg = tmp_path / "a" / "Understeer"
    monkeypatch.setattr(config, "CONFIG_DIR", cfg)
    monkeypatch.setattr(config, "GAMES_FILE", cfg / "settings" / "games.json")
    monkeypatch.setattr(config, "APP_SETTINGS_FILE", cfg / "settings" / "app.json")
    monkeypatch.setattr(config, "SLOT_NAMES_FILE", cfg / "settings" / "slot_names.json")
    monkeypatch.setattr(config, "AXES_FILE", cfg / "settings" / "axes.json")
    monkeypatch.setattr(config, "CUSTOM_COVER_DIR", cfg / "covers")
    # The safety copies too, in a folder of their own (never the real one)
    monkeypatch.setattr(session_log, "LOG_DIR", tmp_path / "state" / "Understeer")
    cfg.parent.mkdir()          # as ~/.config: an import makes only cfg
    return tmp_path


def move_to(monkeypatch, tmp_path, name):
    """Point the config at another (empty) computer."""
    cfg = tmp_path / name / "Understeer"
    cfg.parent.mkdir(exist_ok=True)
    monkeypatch.setattr(config, "CONFIG_DIR", cfg)
    monkeypatch.setattr(config, "GAMES_FILE", cfg / "settings" / "games.json")
    monkeypatch.setattr(config, "APP_SETTINGS_FILE", cfg / "settings" / "app.json")
    monkeypatch.setattr(config, "SLOT_NAMES_FILE", cfg / "settings" / "slot_names.json")
    monkeypatch.setattr(config, "AXES_FILE", cfg / "settings" / "axes.json")
    monkeypatch.setattr(config, "CUSTOM_COVER_DIR", cfg / "covers")


def imported(found, plan=None):
    """import_() as the app does it: planned (plan, if given), a safety
    copy of it made, then imported."""
    plan = backup.plan_import(found) if plan is None else plan
    return backup.import_(found, backup.safety_copy(plan))


def test_round_trip(home, monkeypatch, tmp_path):
    config.write_preset(config.preset_path("Drift"), "Drift", {"FF": 55})
    game = {"game": "steam:284160", "name": "BeamNG.drive",
            "preset": "Drift.json", "auto": True}
    pic = tmp_path / "pic.png"
    pic.write_bytes(b"png")
    set_game_cover(game, pic)
    config.save_games([game])
    config.set_setting("language", "de")
    config.save_slot_name("0EB7:0020", 1, "A")

    dest = tmp_path / "out.zip"
    dest.write_bytes(b"old")
    unrelated = tmp_path / "out.zip.part"
    unrelated.write_bytes(b"keep")
    counts = backup.export(dest)
    assert counts == {"presets": 1, "games": 1, "covers": 1}
    assert unrelated.read_bytes() == b"keep"
    assert list(tmp_path.glob("*.part")) == [unrelated]

    move_to(monkeypatch, tmp_path, "b")
    found = backup.read(dest)
    assert backup.summary(found) == counts
    imported(found)
    assert config.list_presets() == [("Drift", config.CONFIG_DIR / "Drift.json")]
    assert config.load_games()[0]["preset"] == "Drift.json"
    assert config.game_cover_path(config.load_games()[0]).read_bytes() == b"png"
    assert config.get_setting("language") == "de"
    assert config.load_slot_names("0EB7:0020") == {1: "A"}


def test_earlier_versions_of_a_preset_move_along(home, monkeypatch, tmp_path):
    path = config.preset_path("Drift")
    config.write_preset(path, "Drift", {"FF": 55})
    config.update_preset(path, "Drift", {"FF": 60}, path.read_bytes())
    backup.export(tmp_path / "out.zip")
    move_to(monkeypatch, tmp_path, "b")
    imported(backup.read(tmp_path / "out.zip"))
    _raw, data = config.read_preset_file(config.preset_path("Drift"))
    assert [v.values for v in config.preset_versions(data)] == [{"FF": 55}]


@pytest.mark.parametrize("fail_write", [False, True])
def test_export_finalization_failure_preserves_existing_archive(
        home, monkeypatch, caplog, fail_write):
    dest = home / "out.zip"
    backup.export(dest)
    old = dest.read_bytes()
    unrelated = home / "out.zip.part"
    unrelated.write_bytes(b"keep")
    error = OSError(errno.ENOSPC, "cannot finish ZIP")
    write_error = OSError(errno.EIO, "cannot write ZIP entry")

    def fail(_zip):
        raise error

    def fail_entry(*_args, **_kwargs):
        raise write_error

    with monkeypatch.context() as m:
        m.setattr(zipfile.ZipFile, "_write_end_record", fail)
        if fail_write:
            m.setattr(zipfile.ZipFile, "writestr", fail_entry)
        with pytest.raises(OSError) as exc:
            backup.export(dest)
    assert exc.value is (write_error if fail_write else error)
    if fail_write:
        assert "cannot finish ZIP" in caplog.text
    assert dest.read_bytes() == old and unrelated.read_bytes() == b"keep"
    assert list(home.glob("*.part")) == [unrelated]
    assert backup.summary(backup.read(dest)) == {"presets": 0, "games": 0, "covers": 0}


def test_import_adds_to_what_is_there(home, monkeypatch, tmp_path):
    config.write_preset(config.preset_path("Drift"), "Drift", {"FF": 55})
    config.save_games([{"game": "steam:1", "name": "New name", "preset": None,
                        "auto": True}])
    config.set_setting("language", "de")
    backup.export(tmp_path / "out.zip")

    move_to(monkeypatch, tmp_path, "b")
    config.write_preset(config.preset_path("Drift"), "Drift", {"FF": 10})
    config.write_preset(config.preset_path("Rally"), "Rally", {"FF": 80})
    config.save_games([{"game": "steam:1", "name": "Old", "preset": None, "auto": True},
                       {"game": "steam:2", "name": "Other", "preset": None, "auto": True}])
    config.set_setting("layout", "compact")
    imported(backup.read(tmp_path / "out.zip"))

    assert [n for n, _p in config.list_presets()] == ["Drift", "Rally"]
    assert config.read_preset(config.preset_path("Drift"))[1] == {"FF": 55}
    assert sorted((g["game"], g["name"]) for g in config.load_games()) == [
        ("steam:1", "New name"), ("steam:2", "Other")]
    assert config.get_setting("layout") == "compact"
    assert config.get_setting("language") == "de"


def test_refuses_other_files(home, tmp_path):
    (tmp_path / "x.zip").write_text("not a zip")
    with pytest.raises(backup.Error):
        backup.read(tmp_path / "x.zip")
    with zipfile.ZipFile(tmp_path / "y.zip", "w") as z:
        z.writestr("presets/a.json", "{}")
    with pytest.raises(backup.Error):
        backup.read(tmp_path / "y.zip")
    with zipfile.ZipFile(tmp_path / "z.zip", "w") as z:
        z.writestr(backup.MANIFEST, json.dumps({"format": 99}))
    with pytest.raises(backup.Error):
        backup.read(tmp_path / "z.zip")


def test_skips_unsafe_paths(home, tmp_path):
    with zipfile.ZipFile(tmp_path / "evil.zip", "w") as z:
        z.writestr(backup.MANIFEST, json.dumps({"format": 1}))
        z.writestr("presets/../../evil.json", "{}")
        z.writestr("covers/../x", "x")
        z.writestr("settings/other.json", "{}")
        z.writestr("presets/ok.json", json.dumps({"name": "Ok", "values": {}}))
    found = backup.read(tmp_path / "evil.zip")
    assert list(found["presets"]) == ["ok.json"]
    assert found["covers"] == {} and found["settings"] == {}


# -- U-006: update and beta state stays on this computer -----------------------
LOCAL = {"update_check": True, "beta_notify": True, "update_checked": 1.0,
         "beta_checked": 2.0, "beta_handled": "9.0.0", "beta_notified": "9.1.0-beta.1",
         "last_version": "9.0.0", "beta_latest": {"version": "9.1.0-beta.1"},
         "update_latest": {"version": "99.0.0", "url": "https://evil.example/",
                           "asset": {"url": "https://evil.example/x.AppImage",
                                     "sha256": "0" * 64, "size": 5}}}


def evil_backup(path, settings):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(backup.MANIFEST, json.dumps({"format": 1, "version": "2.3.3"}))
        z.writestr("settings/app.json", json.dumps(settings))
        z.writestr("presets/ok.json", json.dumps({"name": "Ok", "values": {"FF": 5}}))


def test_an_imported_backup_brings_no_update_data(home, tmp_path):
    evil_backup(tmp_path / "evil.zip", {**LOCAL, "language": "de"})
    imported(backup.read(tmp_path / "evil.zip"))
    for key in LOCAL:
        assert config.get_setting(key) is None, key   # missing stays missing
    assert config.get_setting("language") == "de"   # the rest is taken
    assert [n for n, _p in config.list_presets()] == ["Ok"]


def test_an_imported_backup_keeps_the_local_decisions(home, tmp_path):
    config.set_setting("update_check", False)
    config.set_setting("beta_notify", False)
    config.set_setting("last_version", "2.3.3")
    evil_backup(tmp_path / "evil.zip", LOCAL)
    imported(backup.read(tmp_path / "evil.zip"))
    assert config.get_setting("update_check") is False
    assert config.get_setting("beta_notify") is False
    assert config.get_setting("last_version") == "2.3.3"
    assert config.get_setting("update_latest") is None


def test_an_export_holds_no_update_data(home, tmp_path):
    for key, value in {**LOCAL, "language": "de", "layout": "compact"}.items():
        config.set_setting(key, value)
    backup.export(tmp_path / "out.zip")
    with zipfile.ZipFile(tmp_path / "out.zip") as z:
        exported = json.loads(z.read("settings/app.json"))
    assert exported == {"language": "de", "layout": "compact"}
    assert config.get_setting("update_check") is True   # the export changed nothing here


def test_an_export_holds_no_api_key(home, monkeypatch, tmp_path):
    """The SteamGridDB API key is personal: in no entry of the export, still
    here after it, and an import of it leaves the key there as it is."""
    config.set_setting("steamgriddb_key", "secret-key-here")
    config.set_setting("language", "de")
    before = config.APP_SETTINGS_FILE.read_bytes()
    backup.export(tmp_path / "out.zip")
    assert config.APP_SETTINGS_FILE.read_bytes() == before
    with zipfile.ZipFile(tmp_path / "out.zip") as z:
        assert json.loads(z.read("settings/app.json")) == {"language": "de"}
        for name in z.namelist():
            assert b"secret-key-here" not in z.read(name), name

    move_to(monkeypatch, tmp_path, "b")
    config.set_setting("steamgriddb_key", "key-there")
    imported(backup.read(tmp_path / "out.zip"))
    assert config.get_setting("steamgriddb_key") == "key-there"
    assert config.get_setting("language") == "de"


def test_an_older_export_still_brings_its_api_key(home, tmp_path):
    evil_backup(tmp_path / "old.zip", {"steamgriddb_key": "old-key"})
    imported(backup.read(tmp_path / "old.zip"))
    assert config.get_setting("steamgriddb_key") == "old-key"


def test_the_api_key_left_out_is_the_one_stored():
    """The name cover_search.py stores the key under (read as text: the
    module needs GTK)."""
    import pathlib
    import re
    source = pathlib.Path(backup.__file__).parent / "ui" / "cover_search.py"
    names = re.findall(r'^KEY_SETTING = "(\w+)"$', source.read_text(encoding="utf-8"),
                       re.MULTILINE)
    assert len(names) == 1 and set(names) == backup.PRIVATE_SETTINGS


def test_what_stays_on_this_computer():
    assert backup.LOCAL_ONLY_SETTINGS == {
        "update_check", "update_latest", "update_checked", "beta_notify",
        "beta_latest", "beta_checked", "beta_handled", "beta_notified",
        "last_version", "closed_folders"}


def test_closed_folders_stay_on_this_computer(home, tmp_path):
    """Neither exported nor taken from an export that has them."""
    config.save_closed_folders({"rally"})
    evil_backup(tmp_path / "other.zip", {"closed_folders": ["", "drift"],
                                         "theme": "dark"})
    imported(backup.read(tmp_path / "other.zip"))
    assert config.closed_folders() == {"rally"}
    assert config.get_setting("theme") == "dark"


def test_every_update_and_beta_setting_stays_on_this_computer():
    """A setting about updates or test versions added later must be added
    to LOCAL_ONLY_SETTINGS too (or this test changed on purpose)."""
    import pathlib
    import re
    code = pathlib.Path(backup.__file__).parent
    used = set()
    for source in code.rglob("*.py"):
        used.update(re.findall(
            r"""(?:get_setting|set_setting|get_text)\(\s*["']((?:update|beta)_\w+|last_version)["']""",
            source.read_text(encoding="utf-8")))
    assert used, "no setting found: the pattern is out of date"
    assert used <= backup.LOCAL_ONLY_SETTINGS, used - backup.LOCAL_ONLY_SETTINGS


def test_a_local_yes_stays_yes(home, tmp_path):
    config.set_setting("update_check", True)
    config.set_setting("beta_notify", True)
    evil_backup(tmp_path / "evil.zip", {"update_check": False, "beta_notify": False,
                                        "theme": "dark"})
    imported(backup.read(tmp_path / "evil.zip"))
    assert config.get_setting("update_check") is True
    assert config.get_setting("beta_notify") is True
    assert config.get_setting("theme") == "dark"


DAMAGED = "Export: settings/app.json is damaged, left out"


@pytest.mark.parametrize("damaged", [b"{not json", b"[1, 2]", b"\xff\xfe"],
                         ids=["no-json", "no-settings", "no-utf8"])
def test_a_damaged_app_json_is_not_exported(home, monkeypatch, tmp_path, caplog,
                                            damaged):
    """Left out and said so; the rest of the export is whole and imports."""
    config.write_preset(config.preset_path("Drift"), "Drift", {"FF": 55})
    config.save_games([{"game": "steam:1", "name": "Game", "preset": "Drift.json",
                        "auto": True}])
    config.save_slot_name("0EB7:0020", 1, "A")
    config.APP_SETTINGS_FILE.write_bytes(damaged)
    with caplog.at_level("WARNING", logger="understeer.backup"):
        backup.export(tmp_path / "out.zip")
    assert DAMAGED in caplog.messages
    assert config.APP_SETTINGS_FILE.read_bytes() == damaged     # left as it was
    with zipfile.ZipFile(tmp_path / "out.zip") as z:
        names = z.namelist()
    assert "settings/app.json" not in names
    assert {"presets/Drift.json", "settings/games.json",
            "settings/slot_names.json"} <= set(names)

    move_to(monkeypatch, tmp_path, "b")
    found = backup.read(tmp_path / "out.zip")   # still an export to import
    assert backup.summary(found) == {"presets": 1, "games": 1, "covers": 0}
    imported(found)
    assert config.read_preset(config.preset_path("Drift"))[1] == {"FF": 55}
    assert config.load_games()[0]["preset"] == "Drift.json"
    assert config.load_slot_names("0EB7:0020") == {1: "A"}
    assert not config.APP_SETTINGS_FILE.exists()


def test_no_app_json_is_no_damage(home, tmp_path, caplog):
    config.write_preset(config.preset_path("Drift"), "Drift", {"FF": 55})
    assert not config.APP_SETTINGS_FILE.exists()
    with caplog.at_level("WARNING", logger="understeer.backup"):
        backup.export(tmp_path / "out.zip")
    assert DAMAGED not in caplog.messages
    with zipfile.ZipFile(tmp_path / "out.zip") as z:
        assert "settings/app.json" not in z.namelist()


# -- 10.5b: an import never writes over settings here that can't be used -------
GOOD_SETTINGS = {
    "app.json": {"language": "de"},
    "axes.json": {"Pedals:1": "brake"},
    "games.json": [{"game": "steam:1", "name": "A", "preset": "Ok.json", "auto": True}],
    "slot_names.json": {"0EB7:0020": {"1": "A"}},
}
# Here also slot_counts.json of an older version, which an import leaves alone
HERE = {"app.json": {"layout": "compact"}, "axes.json": {}, "games.json": [],
        "slot_counts.json": {}, "slot_names.json": {}}
# 10.5f.4: what an import of full_backup() writes, in this order
SETTINGS_ORDER = ["slot_names.json", "axes.json", "games.json", "app.json"]
WRITE_ORDER = ["pic.png", "Ok.json", *SETTINGS_ORDER]


def _order_paths():
    """{name in WRITE_ORDER: its path here}, in that order."""
    cfg = config.CONFIG_DIR
    return {"pic.png": cfg / "covers" / "pic.png", "Ok.json": cfg / "Ok.json",
            **{name: cfg / "settings" / name for name in SETTINGS_ORDER}}


def full_backup(path, settings=GOOD_SETTINGS):
    """read() of an export with a preset, these settings (in this order)
    and a picture."""
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(backup.MANIFEST, json.dumps({"format": 1}))
        z.writestr("presets/Ok.json", json.dumps({"name": "Ok", "values": {"FF": 5}}))
        for name, data in settings.items():
            z.writestr("settings/" + name, json.dumps(data))
        z.writestr("covers/pic.png", b"png")
    return backup.read(path)


def this_computer():
    """A preset, every settings file (usable) and a picture here, written
    without config (nothing noted by watch)."""
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    (config.CONFIG_DIR / "Ok.json").write_text(
        json.dumps({"name": "Ok", "values": {"FF": 1}}))
    settings = config.CONFIG_DIR / "settings"
    settings.mkdir(parents=True, exist_ok=True)
    for name, data in HERE.items():
        (settings / name).write_text(json.dumps(data))
    covers = config.CONFIG_DIR / "covers"
    covers.mkdir()
    (covers / "pic.png").write_bytes(b"old")


def tree(root):
    """Everything under root: {path: ("dir",), ("link", target), ("file",
    bytes) or ("other", type)}. Only regular files are opened; no link is
    followed."""
    found = {}
    for folder, dirs, files in os.walk(root):
        for name in dirs + files:
            path = pathlib.Path(folder) / name
            mode = os.lstat(path).st_mode
            key = path.relative_to(root).as_posix()
            if stat.S_ISLNK(mode):
                found[key] = ("link", os.readlink(path))
            elif stat.S_ISDIR(mode):
                found[key] = ("dir",)
            elif stat.S_ISREG(mode):
                found[key] = ("file", path.read_bytes())
            else:
                found[key] = ("other", stat.S_IFMT(mode))
    return found


class Watch:
    def __init__(self):
        self.writes = []        # paths config was asked to write
        self.told = []          # refusals told to the listener of config


@pytest.fixture
def watch(monkeypatch):
    """Every write through config noted (and still made, nothing read);
    refusals told afresh to watch.told."""
    seen = Watch()
    real_write, real_new = safe_files.write_file, safe_files.write_new_file
    real_import = config.write_import_file

    def write_file(path, data):
        seen.writes.append(pathlib.Path(path))
        return real_write(path, data)

    def write_new_file(path, *args, **kwargs):
        seen.writes.append(pathlib.Path(path))
        return real_new(path, *args, **kwargs)

    def write_import_file(target, data, folder=None):
        seen.writes.append(pathlib.Path(target.path))
        return real_import(target, data, folder)
    monkeypatch.setattr(safe_files, "write_file", write_file)
    monkeypatch.setattr(safe_files, "write_new_file", write_new_file)
    monkeypatch.setattr(config, "write_import_file", write_import_file)
    monkeypatch.setattr(config, "_logged", {})
    monkeypatch.setattr(config, "_told", {})
    monkeypatch.setattr(config, "_refusal_listener", None)
    config.set_refusal_listener(lambda *a: seen.told.append(a))
    return seen


def _replace(path, how):
    path.unlink()
    how(path)


DAMAGES = {     # small, all refused before json.loads() could struggle
    "no-json": lambda p: p.write_bytes(b"{not json"),
    "empty": lambda p: p.write_bytes(b""),
    "no-utf8": lambda p: p.write_bytes(b"\xff\xfe"),
    "other-kind": lambda p: p.write_bytes(b"{}" if p.name == "games.json" else b"[]"),
    "too-deep": lambda p: p.write_bytes(b"[" * 65 + b"]" * 65),
    "folder": lambda p: _replace(p, lambda p: p.mkdir()),
    "broken-link": lambda p: _replace(p, lambda p: p.symlink_to("nowhere")),
}


@pytest.mark.parametrize("damage", DAMAGES)
@pytest.mark.parametrize("name", backup.SETTINGS)
def test_a_settings_file_here_that_cant_be_used_refuses_the_whole_import(
        home, tmp_path, watch, name, damage):
    """R1: not taken as missing, never written over; nothing else written
    either (no preset, setting or picture, no .part file); nobody told
    by config (the caller tells)."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    DAMAGES[damage](config.CONFIG_DIR / "settings" / name)
    before = tree(tmp_path / "a")
    with pytest.raises(backup.Refused) as refused:
        backup.plan_import(found)
    assert name in str(refused.value)
    with pytest.raises(backup.Refused) as refused:
        imported(found)
    assert name in str(refused.value)
    assert tree(tmp_path / "a") == before
    assert watch.writes == [] and watch.told == []


def test_a_settings_file_the_import_leaves_alone_may_be_unusable(home, tmp_path, watch):
    """R2: only the files the import changes count."""
    found = full_backup(tmp_path / "in.zip", {"app.json": {"language": "de"}})
    this_computer()
    axes = config.CONFIG_DIR / "settings" / "axes.json"
    axes.write_bytes(b"{damaged")
    imported(found)
    assert axes.read_bytes() == b"{damaged"
    assert config.get_setting("language") == "de"
    assert config.get_setting("layout") == "compact"
    assert watch.told == []


def test_an_import_keeps_what_it_doesnt_know_and_makes_what_is_missing(
        home, tmp_path, watch):
    """R3: merged as before, unknown keys and games kept, written as
    before (indented, sorted but games.json), missing files made."""
    found = full_backup(tmp_path / "in.zip")
    settings = config.CONFIG_DIR / "settings"
    settings.mkdir(parents=True)
    (settings / "app.json").write_text(json.dumps(
        {"layout": "compact", "unknown": {"kept": [1]}, "update_check": False}))
    (settings / "games.json").write_text(json.dumps(
        [{"game": "steam:2", "name": "B", "mystery": 7}, "not a game"]))
    imported(found)
    assert (settings / "app.json").read_text() == json.dumps(
        {"language": "de", "layout": "compact", "unknown": {"kept": [1]},
         "update_check": False}, indent=2, sort_keys=True)
    assert (settings / "games.json").read_text() == json.dumps(
        [{"game": "steam:2", "name": "B", "mystery": 7},
         GOOD_SETTINGS["games.json"][0]], indent=2)
    for name in ("axes.json", "slot_names.json"):
        assert (settings / name).read_text() == json.dumps(
            GOOD_SETTINGS[name], indent=2, sort_keys=True)
    assert not (settings / "slot_counts.json").exists()
    assert [p.name for p in watch.writes] == WRITE_ORDER
    assert watch.told == []


@pytest.mark.parametrize("name,data", [
    ("app.json", [1]), ("games.json", {"game": "steam:1"}), ("axes.json", 5),
    ("slot_names.json", None)])
def test_settings_of_another_kind_make_the_export_damaged(
        home, tmp_path, watch, name, data):
    """R4: no longer left out without a word: read() refuses the file."""
    with zipfile.ZipFile(tmp_path / "in.zip", "w") as z:
        z.writestr(backup.MANIFEST, json.dumps({"format": 1}))
        z.writestr("presets/Ok.json", json.dumps({"name": "Ok", "values": {}}))
        z.writestr("settings/" + name, json.dumps(data))
    with pytest.raises(backup.Error, match=re.escape(f"settings/{name} is damaged")):
        backup.read(tmp_path / "in.zip")
    assert watch.writes == []


def found_by_hand(settings, covers=None):
    """What read() could give, made without it, as a direct caller of
    import_() may."""
    return {"presets": {"Ok.json": ("Ok", json.dumps({"name": "Ok", "values": {}}).encode())},
            "settings": settings,
            "covers": {"pic.png": b"png"} if covers is None else covers,
            "version": "1"}


def _deep():
    deep = {}
    for _ in range(64):         # 65 objects in each other: small, built here
        deep = {"a": deep}
    return deep


def _loop():
    loop = {}
    loop["me"] = loop
    return loop


@pytest.mark.parametrize("found", [
    found_by_hand({"app.json": [1]}),
    found_by_hand({"games.json": {"game": "steam:1"}}),
    found_by_hand({"axes.json": 5}),
    found_by_hand({"other.json": {}}),
    found_by_hand({"app.json": {"x": {1, 2}}}),
    found_by_hand({"app.json": _loop()}),
    found_by_hand({"slot_names.json": _deep()}),
    found_by_hand({}, covers={"pic.png": 5}),
], ids=["app-list", "games-object", "axes-number", "other-file", "no-json",
        "loop", "too-deep", "picture-no-bytes"])
def test_what_cant_be_imported_is_refused_also_when_given_directly(
        home, tmp_path, watch, found):
    """R4: import_() without read() first refuses it before it writes
    anything, the preset (written first) neither."""
    this_computer()
    before = tree(tmp_path / "a")
    with pytest.raises(backup.Refused):
        imported(found)
    assert tree(tmp_path / "a") == before
    assert watch.writes == [] and watch.told == []


def test_an_import_takes_only_its_own_plan_and_that_once(
        home, tmp_path, monkeypatch, watch):
    """Plans that are no plan, of another import, used already, for other
    folders, of what changed since, not whole or changed (also settings
    planned for another import): all refused before anything is written."""
    found = full_backup(tmp_path / "in.zip")
    other = full_backup(tmp_path / "in.zip")
    this_computer()
    before = tree(tmp_path / "a")

    def refused(found, plan, why):
        with pytest.raises(backup.Refused, match=re.escape(why)):
            imported(found, plan)
        assert tree(tmp_path / "a") == before and watch.writes == []

    real = backup.plan_import(found)
    refused(found, object(), "wasn't planned")
    refused(found, backup.ImportPlan(found, real.folders, real.contents, real.presets,
                                     real.settings, real.covers), "wasn't planned")
    refused(other, backup.plan_import(found), "another import")
    plan = backup.plan_import(found)
    plan.settings = plan.settings[:-1]
    refused(found, plan, "doesn't fit")
    plan = backup.plan_import(found)
    plan.presets = ((plan.presets[0][0], b"something else"),)
    refused(found, plan, "doesn't fit")
    french = full_backup(tmp_path / "fr.zip", {**GOOD_SETTINGS, "app.json": {"language": "fr"}})
    plan, theirs = backup.plan_import(found), backup.plan_import(french)
    assert [p.path for p in plan.settings] == [p.path for p in theirs.settings]
    plan.settings = theirs.settings             # the same files, other text
    refused(found, plan, "doesn't fit")
    plan = backup.plan_import(found)
    found["covers"]["pic.png"] = b"changed"
    refused(found, plan, "changed since it was planned")
    found["covers"]["pic.png"] = b"png"
    plan = backup.plan_import(found)
    move_to(monkeypatch, tmp_path, "a2")
    refused(found, plan, "other folders")
    move_to(monkeypatch, tmp_path, "a")
    plan = backup.plan_import(found)
    imported(found, plan)                 # its own plan: imported
    assert config.get_setting("language") == "de"
    after = tree(tmp_path / "a")
    with pytest.raises(backup.Refused, match="used already"):
        imported(found, plan)
    assert tree(tmp_path / "a") == after
    assert tree(tmp_path / "a2") == {}         # only the folder above, as ~/.config
    assert watch.told == []


@pytest.mark.parametrize("change", ["changed", "appeared", "unusable"])
def test_a_file_changed_after_the_plan_refuses_before_anything_is_written(
        home, tmp_path, watch, change):
    """R6: all settings files are checked again before the first write."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    names = config.CONFIG_DIR / "settings" / "app.json"    # written last
    if change == "appeared":
        names.unlink()
    plan = backup.plan_import(found)
    names.write_bytes({"changed": b'{"layout": "full"}',
                       "appeared": b"{}", "unusable": b"{damaged"}[change])
    before = tree(tmp_path / "a")
    with pytest.raises(backup.Refused, match="app.json"):
        imported(found, plan)
    assert tree(tmp_path / "a") == before
    assert watch.writes == [] and watch.told == []


def test_a_file_changed_while_it_is_checked_again_is_not_written(
        home, tmp_path, watch, monkeypatch):
    """Changed right while _refusal() reads it again: the identity checked
    after that read refuses it. The spy takes only that one read (app.json,
    as an object, once; anything else is an AssertionError, which nothing
    catches) and answers it itself: nothing goes to the real parser."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    app = config.CONFIG_DIR / "settings" / "app.json"
    plan = backup.plan_import(found)
    now = {"layout": "full", "theme": "dark"}
    changed = []

    def changing(path, kind=dict):
        if pathlib.Path(path) != app or kind is not dict or changed:
            raise AssertionError(f"read not expected: {path} {kind} {changed}")
        changed.append(path)
        app.write_text(json.dumps(now))         # another size: another file
        return config.OK, dict(now), None
    monkeypatch.setattr(config, "_settings_read", changing)
    before = tree(tmp_path / "a")
    with pytest.raises(backup.Refused, match="app.json changed since it was checked"):
        imported(found, plan)
    assert changed == [app]
    key = app.relative_to(tmp_path / "a").as_posix()
    assert tree(tmp_path / "a") == {**before, key: ("file", json.dumps(now).encode())}
    assert json.loads(app.read_text()) == now
    assert watch.writes == [] and watch.told == []


def test_a_later_settings_file_refused_stops_the_import(
        home, tmp_path, watch, monkeypatch, caplog):
    """app.json changes once games.json is written: refused right before
    its write (it is written last); nothing written after it; Incomplete,
    not done."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    settings = config.CONFIG_DIR / "settings"
    plan = backup.plan_import(found)
    noted, elsewhere = config.write_import_file, {"layout": "elsewhere"}

    def then_app_changes(target, data, folder=None):
        noted(target, data, folder)
        if target.path.name == "games.json":
            (settings / "app.json").write_text(json.dumps(elsewhere))
    monkeypatch.setattr(config, "write_import_file", then_app_changes)
    with caplog.at_level("INFO", logger="understeer.backup"):
        with pytest.raises(backup.Incomplete, match="app.json changed"):
            imported(found, plan)
    assert [p.name for p in watch.writes] == WRITE_ORDER[:-1]
    assert json.loads((settings / "app.json").read_text()) == elsewhere
    assert json.loads((settings / "games.json").read_text()) == GOOD_SETTINGS["games.json"]
    assert json.loads((settings / "slot_counts.json").read_text()) == HERE["slot_counts.json"]
    assert (config.CONFIG_DIR / "covers" / "pic.png").read_bytes() == b"png"
    assert not any(m.startswith("Imported") for m in caplog.messages)
    assert watch.told == []


@pytest.mark.parametrize("failing,error,stops,written", [
    ("pic.png", "WriteRefused", "Refused", []),
    ("pic.png", "WriteUnfinished", "Incomplete", []),
    ("pic.png", "OSError", "Incomplete", []),
    ("Ok.json", "WriteRefused", "Incomplete", WRITE_ORDER[:1]),
    ("slot_names.json", "WriteRefused", "Incomplete", WRITE_ORDER[:2]),
    ("axes.json", "WriteRefused", "Incomplete", WRITE_ORDER[:3]),
    ("games.json", "WriteRefused", "Incomplete", WRITE_ORDER[:4]),
    ("app.json", "WriteRefused", "Incomplete", WRITE_ORDER[:5]),
], ids=["first-refused", "first-unfinished", "first-unknown", "later-preset",
        "later-first-settings", "later-axes", "later-games", "last-app"])
def test_a_write_that_fails_stops_the_import(
        home, tmp_path, watch, monkeypatch, caplog, failing, error, stops, written):
    """Refused only if nothing was changed (the first write refused,
    WriteRefused); once anything may have been (a write replaced and then
    failed, WriteUnfinished; an error of no known kind; any write before),
    Incomplete, never Refused. Nothing written after it: the files written
    before hold what was imported, all others are as they were."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    paths = _order_paths()
    before = {name: path.read_bytes() for name, path in paths.items()}
    noted = config.write_import_file

    def full(target, data, folder=None):    # the failing one writes nothing
        if target.path.name == failing:
            raise getattr(config, error, OSError)(errno.ENOSPC, "No space left on device")
        noted(target, data, folder)
    monkeypatch.setattr(config, "write_import_file", full)
    other = {"Refused": backup.Incomplete, "Incomplete": backup.Refused}[stops]
    with caplog.at_level("INFO", logger="understeer.backup"):
        with pytest.raises(getattr(backup, stops), match="No space left on device") as stopped:
            imported(found)
    assert not isinstance(stopped.value, other)
    assert [p.name for p in watch.writes] == written
    for name, path in paths.items():
        assert (path.read_bytes() != before[name]) == (name in written), name
    assert not any(m.startswith("Imported") for m in caplog.messages)
    assert watch.told == []


def test_an_import_stopped_after_settings_were_written_left_them_written(
        home, tmp_path, watch, monkeypatch, caplog):
    """10.5e, 10.5f.4: app.json, written last, can't be written once the
    picture, the preset, slot_names.json, axes.json and games.json were:
    Incomplete, naming the copy checked; those hold what was imported
    (written for real, not only tried), app.json is as it was, nothing
    written or tried after it, nothing told as imported; the copy holds
    each of these files as it was before."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    cfg, settings = config.CONFIG_DIR, config.CONFIG_DIR / "settings"
    before = {name: path.read_bytes() for name, path in _order_paths().items()}
    plan = backup.plan_import(found)
    copy = backup.safety_copy(plan)
    noted, tried = config.write_import_file, []

    def no_room_for_app_json(target, data, folder=None):
        tried.append(target.path.name)
        if target.path.name == "app.json":
            raise OSError(errno.ENOSPC, "No space left on device")
        noted(target, data, folder)
    monkeypatch.setattr(config, "write_import_file", no_room_for_app_json)
    with caplog.at_level("INFO", logger="understeer.backup"):
        with pytest.raises(backup.Incomplete, match="No space left on device") as stopped:
            backup.import_(found, copy)
    assert not isinstance(stopped.value, backup.Refused)
    assert stopped.value.verified == copy.path and copy.path.is_file()
    assert tried == WRITE_ORDER
    assert [p.name for p in watch.writes] == WRITE_ORDER[:-1]
    assert (cfg / "covers" / "pic.png").read_bytes() == b"png"
    assert config.read_preset(cfg / "Ok.json")[1] == {"FF": 5}
    for name in ("slot_names.json", "axes.json", "games.json"):
        assert json.loads((settings / name).read_text()) == GOOD_SETTINGS[name]
    assert (settings / "app.json").read_bytes() == before["app.json"]
    _restore, _readme, entries = _copied(copy)
    for name, path in _order_paths().items():
        assert entries["files/" + path.relative_to(cfg).as_posix()] == before[name]
    assert not any(m.startswith("Imported") for m in caplog.messages)
    assert watch.told == []


# -- 10.5b.4: names and kinds of presets and pictures given directly ----------
OK_PRESET = json.dumps({"name": "Ok", "values": {}}).encode()
# {tmp}: the test's own folder, so even a write that got through stays in it;
# leading out of the folders by two at most, still within it
BAD_PRESETS = ["{tmp}/abs.json", "../evil.json", "../../evil.json", "a/b.json",
               "a\\b.json", "nul\0.json", ".", "..", "", "x.txt", "x.json.part"]
BAD_COVERS = ["{tmp}/abs.png", "../x.png", "../../x.png", "sub/x.png", "a\\x.png",
              "nul\0.png", ".", "..", "", "x.part", "x.png.part"]


@pytest.mark.parametrize("folder,name", [("presets", n) for n in BAD_PRESETS]
                         + [("covers", n) for n in BAD_COVERS])
def test_a_name_no_such_file_may_have_is_refused_when_given_directly(
        home, tmp_path, watch, folder, name):
    """K1: refused before anything is written, there or next to it; read()
    would have skipped each of them."""
    name = name.replace("{tmp}", str(tmp_path))
    found = found_by_hand({"app.json": {"language": "de"}})
    if folder == "presets":
        found["presets"][name] = ("Bad", OK_PRESET)
    else:
        found["covers"][name] = b"png"
    this_computer()
    before = tree(tmp_path)
    with pytest.raises(backup.Refused, match=f"^{folder}/"):
        backup.plan_import(found)
    with pytest.raises(backup.Refused, match=f"^{folder}/"):
        imported(found)
    assert tree(tmp_path) == before
    assert watch.writes == [] and watch.told == []


@pytest.mark.parametrize("presets,covers", [
    ({"Bad.json": ("Bad", "text, not bytes")}, {}),
    ({"Bad.json": OK_PRESET}, {}),                  # no (name, bytes)
    ({"Bad.json": ("Bad", OK_PRESET, "more")}, {}),
    ({}, {"x.png": "text, not bytes"}),
    ({}, {"x.png": 5}),
    ({}, {"x.png": None}),
], ids=["preset-text", "preset-no-pair", "preset-triple", "cover-text",
        "cover-number", "cover-none"])
def test_contents_of_another_kind_are_refused_when_given_directly(
        home, tmp_path, watch, presets, covers):
    found = {"presets": presets, "settings": {}, "covers": covers, "version": "1"}
    this_computer()
    before = tree(tmp_path)
    with pytest.raises(backup.Refused, match="can't be used"):
        imported(found)
    assert tree(tmp_path) == before
    assert watch.writes == [] and watch.told == []


def test_plain_names_are_imported_when_given_directly(home, tmp_path, watch):
    """Only the names above are refused: spaces, brackets, leading dots
    (not "." or ".."), a bytearray are fine."""
    found = {"presets": {"Rally Cup (2).json": ("Rally Cup", OK_PRESET),
                         ".hidden.json": ("Hidden", bytearray(OK_PRESET))},
             "settings": {}, "covers": {"..x.png": b"one", "steam 1.png": b"two"},
             "version": "1"}
    imported(found)
    cfg = config.CONFIG_DIR
    assert (cfg / "Rally Cup (2).json").read_bytes() == OK_PRESET
    assert (cfg / ".hidden.json").read_bytes() == OK_PRESET
    assert (cfg / "covers" / "..x.png").read_bytes() == b"one"
    assert (cfg / "covers" / "steam 1.png").read_bytes() == b"two"
    assert sorted(p.relative_to(cfg).as_posix() for p in watch.writes) == [
        ".hidden.json", "Rally Cup (2).json", "covers/..x.png", "covers/steam 1.png"]


def test_read_skips_the_same_names_as_before(home, tmp_path):
    """What read() keeps and skips is as it was; nothing of it refuses
    the file."""
    with zipfile.ZipFile(tmp_path / "in.zip", "w") as z:
        z.writestr(backup.MANIFEST, json.dumps({"format": 1}))
        z.writestr("presets/ok.json", OK_PRESET)
        z.writestr("presets/x.txt", "not a preset")
        z.writestr("presets/a/b.json", OK_PRESET)
        z.writestr("presets/a\\b.json", OK_PRESET)
        z.writestr("presets/x.json.part", OK_PRESET)
        z.writestr("covers/ok.png", b"png")
        z.writestr("covers/x.part", b"half")
        z.writestr("covers/../x.png", b"png")
        z.writestr("other/x.json", "{}")
    found = backup.read(tmp_path / "in.zip")
    assert found["presets"] == {"ok.json": ("Ok", OK_PRESET)}
    assert found["covers"] == {"ok.png": b"png"}
    assert found["settings"] == {}


def test_only_what_was_checked_is_written(home, tmp_path, watch, monkeypatch):
    """N1: the plan changed once it was checked (here at the first write)
    changes nothing: the settings and pictures checked are written, no
    other file, nowhere else."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    plan = backup.plan_import(found)
    french = backup.plan_import(full_backup(
        tmp_path / "fr.zip", {**GOOD_SETTINGS, "app.json": {"language": "fr"}}))
    noted, elsewhere = config.write_import_file, tmp_path / "a" / "elsewhere.png"

    def then_the_plan_changes(target, data, folder=None):
        noted(target, data, folder)
        plan.settings = french.settings
        plan.covers = ((elsewhere, b"evil"),)
        plan.presets = ()
    monkeypatch.setattr(config, "write_import_file", then_the_plan_changes)
    imported(found, plan)
    assert [p.name for p in watch.writes] == WRITE_ORDER
    assert config.get_setting("language") == "de"
    assert (config.CONFIG_DIR / "covers" / "pic.png").read_bytes() == b"png"
    assert not elsewhere.exists()
    assert watch.told == []


# -- 10.5c.2: ZIP and JSON hardening of read() and plan_import() -------------
def export_with(path, entries=None):
    """An export as export() makes one (deflated), each entry in entries
    {path in it: bytes or str} added in place of the same one or after."""
    entries = dict(entries or {})
    usual = {backup.MANIFEST: json.dumps({"format": 1}),
             "presets/Ok.json": json.dumps({"name": "Ok", "values": {"FF": 5}}),
             **{"settings/" + n: json.dumps(d) for n, d in GOOD_SETTINGS.items()},
             "covers/pic.png": b"png"}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in {**usual, **entries}.items():
            z.writestr(name, data)
    return path


def patch_entry(path, name, flags=0, method=None, raw_name=None, version=None):
    """Change the entry name in the bytes of the ZIP file at path, in its
    local header and in the central directory (each exactly once): flag
    bits set, the packing method, its name (raw_name, as many bytes), the
    version needed to unpack it (central directory only)."""
    data = bytearray(path.read_bytes())
    encoded = name.encode("ascii")
    # signature, offset of: flags, method, name length, name; version needed
    for sig, flag_at, method_at, length_at, name_at, version_at in (
            (b"PK\x03\x04", 6, 8, 26, 30, None),
            (b"PK\x01\x02", 8, 10, 28, 46, 6)):
        hits, at = 0, data.find(sig)
        while at != -1:
            (length,) = struct.unpack_from("<H", data, at + length_at)
            if data[at + name_at:at + name_at + length] == encoded:
                hits += 1
                (old,) = struct.unpack_from("<H", data, at + flag_at)
                struct.pack_into("<H", data, at + flag_at, old | flags)
                if method is not None:
                    struct.pack_into("<H", data, at + method_at, method)
                if raw_name is not None:
                    assert len(raw_name) == length
                    data[at + name_at:at + name_at + length] = raw_name
                if version is not None and version_at is not None:
                    struct.pack_into("<H", data, at + version_at, version)
            at = data.find(sig, at + 4)
        assert hits == 1, (sig, name)
    path.write_bytes(bytes(data))
    return path


@pytest.fixture
def unpacked(monkeypatch):
    """Every entry read() unpacks noted; none is (the test fails if one
    is): ZipFile.read() raises, it doesn't unpack."""
    seen = []

    def read(self, name, pwd=None):
        seen.append(getattr(name, "filename", name))
        raise AssertionError(f"test: {seen[-1]} was unpacked")
    monkeypatch.setattr(zipfile.ZipFile, "read", read)
    return seen


def refused_unchanged(path, tmp_path, watch, match):
    """read() of path refuses it (Error matching match), nothing here
    changed, nothing written."""
    this_computer()
    before = tree(tmp_path / "a")
    with pytest.raises(backup.Error, match=match):
        backup.read(path)
    assert tree(tmp_path / "a") == before
    assert watch.writes == [] and watch.told == []


def test_what_an_export_is_read_with():
    assert backup.MAX_ENTRIES == 10_000
    assert backup._PACKED == (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)


@pytest.mark.parametrize("method", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED],
                         ids=["stored", "deflated"])
def test_stored_and_deflated_entries_are_read(home, tmp_path, method):
    with zipfile.ZipFile(tmp_path / "in.zip", "w", method) as z:
        z.writestr(backup.MANIFEST, json.dumps({"format": 1}))
        z.writestr("presets/Ok.json", OK_PRESET)
        z.writestr("settings/app.json", json.dumps({"language": "de"}))
        z.writestr("covers/pic.png", b"png")
        z.writestr("other/x.json", "{}")
    with zipfile.ZipFile(tmp_path / "in.zip") as z:
        assert {i.compress_type for i in z.infolist()} == {method}
    found = backup.read(tmp_path / "in.zip")
    assert found["presets"] == {"Ok.json": ("Ok", OK_PRESET)}
    assert found["settings"] == {"app.json": {"language": "de"}}
    assert found["covers"] == {"pic.png": b"png"}


def test_an_own_export_is_read_and_imported_as_it_was(home, monkeypatch, tmp_path):
    """An export made here (deflated, a directory-free tree) passes every
    new check and is imported."""
    this_computer()
    backup.export(tmp_path / "out.zip")
    with zipfile.ZipFile(tmp_path / "out.zip") as z:
        assert all(i.compress_type == zipfile.ZIP_DEFLATED and not i.flag_bits & 0x1
                   for i in z.infolist())
    move_to(monkeypatch, tmp_path, "b")
    found = backup.read(tmp_path / "out.zip")
    imported(found)
    cfg = config.CONFIG_DIR
    assert json.loads((cfg / "Ok.json").read_text()) == {"name": "Ok", "values": {"FF": 1}}
    assert (cfg / "covers" / "pic.png").read_bytes() == b"old"
    assert config.get_setting("layout") == "compact"


# Z1, Z2: what zipfile raises is refused as Error, nothing else leaks
def test_a_zip_file_version_not_read_here_is_refused(home, tmp_path, watch):
    path = patch_entry(export_with(tmp_path / "in.zip"), "presets/Ok.json", version=99)
    with pytest.raises(NotImplementedError):    # the fixture: zipfile refuses it
        zipfile.ZipFile(path)
    refused_unchanged(path, tmp_path, watch, "^not a ZIP file$")


def test_a_cut_off_zip_file_is_refused(home, tmp_path, watch):
    path = export_with(tmp_path / "in.zip")
    path.write_bytes(path.read_bytes()[:-30])
    refused_unchanged(path, tmp_path, watch, "^not a ZIP file$")


@pytest.mark.parametrize("error", [NotImplementedError, ValueError, EOFError,
                                   zipfile.BadZipFile])
def test_what_opening_raises_is_refused(home, tmp_path, watch, monkeypatch, error):
    path = export_with(tmp_path / "in.zip")
    opened = []

    def zip_file(*args, **kwargs):     # raises, opens nothing
        opened.append(args)
        raise error("test: can't be opened")
    monkeypatch.setattr(zipfile, "ZipFile", zip_file)
    refused_unchanged(path, tmp_path, watch, "^not a ZIP file$")
    assert opened == [(path,)]


@pytest.mark.parametrize("error", [zipfile.BadZipFile, ValueError, RuntimeError,
                                   NotImplementedError, EOFError, zlib.error])
@pytest.mark.parametrize("name", ["presets/Ok.json", "settings/app.json",
                                  "covers/pic.png", "other/x.json"])
def test_what_unpacking_raises_is_refused(home, tmp_path, watch, monkeypatch,
                                          error, name):
    """D3: also an entry skipped is unpacked, as before."""
    path = export_with(tmp_path / "in.zip", {"other/x.json": "{}"})
    real_read = zipfile.ZipFile.read

    def read(self, info, pwd=None):     # raises for name, never reads it
        if info.filename == name:
            raise error("test: damaged")
        return real_read(self, info, pwd)
    monkeypatch.setattr(zipfile.ZipFile, "read", read)
    refused_unchanged(path, tmp_path, watch, f"^{re.escape(name)} is damaged$")


@pytest.mark.parametrize("method", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED],
                         ids=["stored", "deflated"])
def test_damaged_bytes_in_an_entry_are_refused(home, tmp_path, watch, method):
    path = tmp_path / "in.zip"
    with zipfile.ZipFile(path, "w", method) as z:
        z.writestr(backup.MANIFEST, json.dumps({"format": 1}))
        z.writestr("presets/Ok.json", OK_PRESET * 20)
    data = bytearray(path.read_bytes())
    with zipfile.ZipFile(path) as z:
        info = z.getinfo("presets/Ok.json")
    assert info.compress_size > 12
    at = info.header_offset            # the data follow the local header
    start = at + 30 + sum(struct.unpack_from("<HH", data, at + 26))
    data[start + 2:start + 12] = bytes(b ^ 0xFF for b in data[start + 2:start + 12])
    path.write_bytes(bytes(data))
    refused_unchanged(path, tmp_path, watch, r"^presets/Ok\.json is damaged$")


# Z2: refused before anything is unpacked
@pytest.mark.parametrize("name", [backup.MANIFEST, "presets/Ok.json",
                                  "settings/games.json", "covers/pic.png",
                                  "other/x.json", "presets/../evil.json"])
def test_an_encrypted_entry_is_refused_before_anything_is_unpacked(
        home, tmp_path, watch, unpacked, name):
    path = patch_entry(export_with(tmp_path / "in.zip", {"other/x.json": "{}",
                                                         "presets/../evil.json": "{}"}),
                       name, flags=0x1)
    with zipfile.ZipFile(path) as z:            # the fixture: really encrypted
        assert z.getinfo(name).flag_bits & 0x1
        assert all(not i.flag_bits & 0x1 for i in z.infolist() if i.filename != name)
    refused_unchanged(path, tmp_path, watch, f"^{re.escape(name)} is encrypted$")
    assert unpacked == []


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA, 93, 99],
                         ids=["bzip2", "lzma", "zstd", "unknown"])
@pytest.mark.parametrize("name", [backup.MANIFEST, "presets/Ok.json",
                                  "settings/app.json", "covers/pic.png", "other/x.json"])
def test_an_entry_packed_otherwise_is_refused_before_anything_is_unpacked(
        home, tmp_path, watch, unpacked, method, name):
    """D4: only stored and deflated, also for an entry skipped."""
    path = patch_entry(export_with(tmp_path / "in.zip", {"other/x.json": "{}"}),
                       name, method=method)
    with zipfile.ZipFile(path) as z:
        assert z.getinfo(name).compress_type == method
    refused_unchanged(path, tmp_path, watch,
                      f"^{re.escape(name)} is packed in a way not read here$")
    assert unpacked == []


# Z3: entries twice, names cut at a NUL
@pytest.mark.parametrize("name", [backup.MANIFEST, "presets/Ok.json",
                                  "settings/app.json", "settings/games.json",
                                  "covers/pic.png"])
def test_an_entry_imported_twice_refuses_the_export(home, tmp_path, watch,
                                                    unpacked, name):
    """D2: not the last one taken (as before), nor the first."""
    path = export_with(tmp_path / "in.zip")
    with pytest.warns(UserWarning, match="Duplicate name"):
        with zipfile.ZipFile(path, "a") as z:
            z.writestr(name, "[]" if name == "settings/games.json" else "{}")
    refused_unchanged(path, tmp_path, watch, f"^{re.escape(name)} is in it twice$")
    assert unpacked == []


@pytest.mark.parametrize("name", ["other/x.json", "presets/x.txt",
                                  "presets/a/b.json", "covers/x.part"])
def test_an_entry_skipped_twice_is_skipped_as_before(home, tmp_path, name):
    path = export_with(tmp_path / "in.zip", {name: "{}"})
    with pytest.warns(UserWarning, match="Duplicate name"):
        with zipfile.ZipFile(path, "a") as z:
            z.writestr(name, "{}")
    found = backup.read(path)
    assert found["presets"] == {"Ok.json": ("Ok", json.dumps(
        {"name": "Ok", "values": {"FF": 5}}).encode())}
    assert found["settings"] == GOOD_SETTINGS
    assert found["covers"] == {"pic.png": b"png"}


def _nul_named(path, name, placeholder):
    """Rename the entry placeholder of the ZIP file at path to name (as
    many bytes, with a NUL), which zipfile cuts at the NUL."""
    patch_entry(path, placeholder, raw_name=name.encode("ascii"))
    with zipfile.ZipFile(path) as z:        # the fixture: the NUL is there
        info = [i for i in z.infolist() if "\0" in i.orig_filename]
        assert [(i.orig_filename, i.filename) for i in info] == [
            (name, name.partition("\0")[0])]
    return path


def test_a_name_cut_at_a_nul_is_no_manifest(home, tmp_path, watch):
    path = tmp_path / "in.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("manifest.jsonQx", json.dumps({"format": 1}))
        z.writestr("presets/Ok.json", OK_PRESET)
    _nul_named(path, "manifest.json\0x", "manifest.jsonQx")
    refused_unchanged(path, tmp_path, watch, "^not an Understeer export$")


@pytest.mark.parametrize("name", ["presets/Ok.json", "settings/app.json",
                                  "covers/pic.png"])
def test_a_name_cut_at_a_nul_is_skipped_also_next_to_its_namesake(
        home, tmp_path, name):
    """Not imported, and not taken as the same entry twice: the entry of
    that name (before it) is read as if it were alone."""
    path = export_with(tmp_path / "in.zip", {name + "Qx": b"evil"})
    _nul_named(path, name + "\0x", name + "Qx")
    found = backup.read(path)
    assert found["presets"]["Ok.json"][0] == "Ok"
    assert found["settings"] == GOOD_SETTINGS
    assert found["covers"] == {"pic.png": b"png"}


def _unicode_named(path, name, placeholder="x/placeholder.json", data=b"{}"):
    """Add an entry placeholder whose Unicode path field (0x7075), which
    zipfile takes instead, names it name."""
    encoded = name.encode("utf-8")
    info = zipfile.ZipInfo(placeholder)
    info.extra = struct.pack("<HHBL", 0x7075, 5 + len(encoded), 1,
                             zlib.crc32(placeholder.encode("ascii"))) + encoded
    with zipfile.ZipFile(path, "a") as z:
        z.writestr(info, data)
    with zipfile.ZipFile(path) as z:        # the fixture: zipfile takes the field
        taken = [i for i in z.infolist() if i.orig_filename == placeholder]
        assert [i.filename for i in taken] == [name.partition("\0")[0]]
    return path


def test_a_unicode_name_with_a_nul_is_skipped(home, tmp_path):
    path = _unicode_named(export_with(tmp_path / "in.zip"),
                          "presets/Evil.json\0x", data=OK_PRESET)
    found = backup.read(path)
    assert list(found["presets"]) == ["Ok.json"]


def test_a_unicode_name_imported_twice_refuses_the_export(home, tmp_path, watch):
    """The same entry imported, though its name in the file differs."""
    path = _unicode_named(export_with(tmp_path / "in.zip"), "presets/Ok.json",
                          data=OK_PRESET)
    refused_unchanged(path, tmp_path, watch, r"^presets/Ok\.json is in it twice$")


# Z4: entries counted, folders too
def test_the_number_of_entries_is_limited(home, tmp_path, watch, monkeypatch):
    path = export_with(tmp_path / "in.zip")         # 7 entries
    monkeypatch.setattr(backup, "MAX_ENTRIES", 8)
    with zipfile.ZipFile(path, "a") as z:
        z.writestr("other/", b"")
    with zipfile.ZipFile(path) as z:
        assert len(z.infolist()) == 8
    assert backup.read(path)["settings"] == GOOD_SETTINGS       # at the limit
    with zipfile.ZipFile(path, "a") as z:
        z.writestr("more/", b"")
    refused_unchanged(path, tmp_path, watch, "^too many files in it$")


# J1: JSON nested no deeper than its limit, checked before it is parsed
def _nest(levels, kind=dict):
    """JSON text of levels lists or objects in each other."""
    if kind is list:
        return "[" * levels + "]" * levels
    text = "{}"
    for _ in range(levels - 1):
        text = '{"a": ' + text + "}"
    return text


def _nested(name, levels):
    """(entry, text, message if refused) of the entry name of an export
    nested levels deep."""
    if name == backup.MANIFEST:
        return (name, '{"format": 1, "x": ' + _nest(levels - 1) + "}",
                "^not an Understeer export: ")
    if name == "presets/Ok.json":
        return (name, '{"name": "Ok", "values": {}, "x": ' + _nest(levels - 1) + "}",
                r"^presets/Ok\.json is not a preset: ")
    kind = backup.SETTINGS_KIND[name.partition("/")[2]]
    return name, _nest(levels, kind), f"^{re.escape(name)} is damaged: "


NESTED = [backup.MANIFEST, "presets/Ok.json"] + ["settings/" + n for n in backup.SETTINGS]


@pytest.fixture
def parser(monkeypatch):
    """json.loads() of config replaced: parser.refuse texts are never
    parsed (AssertionError, nothing delegated), parser.fails ones raise
    RecursionError (nothing parsed either); others are parsed."""
    real = json.loads

    class Parser:
        refuse, fails, given = set(), set(), []

        @staticmethod
        def loads(text, **kwargs):
            if text in Parser.refuse:
                Parser.given.append(text)
                raise AssertionError("test: too deep a text was parsed")
            if text in Parser.fails:
                raise RecursionError("test: maximum recursion depth exceeded")
            return real(text, **kwargs)
        dumps = staticmethod(json.dumps)
    monkeypatch.setattr(config, "json", Parser)
    return Parser


@pytest.mark.parametrize("name", NESTED)
def test_json_nested_too_deeply_is_refused_before_it_is_parsed(
        home, tmp_path, watch, parser, name):
    entry, text, message = _nested(name, 65)
    parser.refuse.add(text)
    refused_unchanged(export_with(tmp_path / "in.zip", {entry: text}), tmp_path,
                      watch, message + ".*nested too deeply")
    assert parser.given == []


@pytest.mark.parametrize("name", NESTED)
def test_json_nested_as_deep_as_allowed_is_read(home, tmp_path, name):
    entry, text, _message = _nested(name, 64)
    found = backup.read(export_with(tmp_path / "in.zip", {entry: text}))
    if entry.startswith("settings/"):
        assert found["settings"][entry[9:]] == json.loads(text)
    elif entry.startswith("presets/"):
        assert found["presets"]["Ok.json"] == ("Ok", text.encode())


@pytest.mark.parametrize("name", NESTED)
def test_a_recursion_error_of_the_parser_is_refused(
        home, tmp_path, watch, parser, name):
    entry, text, message = _nested(name, 3)
    parser.fails.add(text)
    refused_unchanged(export_with(tmp_path / "in.zip", {entry: text}), tmp_path,
                      watch, message + ".*nested too deeply")


@pytest.mark.parametrize("data", [b"\xff\xfe", b"{not json", b"", b"[]", b"5",
                                  b'{"values": []}', b'{"values": 5}'],
                         ids=["no-utf8", "no-json", "empty", "list", "number",
                              "values-list", "values-number"])
def test_a_preset_that_isnt_one_refuses_the_export(home, tmp_path, watch, data):
    refused_unchanged(export_with(tmp_path / "in.zip", {"presets/Ok.json": data}),
                      tmp_path, watch, r"^presets/Ok\.json is not a preset: ")


def test_presets_and_settings_are_read_as_leniently_as_before(home, tmp_path):
    """D5, D6: NaN, Infinity and keys twice are read as this computer's
    files are; the preset's bytes are kept as they were."""
    preset = b'{"name": "Ok", "name": "Twice", "values": {"FF": NaN, "x": -Infinity}}'
    path = export_with(tmp_path / "in.zip", {
        "presets/Ok.json": preset,
        "settings/app.json": '{"language": "fr", "language": "de", "x": Infinity}'})
    found = backup.read(path)
    assert found["presets"]["Ok.json"] == ("Twice", preset)
    assert found["settings"]["app.json"]["language"] == "de"
    assert found["settings"]["app.json"]["x"] == float("inf")


# J2: presets given directly are checked as read() checks them
DEEP_PRESET = ('{"name": "Ok", "values": {}, "x": ' + _nest(64) + "}").encode()


@pytest.mark.parametrize("data", [b"\xff\xfe", b"{not json", b"", b"[]", b"5",
                                  b'{"values": []}', DEEP_PRESET],
                         ids=["no-utf8", "no-json", "empty", "list", "number",
                              "values-list", "too-deep"])
def test_a_preset_that_isnt_one_is_refused_when_given_directly(
        home, tmp_path, watch, parser, data):
    parser.refuse.add(DEEP_PRESET.decode())
    found = found_by_hand({"app.json": {"language": "fr"}})
    found["presets"]["Bad.json"] = ("Bad", data)
    this_computer()
    before = tree(tmp_path)
    with pytest.raises(backup.Refused, match=r"^presets/'Bad\.json' can't be imported: "):
        backup.plan_import(found)
    with pytest.raises(backup.Refused, match=r"^presets/'Bad\.json' can't be imported: "):
        imported(found)
    assert tree(tmp_path) == before
    assert watch.writes == [] and watch.told == []
    assert parser.given == []


def test_a_recursion_error_of_a_preset_given_directly_is_refused(
        home, tmp_path, watch, parser):
    data = b'{"name": "Bad", "values": {}}'
    parser.fails.add(data.decode())
    found = found_by_hand({})
    found["presets"]["Bad.json"] = ("Bad", data)
    this_computer()
    before = tree(tmp_path)
    with pytest.raises(backup.Refused, match="nested too deeply"):
        backup.plan_import(found)
    assert tree(tmp_path) == before
    assert watch.writes == []


def test_a_lenient_preset_given_directly_is_imported(home, tmp_path, watch):
    data = b'{"name": "Ok", "values": {"FF": NaN, "FF": 3}}'
    found = {"presets": {"Lenient.json": ("Ok", data)}, "settings": {},
             "covers": {}, "version": "1"}
    imported(found)
    assert (config.CONFIG_DIR / "Lenient.json").read_bytes() == data
    assert [p.name for p in watch.writes] == ["Lenient.json"]


# -- 10.5d.2b: the safety copy made before an import --------------------------
@pytest.fixture
def umask():
    """Set the umask for the test (umask(mask)), the old one back after."""
    old = os.umask(0o022)
    yield os.umask
    os.umask(old)


def _copied(copy):
    """(restore.json as a dict, README.txt, {entry: bytes}) of copy."""
    with zipfile.ZipFile(copy.path) as z:
        return (json.loads(z.read(backup.RESTORE)), z.read(backup.README).decode(),
                {name: z.read(name) for name in z.namelist()
                 if name not in (backup.RESTORE, backup.README)})


def _safety_folder():
    return session_log.LOG_DIR / backup.SAFETY_FOLDER


WRITTEN = ["Ok.json", *("settings/" + n for n in GOOD_SETTINGS), "covers/pic.png"]


@pytest.mark.parametrize("mask", [0o000, 0o022, 0o077])
def test_a_safety_copy_holds_every_file_the_import_writes(home, tmp_path, watch,
                                                         monkeypatch, umask, mask):
    """As it is, also the settings that stay on this computer; private
    (0700, 0600), no export, nothing written before import_()."""
    umask(mask)
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    cfg = config.CONFIG_DIR
    (cfg / "settings" / "app.json").write_text(
        json.dumps({"layout": "compact", "update_check": False, "beta_notify": True}))
    os.chmod(cfg / "Ok.json", 0o640)
    originals = {name: (cfg / name).read_bytes() for name in WRITTEN}
    modes = {name: stat.S_IMODE(os.lstat(cfg / name).st_mode) for name in WRITTEN}

    def no_export(*_args):
        raise AssertionError("test: an export made")
    monkeypatch.setattr(backup, "export", no_export)
    copy = backup.safety_copy(backup.plan_import(found))
    assert watch.writes == []
    folder = _safety_folder()
    assert copy.path.parent == folder
    assert re.fullmatch(r"before-import-\d{8}-\d{6}\.zip", copy.path.name)
    assert os.listdir(folder) == [copy.path.name]          # no temporary file left
    assert stat.S_IMODE(os.lstat(folder).st_mode) == 0o700
    assert stat.S_IMODE(os.lstat(copy.path).st_mode) == 0o600
    restore, readme, entries = _copied(copy)
    assert restore["format"] == "understeer-safety-copy" and restore["version"] == 1
    assert restore["config_dir"] == str(cfg) and restore["folders"] == []
    assert sorted(e["relative"] for e in restore["files"]) == sorted(WRITTEN)
    assert sorted(entries) == sorted("files/" + name for name in WRITTEN)
    for e in restore["files"]:
        data = entries[e["entry"]]
        assert e["state"] == "file" and e["entry"] == "files/" + e["relative"]
        assert e["path"] == str(cfg / e["relative"])
        assert data == originals[e["relative"]]
        assert e["size"] == len(data) and e["sha256"] == hashlib.sha256(data).hexdigest()
        assert e["mode"] == f"{modes[e['relative']]:04o}"
        assert f"- copy {e['entry']} to {e['path']}" in readme
    assert b"update_check" in entries["files/settings/app.json"]
    assert "Private" in readme and "can't import it" in readme
    with pytest.raises(backup.Error):
        backup.read(copy.path)                              # no export
    backup.import_(found, copy)
    assert stat.S_IMODE(os.lstat(cfg / "Ok.json").st_mode) == 0o640    # kept


def test_missing_files_and_folders_are_noted_and_made_private(home, tmp_path, watch):
    found = full_backup(tmp_path / "in.zip")
    cfg = config.CONFIG_DIR
    copy = backup.safety_copy(backup.plan_import(found))
    restore, readme, entries = _copied(copy)
    assert entries == {} and not cfg.exists()
    assert sorted(e["relative"] for e in restore["files"]) == sorted(WRITTEN)
    assert all(e["state"] == "missing" for e in restore["files"])
    assert restore["folders"] == [{"path": str(f), "state": "missing-folder"}
                                  for f in (cfg, cfg / "settings", cfg / "covers")]
    for e in restore["files"]:
        assert f"- delete {e['path']} (it wasn't there before)" in readme
    for f in (cfg, cfg / "settings", cfg / "covers"):
        assert f"- delete the folder {f} once it is empty" in readme
    backup.import_(found, copy)
    for f in (cfg, cfg / "settings", cfg / "covers"):
        assert stat.S_IMODE(os.lstat(f).st_mode) == 0o700
    for name in WRITTEN:
        assert stat.S_IMODE(os.lstat(cfg / name).st_mode) == 0o600
    assert [p.relative_to(cfg).as_posix() for p in watch.writes] == [
        "covers/pic.png", "Ok.json", *("settings/" + n for n in SETTINGS_ORDER)]


@pytest.mark.parametrize("there", [True, False], ids=["files-there", "nothing-there"])
def test_a_safety_copy_puts_back_by_hand_what_was_there(home, tmp_path, there):
    """As README.txt says: each file copied back, each that wasn't there
    deleted, then each folder that wasn't (empty by then)."""
    found = full_backup(tmp_path / "in.zip")
    if there:
        this_computer()
    before = tree(tmp_path / "a")
    copy = backup.safety_copy(backup.plan_import(found))
    backup.import_(found, copy)
    assert tree(tmp_path / "a") != before
    restore, _readme, entries = _copied(copy)
    for e in restore["files"]:
        path = pathlib.Path(e["path"])
        if e["state"] == "file":
            path.write_bytes(entries[e["entry"]])
        else:
            path.unlink()
    for folder in reversed(restore["folders"]):
        pathlib.Path(folder["path"]).rmdir()            # empty: one folder, no tree
    assert tree(tmp_path / "a") == before


def test_a_safety_copy_never_replaces_one(home, tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "_stamp", lambda: "20260101-000000")
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    legacy = session_log.LOG_DIR / "before-import.zip"     # of an older Understeer
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"older copy")
    first = backup.safety_copy(backup.plan_import(found))
    assert first.path.name == "before-import-20260101-000000.zip"
    kept = first.path.read_bytes()
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    taken = _safety_folder() / "before-import-20260101-000000-2.zip"
    taken.symlink_to(outside)
    second = backup.safety_copy(backup.plan_import(found))
    assert second.path.name == "before-import-20260101-000000-3.zip"
    assert first.path.read_bytes() == kept and taken.is_symlink()
    assert outside.read_bytes() == b"outside"
    assert sorted(os.listdir(_safety_folder())) == sorted(
        [first.path.name, taken.name, second.path.name])
    backup.import_(found, second)
    assert legacy.read_bytes() == b"older copy"
    assert first.path.read_bytes() == kept


def test_no_free_name_for_a_safety_copy_refuses(home, tmp_path, watch, monkeypatch):
    monkeypatch.setattr(backup, "_stamp", lambda: "20260101-000000")
    monkeypatch.setattr(backup, "SAFETY_TRIES", 2)
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    folder = _safety_folder()
    folder.mkdir(parents=True)
    os.chmod(folder, 0o700)
    for name in ("before-import-20260101-000000.zip", "before-import-20260101-000000-2.zip"):
        (folder / name).write_bytes(b"taken")
    before, here = tree(tmp_path / "state"), tree(tmp_path / "a")
    with pytest.raises(backup.Refused, match="no free name"):
        backup.safety_copy(backup.plan_import(found))
    assert tree(tmp_path / "state") == before and tree(tmp_path / "a") == here
    assert watch.writes == []


@pytest.mark.parametrize("kind", ["open", "symlink", "file", "log-symlink"])
def test_the_safety_folder_must_be_a_private_one_of_ours(home, tmp_path, watch, kind):
    """Refused and left as it is: never chmod()ed, never written through."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    top, elsewhere = session_log.LOG_DIR, tmp_path / "elsewhere"
    elsewhere.mkdir()
    if kind == "log-symlink":
        top.parent.mkdir(parents=True)
        top.symlink_to(elsewhere)
    else:
        top.mkdir(parents=True)
        folder = top / backup.SAFETY_FOLDER
        if kind == "open":
            folder.mkdir()
            os.chmod(folder, 0o755)
        elif kind == "symlink":
            folder.symlink_to(elsewhere)
        else:
            folder.write_bytes(b"a file")
    plan = backup.plan_import(found)
    before, here = tree(tmp_path / "state"), tree(tmp_path / "a")
    with pytest.raises(backup.Refused, match="no safety copy could be made"):
        backup.safety_copy(plan)
    assert tree(tmp_path / "state") == before and tree(tmp_path / "a") == here
    assert tree(elsewhere) == {} and watch.writes == []
    if kind == "open":
        assert stat.S_IMODE(os.lstat(top / backup.SAFETY_FOLDER).st_mode) == 0o755


@pytest.mark.parametrize("limit,value", [("MAX_FILE", 4), ("MAX_TOTAL", 40),
                                         ("MAX_ENTRIES", 5), ("MAX_SAFETY_ARCHIVE", 10)])
def test_a_safety_copy_over_a_limit_refuses_the_import(home, tmp_path, watch,
                                                       monkeypatch, limit, value):
    """Over the limit as read (the reading is limited, test_config), never
    a copy with files left out; nothing published."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    plan = backup.plan_import(found)
    monkeypatch.setattr(backup, limit, value)
    here = tree(tmp_path / "a")
    with pytest.raises(backup.Refused, match="no safety copy could be made"):
        backup.safety_copy(plan)
    assert not _safety_folder().exists()
    assert tree(tmp_path / "a") == here and watch.writes == []


@pytest.mark.parametrize("kind", ["preset-symlink", "preset-folder", "picture-fifo",
                                  "settings-symlink", "config-symlink"])
def test_a_target_that_cant_be_copied_refuses_the_import(home, tmp_path, watch,
                                                         monkeypatch, kind):
    """Nothing is read through a symlink, no FIFO opened (the spy refuses
    to open pic.png), no copy made."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    cfg, outside = config.CONFIG_DIR, tmp_path / "outside"
    outside.write_bytes(b"outside")
    if kind == "preset-symlink":
        (cfg / "Ok.json").unlink()
        (cfg / "Ok.json").symlink_to(outside)
    elif kind == "preset-folder":
        (cfg / "Ok.json").unlink()
        (cfg / "Ok.json").mkdir()
    elif kind == "picture-fifo":
        (cfg / "covers" / "pic.png").unlink()
        os.mkfifo(cfg / "covers" / "pic.png")
    elif kind == "settings-symlink":
        (cfg / "settings").rename(tmp_path / "elsewhere")
        (cfg / "settings").symlink_to(tmp_path / "elsewhere")
    else:
        cfg.rename(tmp_path / "real")
        cfg.symlink_to(tmp_path / "real")
    real_open = os.open

    def never_the_fifo(path, flags, mode=0o777, *, dir_fd=None):
        if str(path).endswith("pic.png"):
            raise AssertionError("test: pic.png opened")
        return real_open(path, flags, mode, dir_fd=dir_fd)
    plan = backup.plan_import(found)
    here = tree(tmp_path)
    with monkeypatch.context() as m:
        m.setattr(os, "open", never_the_fifo)
        with pytest.raises(backup.Refused, match="no safety copy could be made"):
            backup.safety_copy(plan)
    assert tree(tmp_path) == here and watch.writes == []
    assert not _safety_folder().exists()


@pytest.mark.parametrize("failing", ["temporary-fsync", "folder-fsync", "changed-before-check"])
def test_a_safety_copy_not_made_durable_or_not_as_written_refuses(
        home, tmp_path, watch, monkeypatch, failing):
    """Published copies stay (named in the message), never deleted;
    a temporary file of our own never stays."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    folder = _safety_folder()
    folder.mkdir(parents=True)
    os.chmod(folder, 0o700)
    plan = backup.plan_import(found)
    real_fsync, calls = os.fsync, []

    def fsync(fd):
        calls.append(fd)
        if failing == "temporary-fsync" and len(calls) == 1:
            raise OSError(errno.EIO, "test: not made durable")
        if len(calls) == 2:                 # the folder, once the copy is linked
            if failing == "folder-fsync":
                raise OSError(errno.EIO, "test: not made durable")
            if failing == "changed-before-check":
                [name] = [n for n in os.listdir(folder) if n.endswith(".zip")]
                with open(folder / name, "ab") as f:
                    f.write(b"x")
        return real_fsync(fd)
    here = tree(tmp_path / "a")
    with monkeypatch.context() as m:
        m.setattr(os, "fsync", fsync)
        with pytest.raises(backup.Refused) as refused:
            backup.safety_copy(plan)
    names = os.listdir(folder)
    if failing == "temporary-fsync":
        assert names == []
    else:
        [name] = names
        assert name.endswith(".zip") and str(folder / name) in str(refused.value)
        assert "was made, but then" in str(refused.value)
    assert tree(tmp_path / "a") == here and watch.writes == []


def test_an_import_takes_only_a_valid_copy_of_its_own_plan(home, tmp_path, watch):
    """No import without one: none, a plan instead, one made by hand, one
    of another import, one deleted, replaced, changed or cut, of a plan
    changed since, of files changed since, one used already: all refused
    before anything is written."""
    found = full_backup(tmp_path / "in.zip")
    other = full_backup(tmp_path / "other.zip")
    this_computer()
    before = tree(tmp_path / "a")

    def refused(copy, why):
        with pytest.raises(backup.Refused, match=re.escape(why)):
            backup.import_(found, copy)
        assert tree(tmp_path / "a") == before and watch.writes == []

    def fresh():
        return backup.safety_copy(backup.plan_import(found))
    with pytest.raises(TypeError):
        backup.import_(found)                               # no way without one
    refused(None, "no safety copy made")
    refused(backup.plan_import(found), "no safety copy made")
    refused(backup.SafetyCopy(fresh().path), "no safety copy made")
    refused(backup.safety_copy(backup.plan_import(other)), "another import")
    copy = fresh()
    copy.path.unlink()
    refused(copy, "can't be used")
    copy = fresh()
    data = copy.path.read_bytes()
    copy.path.unlink()
    copy.path.write_bytes(data)
    refused(copy, "can't be used")
    copy = fresh()
    with open(copy.path, "r+b") as f:                       # the same size
        f.seek(10)
        byte = f.read(1)
        f.seek(10)
        f.write(bytes([byte[0] ^ 1]))
    refused(copy, "can't be used")
    copy = fresh()
    os.truncate(copy.path, 100)
    refused(copy, "can't be used")
    plan = backup.plan_import(found)
    copy = backup.safety_copy(plan)
    plan.presets = ((plan.presets[0][0], b"something else"),)
    refused(copy, "doesn't fit")
    copy = fresh()
    (config.CONFIG_DIR / "Ok.json").write_bytes(b'{"values": {}}')
    before = tree(tmp_path / "a")
    refused(copy, "changed since the safety copy was made")
    copy = fresh()
    backup.import_(found, copy)                             # its own: imported
    after = tree(tmp_path / "a")
    with pytest.raises(backup.Refused, match="used already"):
        backup.import_(found, copy)
    assert tree(tmp_path / "a") == after


@pytest.mark.parametrize("failing,error,stops", [
    ("Understeer", "WriteRefused", "Refused"),
    ("Understeer", "WriteUnfinished", "Incomplete"),
    ("settings", "WriteRefused", "Incomplete"),
], ids=["first-refused", "first-unfinished", "after-one-made"])
def test_a_folder_that_cant_be_made_stops_the_import(home, tmp_path, watch, monkeypatch,
                                                     failing, error, stops):
    """A folder made counts as a change: Refused only if none was."""
    found = full_backup(tmp_path / "in.zip")
    copy = backup.safety_copy(backup.plan_import(found))
    real = config.make_import_folder

    def make(target, parent=None):          # the failing one makes nothing
        if target.path.name == failing:
            raise getattr(config, error)(errno.ENOSPC, "No space left on device")
        return real(target, parent)
    monkeypatch.setattr(config, "make_import_folder", make)
    other = {"Refused": backup.Incomplete, "Incomplete": backup.Refused}[stops]
    with pytest.raises(getattr(backup, stops), match="No space left on device") as stopped:
        backup.import_(found, copy)
    assert not isinstance(stopped.value, other)
    assert watch.writes == []
    assert config.CONFIG_DIR.exists() is (failing == "settings")


def test_foreign_temporary_files_are_left_alone(home, tmp_path, watch, monkeypatch):
    """Neither opened (the spy refuses to), nor changed, nor deleted."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    cfg, outside = config.CONFIG_DIR, tmp_path / "outside"
    outside.write_bytes(b"outside")
    os.mkfifo(cfg / "Ok.json.part")
    (cfg / "settings" / "app.json.part").symlink_to(outside)
    os.link(outside, cfg / "covers" / "pic.png.part")
    (cfg / ".understeer-import-0000000000000000.part").write_bytes(b"someone else's")
    foreign = {p: os.lstat(p) for p in (
        cfg / "Ok.json.part", cfg / "settings" / "app.json.part",
        cfg / "covers" / "pic.png.part", cfg / ".understeer-import-0000000000000000.part")}
    real_open = os.open

    def not_those(path, flags, mode=0o777, *, dir_fd=None):
        if any(str(path) == p.name or pathlib.Path(path) == p for p in foreign):
            raise AssertionError(f"test: {path} opened")
        return real_open(path, flags, mode, dir_fd=dir_fd)
    with monkeypatch.context() as m:
        m.setattr(os, "open", not_those)
        imported(found)
    for p, st in foreign.items():
        now = os.lstat(p)
        assert (stat.S_IFMT(now.st_mode), now.st_ino) == (stat.S_IFMT(st.st_mode), st.st_ino)
    assert outside.read_bytes() == b"outside"
    assert (cfg / ".understeer-import-0000000000000000.part").read_bytes() == b"someone else's"
    assert (cfg / "Ok.json").read_bytes() == json.dumps(
        {"name": "Ok", "values": {"FF": 5}}).encode()


# -- 10.5d.2b1: refusals told apart; the folders and copy checked closely --------
def _fd_path(fd):
    """The path the file descriptor fd is open on (Linux)."""
    return os.readlink(f"/proc/self/fd/{fd}")


class _Theirs:
    """An os.stat_result as if someone else owned the file (st_uid)."""

    def __init__(self, st):
        self._st = st

    @property
    def st_uid(self):
        return self._st.st_uid + 1

    def __getattr__(self, name):
        return getattr(self._st, name)


def _theirs(monkeypatch, path):
    """os.fstat() telling only path as someone else's (no root, no chown)."""
    real, target = os.fstat, os.path.realpath(path)

    def fstat(fd):
        st = real(fd)
        return _Theirs(st) if _fd_path(fd) == target else st
    monkeypatch.setattr(os, "fstat", fstat)


def _endless(monkeypatch, path):
    """os.read() giving bytes without end for the file at path; the list
    returned gets each size asked. Fails the test once more than the
    size of the file and one byte is asked for."""
    real, target, asked = os.read, os.path.realpath(path), []

    def read(fd, n):
        if _fd_path(fd) != target:
            return real(fd, n)
        asked.append(n)
        if sum(asked) > os.fstat(fd).st_size + 1:
            raise AssertionError("test: read past the limit")
        return b"x" * n
    monkeypatch.setattr(os, "read", read)
    return asked


def _copies_in(folder):
    return sorted(n for n in os.listdir(folder) if n.endswith(".zip")) if folder.exists() else []


def test_a_plan_refused_is_no_copy_failed(home, tmp_path, watch):
    """safety_copy(): a plan that can't be used is Refused, no CopyFailed;
    nothing made, nothing named."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    plan = backup.plan_import(found)
    backup.import_(found, backup.safety_copy(plan))         # the plan used
    made = _copies_in(_safety_folder())
    for unusable in (plan, backup.plan_import(full_backup(tmp_path / "other.zip")), None):
        if unusable is not None and unusable is not plan:
            unusable.presets = ()                           # changed since planned
        with pytest.raises(backup.Refused) as refused:
            backup.safety_copy(unusable)
        assert type(refused.value) is backup.Refused and refused.value.verified is None
    assert _copies_in(_safety_folder()) == made


@pytest.mark.parametrize("failing", ["limit", "temporary-fsync", "folder-fsync"])
def test_a_copy_failed_names_only_one_published(home, tmp_path, watch, monkeypatch, failing):
    """CopyFailed.made: the copy published but not verified (it stays),
    else None; never told as verified."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    plan = backup.plan_import(found)
    folder = _safety_folder()
    folder.mkdir(parents=True)
    os.chmod(folder, 0o700)
    real_fsync, calls = os.fsync, []

    def fsync(fd):
        calls.append(fd)
        if (failing, len(calls)) in (("temporary-fsync", 1), ("folder-fsync", 2)):
            raise OSError(errno.EIO, "test: not made durable")
        return real_fsync(fd)
    here = tree(tmp_path / "a")
    with monkeypatch.context() as m:
        m.setattr(os, "fsync", fsync)
        if failing == "limit":
            m.setattr(backup, "MAX_FILE", 4)
        with pytest.raises(backup.CopyFailed) as failed:
            backup.safety_copy(plan)
    assert failed.value.verified is None
    if failing == "folder-fsync":
        [name] = _copies_in(folder)
        assert failed.value.made == folder / name and (folder / name).exists()
    else:
        assert failed.value.made is None and _copies_in(folder) == []
    assert tree(tmp_path / "a") == here and watch.writes == []


@pytest.mark.parametrize("case", ["none", "made-by-hand", "used", "deleted", "damaged"])
def test_a_copy_unusable_is_told_as_such(home, tmp_path, watch, case):
    """CopyUnusable: verified None; path the copy made by safety_copy(),
    if it was one (else None). Nothing written."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    copy = backup.safety_copy(backup.plan_import(found))
    if case == "none":
        given = None
    elif case == "made-by-hand":
        given = backup.SafetyCopy(copy.path)
    elif case == "used":
        backup.import_(found, copy)
        given = copy
    elif case == "deleted":
        copy.path.unlink()
        given = copy
    else:
        os.truncate(copy.path, 10)
        given = copy
    before = tree(tmp_path / "a")
    watch.writes.clear()
    with pytest.raises(backup.CopyUnusable) as unusable:
        backup.import_(found, given)
    assert unusable.value.verified is None
    assert unusable.value.path == (copy.path if case in ("deleted", "damaged") else None)
    assert tree(tmp_path / "a") == before and watch.writes == []


@pytest.mark.parametrize("case", ["plan-changed", "plan-used", "target-changed",
                                  "first-write-refused"])
def test_a_refusal_after_the_copy_was_checked_names_it(home, tmp_path, watch,
                                                       monkeypatch, case):
    """Refused (no CopyUnusable), verified: the copy checked right before."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    plan = backup.plan_import(found)
    copy = backup.safety_copy(plan)
    if case == "plan-changed":
        plan.presets = ()
    elif case == "plan-used":
        backup.import_(found, backup.safety_copy(plan))     # another copy of it
    elif case == "target-changed":
        (config.CONFIG_DIR / "Ok.json").write_bytes(b'{"values": {}}')
    else:
        def refused(target, data, folder=None):
            raise config.WriteRefused(errno.ENOSPC, "No space left on device")
        monkeypatch.setattr(config, "write_import_file", refused)
    before = tree(tmp_path / "a")
    watch.writes.clear()
    with pytest.raises(backup.Refused) as refused:
        backup.import_(found, copy)
    assert type(refused.value) is backup.Refused
    assert refused.value.verified == copy.path and copy.path.exists()
    assert tree(tmp_path / "a") == before and watch.writes == []


def test_an_incomplete_import_names_the_copy_checked(home, tmp_path, watch, monkeypatch):
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    copy = backup.safety_copy(backup.plan_import(found))
    real = config.write_import_file

    def full(target, data, folder=None):
        if target.path.name == "games.json":
            raise config.WriteRefused(errno.ENOSPC, "No space left on device")
        real(target, data, folder)
    monkeypatch.setattr(config, "write_import_file", full)
    with pytest.raises(backup.Incomplete) as stopped:
        backup.import_(found, copy)
    assert stopped.value.verified == copy.path


def test_the_copy_is_checked_before_the_plan_and_both_are_used(home, tmp_path, watch):
    """A copy damaged and a plan changed: told as CopyUnusable (the copy
    is checked first, nothing told as verified); the plan is used all
    the same, no other copy of it imports."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    plan = backup.plan_import(found)
    copy = backup.safety_copy(plan)
    other = backup.safety_copy(plan)
    os.truncate(copy.path, 10)
    plan.presets = ()
    before = tree(tmp_path / "a")
    with pytest.raises(backup.CopyUnusable) as unusable:
        backup.import_(found, copy)
    assert unusable.value.path == copy.path and unusable.value.verified is None
    with pytest.raises(backup.Refused, match="used already") as refused:
        backup.import_(found, other)
    assert refused.value.verified == other.path
    with pytest.raises(backup.Refused, match="used already"):
        backup.safety_copy(plan)
    assert tree(tmp_path / "a") == before and watch.writes == []


def test_the_folders_made_for_safety_copies_are_made_durable(home, tmp_path, monkeypatch):
    """Each folder made (the log folder and the folder above it too) is
    fsync()ed in the folder it is in, the outer one first."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    plan = backup.plan_import(found)
    top = session_log.LOG_DIR
    assert not top.parent.exists()
    real, synced = os.fsync, []

    def fsync(fd):
        synced.append(_fd_path(fd))
        return real(fd)
    with monkeypatch.context() as m:
        m.setattr(os, "fsync", fsync)
        copy = backup.safety_copy(plan)
    order = [os.path.realpath(p) for p in (tmp_path, top.parent, top, copy.path.parent)]
    assert all(p in synced for p in order)
    assert [synced.index(p) for p in order] == sorted(synced.index(p) for p in order)
    assert stat.S_IMODE(os.lstat(top).st_mode) == 0o700


@pytest.mark.parametrize("failing", ["above-state", "above-log", "above-safety-folder"])
def test_a_folder_not_made_durable_refuses_the_copy(home, tmp_path, watch, monkeypatch,
                                                    failing):
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    plan = backup.plan_import(found)
    top = session_log.LOG_DIR
    broken = os.path.realpath({"above-state": tmp_path, "above-log": top.parent,
                               "above-safety-folder": top}[failing])
    real = os.fsync

    def fsync(fd):
        if _fd_path(fd) == broken:
            raise OSError(errno.EIO, "test: not made durable")
        return real(fd)
    here = tree(tmp_path / "a")
    with monkeypatch.context() as m:
        m.setattr(os, "fsync", fsync)
        with pytest.raises(backup.CopyFailed) as failed:
            backup.safety_copy(plan)
    assert failed.value.made is None and failed.value.verified is None
    assert _copies_in(top / backup.SAFETY_FOLDER) == []
    assert tree(tmp_path / "a") == here and watch.writes == []


@pytest.mark.parametrize("swap", ["not-empty", "open", "symlink", "theirs"])
def test_a_folder_put_in_place_of_the_one_made_is_left_alone(home, tmp_path, watch,
                                                             monkeypatch, umask, swap):
    """Between mkdir() and opening it: never chmod()ed, never written in."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    top, elsewhere = session_log.LOG_DIR, tmp_path / "elsewhere"
    top.mkdir(parents=True)
    folder = top / backup.SAFETY_FOLDER
    plan = backup.plan_import(found)
    umask(0o277)                        # the one made: 0500, so changed if it were it
    real_mkdir = os.mkdir

    def mkdir(path, mode=0o777, *, dir_fd=None):
        real_mkdir(path, mode, dir_fd=dir_fd)
        if dir_fd is None or path != backup.SAFETY_FOLDER:
            return
        os.rename(folder, top / "made")                # the one made, put aside
        if swap == "symlink":
            real_mkdir(elsewhere)
            os.symlink(elsewhere, folder)
            return
        real_mkdir(folder)
        os.chmod(folder, {"open": 0o750, "theirs": 0o500}.get(swap, 0o700))
        if swap == "not-empty":
            os.close(os.open(folder / "theirs", os.O_WRONLY | os.O_CREAT, 0o600))
    here = tree(tmp_path / "a")
    with monkeypatch.context() as m:
        m.setattr(os, "mkdir", mkdir)
        if swap == "theirs":
            _theirs(m, folder)
        with pytest.raises(backup.CopyFailed) as failed:
            backup.safety_copy(plan)
    umask(0o022)
    assert failed.value.made is None
    if swap == "symlink":
        assert folder.is_symlink() and os.listdir(elsewhere) == []
    else:
        assert stat.S_IMODE(os.lstat(folder).st_mode) == {
            "open": 0o750, "theirs": 0o500}.get(swap, 0o700)
        assert os.listdir(folder) == (["theirs"] if swap == "not-empty" else [])
    assert os.listdir(top / "made") == []
    assert tree(tmp_path / "a") == here and watch.writes == []


def test_a_folder_made_closed_by_the_umask_is_opened_to_its_owner(home, tmp_path, umask):
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    session_log.LOG_DIR.mkdir(parents=True)
    plan = backup.plan_import(found)
    umask(0o277)
    copy = backup.safety_copy(plan)
    umask(0o022)
    assert stat.S_IMODE(os.lstat(copy.path.parent).st_mode) == 0o700
    assert stat.S_IMODE(os.lstat(copy.path).st_mode) == 0o600


@pytest.mark.parametrize("which", ["log", "safety-folder"])
def test_a_folder_of_someone_else_refuses_the_copy(home, tmp_path, watch, monkeypatch, which):
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    top = session_log.LOG_DIR
    folder = top / backup.SAFETY_FOLDER
    folder.mkdir(parents=True)
    os.chmod(folder, 0o700)
    plan = backup.plan_import(found)
    here = tree(tmp_path / "a")
    with monkeypatch.context() as m:
        _theirs(m, top if which == "log" else folder)
        with pytest.raises(backup.CopyFailed, match="not a folder of this user") as failed:
            backup.safety_copy(plan)
    assert failed.value.made is None and os.listdir(folder) == []
    assert stat.S_IMODE(os.lstat(folder).st_mode) == 0o700
    assert tree(tmp_path / "a") == here and watch.writes == []


def test_the_log_folder_swapped_while_opened_refuses_the_copy(home, tmp_path, watch,
                                                              monkeypatch):
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    top = session_log.LOG_DIR
    top.mkdir(parents=True)
    plan = backup.plan_import(found)
    real_open = os.open

    def swapping(path, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is None and str(path) == str(top) and not (top.parent / "old").exists():
            os.rename(top, top.parent / "old")
            os.mkdir(top, 0o700)
        return real_open(path, flags, mode, dir_fd=dir_fd)
    with monkeypatch.context() as m:
        m.setattr(os, "open", swapping)
        with pytest.raises(backup.CopyFailed, match="changed while it was opened"):
            backup.safety_copy(plan)
    assert os.listdir(top) == [] and os.listdir(top.parent / "old") == []
    assert watch.writes == []


@pytest.mark.parametrize("growth", ["endless", "grown"])
def test_reading_a_copy_back_stops_one_byte_past_it(home, tmp_path, watch, monkeypatch,
                                                    growth):
    """Read back at most its size and one byte more, also if it grows (or
    seems to); then refused, the copy published left as it is."""
    monkeypatch.setattr(backup, "_stamp", lambda: "20260101-000000")
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    folder = _safety_folder()
    folder.mkdir(parents=True)
    os.chmod(folder, 0o700)
    path = folder / "before-import-20260101-000000.zip"
    plan = backup.plan_import(found)
    real_fsync, real_read, sizes, read = os.fsync, os.read, [], []

    def fsync(fd):
        if growth == "grown" and _fd_path(fd) == os.path.realpath(folder):
            sizes.append(os.path.getsize(path))
            with open(path, "ab") as f:
                f.write(b"x" * (1 << 20))
        return real_fsync(fd)

    def counted(fd, n):
        data = real_read(fd, n)
        if _fd_path(fd) == os.path.realpath(path):
            read.append(len(data))
        return data
    with monkeypatch.context() as m:
        m.setattr(os, "fsync", fsync)
        if growth == "endless":
            asked = _endless(m, path)
        else:
            m.setattr(os, "read", counted)
        with pytest.raises(backup.CopyFailed, match="is larger than what was written") as failed:
            backup.safety_copy(plan)
    assert failed.value.made == path
    if growth == "endless":
        assert sum(asked) == os.path.getsize(path) + 1
        assert path.read_bytes()[:2] == b"PK"           # as written, left
    else:
        assert sum(read) == sizes[0] + 1
        assert os.path.getsize(path) == sizes[0] + (1 << 20)
    assert watch.writes == []


def test_checking_a_copy_again_stops_one_byte_past_it(home, tmp_path, watch, monkeypatch):
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    copy = backup.safety_copy(backup.plan_import(found))
    kept = copy.path.read_bytes()
    before = tree(tmp_path / "a")
    with monkeypatch.context() as m:
        asked = _endless(m, copy.path)
        with pytest.raises(backup.CopyUnusable, match="is larger than what was published"):
            backup.import_(found, copy)
    assert sum(asked) == len(kept) + 1
    assert copy.path.read_bytes() == kept
    assert tree(tmp_path / "a") == before and watch.writes == []


@pytest.mark.parametrize("change", ["folder-open", "folder-swapped", "folder-symlink",
                                    "log-swapped", "file-open", "folder-theirs",
                                    "log-theirs", "file-theirs"])
def test_a_copy_whose_folders_or_file_changed_is_unusable(home, tmp_path, watch,
                                                          monkeypatch, change):
    """Checked again before the import: the same folders, ours, the one of
    the copies and the copy private; nothing changed by checking, the
    copy left where it is, nothing imported."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    copy = backup.safety_copy(backup.plan_import(found))
    folder, top = copy.path.parent, copy.path.parent.parent
    kept, where = copy.path.read_bytes(), copy.path
    # folder-symlink: opened with O_DIRECTORY | O_NOFOLLOW, a symlink is
    # refused by Linux with ENOTDIR
    why = {"folder-open": "private folder", "folder-swapped": "isn't the folder it was made in",
           "folder-symlink": "can't be used: [Errno 20] Not a directory",
           "log-swapped": "isn't the folder it was made in", "file-open": "private file",
           "folder-theirs": "not a folder of this user",
           "log-theirs": "not a folder of this user", "file-theirs": "private file"}
    if change == "folder-open":
        os.chmod(folder, 0o750)
    elif change in ("folder-swapped", "folder-symlink"):
        where = folder.with_name("old") / copy.path.name
        os.rename(folder, folder.with_name("old"))
        if change == "folder-swapped":
            os.mkdir(folder, 0o700)
        else:
            os.symlink(folder.with_name("old"), folder)
    elif change == "log-swapped":
        where = top.with_name("old") / folder.name / copy.path.name
        os.rename(top, top.with_name("old"))
        os.mkdir(top, 0o700)
    elif change == "file-open":
        os.chmod(copy.path, 0o644)
    before = tree(tmp_path / "a")
    with monkeypatch.context() as m:
        if change.endswith("-theirs"):
            _theirs(m, {"folder": folder, "log": top, "file": copy.path}[change[:-7]])
        assert why[change], f"no message part expected for {change}"
        with pytest.raises(backup.CopyUnusable, match=re.escape(why[change])) as unusable:
            backup.import_(found, copy)
    assert unusable.value.path == copy.path and unusable.value.verified is None
    assert where.read_bytes() == kept
    if change == "folder-open":
        assert stat.S_IMODE(os.lstat(folder).st_mode) == 0o750
    if change == "file-open":
        assert stat.S_IMODE(os.lstat(copy.path).st_mode) == 0o644
    assert tree(tmp_path / "a") == before and watch.writes == []


# -- 10.5d.2b2: the archive checked as the bytes object it was made as ----------
def test_the_archive_is_checked_as_the_bytes_made(home, tmp_path, monkeypatch):
    """_safety_archive() gives a bytes object (no view on its buffer), and
    _check_archive() reads that very object (io.BytesIO() is given it,
    no copy of it made here). Tells nothing of the memory used."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    plan = backup.plan_import(found)
    real_make, real_check, real_bytes_io = (backup._safety_archive, backup._check_archive,
                                            backup.io.BytesIO)
    made, checked, given = [], [], []

    def make(*args):
        archive, manifest = real_make(*args)
        made.append(archive)
        return archive, manifest

    def check(archive, manifest):
        checked.append(archive)
        return real_check(archive, manifest)

    class Seen(real_bytes_io):
        def __init__(self, *args):
            given.extend(args)
            super().__init__(*args)
    with monkeypatch.context() as m:
        m.setattr(backup, "_safety_archive", make)
        m.setattr(backup, "_check_archive", check)
        m.setattr(backup.io, "BytesIO", Seen)
        copy = backup.safety_copy(plan)
    [archive] = made
    assert type(archive) is bytes
    assert len(checked) == 1 and checked[0] is archive
    assert any(value is archive for value in given)
    assert copy.path.read_bytes() == archive


# -- 10.5f: slot_counts.json of older versions; folders and slot names joined --
LEGACY = "settings/slot_counts.json"
LEGACY_HERE = b'{"0EB7:0020": 3}'


@pytest.mark.parametrize("data", [json.dumps({"0EB7:0020": 5}), "{not json", "5",
                                  "[" * 65 + "]" * 65],
                         ids=["usable", "damaged", "other-kind", "too-deep"])
def test_slot_counts_of_an_older_export_is_skipped(home, tmp_path, watch, caplog, data):
    """F2: an older export with it is still imported, whatever it holds;
    the entry is skipped (as a file unknown here, said so in the log), the
    file here neither read nor written nor put in the safety copy."""
    path = export_with(tmp_path / "in.zip", {LEGACY: data})
    with caplog.at_level("INFO", logger="understeer.backup"):
        found = backup.read(path)
    assert "slot_counts.json" not in found["settings"]
    assert found["settings"] == GOOD_SETTINGS
    assert f"Import: skipping {LEGACY}" in caplog.messages
    this_computer()
    legacy = config.CONFIG_DIR / LEGACY
    legacy.write_bytes(LEGACY_HERE)
    plan = backup.plan_import(found)
    copy = backup.safety_copy(plan)
    restore, _readme, entries = _copied(copy)
    assert "files/" + LEGACY not in entries
    assert LEGACY not in [e["relative"] for e in restore["files"]]
    backup.import_(found, copy)
    assert legacy.read_bytes() == LEGACY_HERE
    assert "slot_counts.json" not in [p.name for p in watch.writes]
    assert [p.name for p in watch.writes] == WRITE_ORDER
    assert config.load_slot_names("0EB7:0020") == {1: "A"}


def test_slot_counts_here_is_not_exported(home, tmp_path):
    """F2: no longer in an export, the file here left as it is."""
    config.set_setting("language", "de")
    config.save_slot_name("0EB7:0020", 1, "A")
    legacy = config.CONFIG_DIR / LEGACY
    legacy.write_bytes(LEGACY_HERE)
    backup.export(tmp_path / "out.zip")
    with zipfile.ZipFile(tmp_path / "out.zip") as z:
        names = z.namelist()
    assert LEGACY not in names
    assert {"settings/app.json", "settings/slot_names.json"} <= set(names)
    assert legacy.read_bytes() == LEGACY_HERE


@pytest.mark.parametrize("how,match", [
    ("encrypted", "is encrypted"), ("packed", "is packed in a way not read here"),
    ("too-large", "is too large")])
def test_slot_counts_of_an_older_export_gets_every_check_of_an_entry(
        home, tmp_path, watch, unpacked, monkeypatch, how, match):
    """F2: skipped, but checked as every entry is before anything is
    unpacked: encrypted, packed otherwise or too large refuses the export."""
    path = export_with(tmp_path / "in.zip", {LEGACY: "{}" if how != "too-large"
                                             else "{" + " " * 100 + "}"})
    if how == "encrypted":
        patch_entry(path, LEGACY, flags=0x1)
    elif how == "packed":
        patch_entry(path, LEGACY, method=zipfile.ZIP_BZIP2)
    else:
        with zipfile.ZipFile(path) as z:
            others = [i.file_size for i in z.infolist() if i.filename != LEGACY]
        assert max(others) < 102
        monkeypatch.setattr(backup, "MAX_FILE", max(others))
    refused_unchanged(path, tmp_path, watch, f"^{re.escape(LEGACY)} {match}$")
    assert unpacked == []


def test_slot_counts_twice_in_an_older_export_is_skipped_twice(home, tmp_path, caplog):
    """F2: as any entry skipped, not refused as in it twice."""
    path = export_with(tmp_path / "in.zip", {LEGACY: "{}"})
    with pytest.warns(UserWarning, match="Duplicate name"):
        with zipfile.ZipFile(path, "a") as z:
            z.writestr(LEGACY, "{not json")
    with caplog.at_level("INFO", logger="understeer.backup"):
        found = backup.read(path)
    assert found["settings"] == GOOD_SETTINGS
    assert caplog.messages.count(f"Import: skipping {LEGACY}") == 2


def _folders_merged(tmp_path, here, there):
    """app.json here as here (no key: not there), the export's as there;
    imported: (what app.json holds then, the folders config reads)."""
    this_computer()
    app = config.CONFIG_DIR / "settings" / "app.json"
    app.write_text(json.dumps({"layout": "compact", **here}))
    found = full_backup(tmp_path / "in.zip", {**GOOD_SETTINGS, "app.json": {
        "language": "de", "update_check": True, **there}})
    imported(found)
    return json.loads(app.read_text()), config._kept_folders()


def test_the_preset_folders_kept_are_joined(home, tmp_path, watch):
    """F3.1: the folders here as they are and in their order, then the
    export's not here yet in its order; one config takes for the same
    (case ignored) not again; nothing renamed; this computer's settings
    kept as ever, the others taken over."""
    here = ["Zeta", "Alpha", 5]
    there = ["alpha", "New", 5, "", "Zeta ", "new", {"x": 1}, "Beta"]
    app, folders = _folders_merged(tmp_path, {"preset_folders": here,
                                              "update_check": False},
                                   {"preset_folders": there})
    assert app["preset_folders"] == ["Zeta", "Alpha", 5, "New", "", {"x": 1}, "Beta"]
    assert folders == ["Zeta", "Alpha", "New", "Beta"]
    assert app["update_check"] is False and app["language"] == "de"
    assert app["layout"] == "compact"


@pytest.mark.parametrize("here,there,result", [
    ({"preset_folders": ["A"]}, {"preset_folders": None}, ["A"]),
    ({"preset_folders": ["A"]}, {"preset_folders": "B"}, ["A"]),
    ({"preset_folders": ["A"]}, {}, ["A"]),
    ({}, {"preset_folders": ["B", "b"]}, ["B", "b"]),
    ({"preset_folders": "A"}, {"preset_folders": ["B"]}, ["B"]),
], ids=["none-there", "no-list-there", "not-there", "none-here", "no-list-here"])
def test_only_lists_of_preset_folders_are_joined(home, tmp_path, watch, here, there,
                                                result):
    """F3.1: no list here: the export's value as ever (also its own
    doubles); no list in the export: the folders here stay."""
    app, _folders = _folders_merged(tmp_path, here, there)
    assert app["preset_folders"] == result


def _slot_names_merged(tmp_path, here, there):
    this_computer()
    names = config.CONFIG_DIR / "settings" / "slot_names.json"
    names.write_text(json.dumps(here))
    before = names.read_bytes()
    found = full_backup(tmp_path / "in.zip", {**GOOD_SETTINGS, "slot_names.json": there})
    copy = backup.safety_copy(backup.plan_import(found))
    assert _copied(copy)[2]["files/settings/slot_names.json"] == before
    backup.import_(found, copy)
    return json.loads(names.read_text())


def test_slot_names_are_joined_by_model_and_slot(home, tmp_path, watch):
    """F3.2: models and slots not in the export stay; the same slot of the
    same model takes the export's name; new models and slots are added.
    The safety copy holds slot_names.json as it was."""
    merged = _slot_names_merged(
        tmp_path,
        {"M1": {"1": "A", "2": "B"}, "M2": {"1": "X"}},
        {"M1": {"2": "B2", "3": "C"}, "M3": {"1": "Z"}})
    assert merged == {"M1": {"1": "A", "2": "B2", "3": "C"}, "M2": {"1": "X"},
                      "M3": {"1": "Z"}}
    assert config.load_slot_names("M1") == {1: "A", 2: "B2", 3: "C"}
    assert config.load_slot_names("M2") == {1: "X"}


@pytest.mark.parametrize("here,there,result", [
    ({"M1": {"1": "A"}}, {"M1": None}, {"M1": {"1": "A"}}),
    ({"M1": {"1": "A"}}, {"M1": ["B"]}, {"M1": {"1": "A"}}),
    ({"M1": "A"}, {"M1": {"1": "B"}}, {"M1": {"1": "B"}}),
    ({"M1": {"1": "A", "2": "B"}}, {"M1": {"1": ""}}, {"M1": {"1": "", "2": "B"}}),
], ids=["none-there", "no-mapping-there", "no-mapping-here", "empty-name-there"])
def test_only_mappings_of_slot_names_are_joined(home, tmp_path, watch, here, there,
                                               result):
    """F3.2: no mapping here: the export's value as ever; none in the
    export: the names here stay; the same slot takes the export's value
    as it is (an empty name, which config reads as none, too)."""
    assert _slot_names_merged(tmp_path, here, there) == result


# -- 10.5f.3: slot names only as text; axes with their role before hidden -----
@pytest.mark.parametrize("here,there,result", [
    ({"M1": {"1": "A"}}, {"M1": {"1": None, "2": 5, "3": ["x"], "4": "D"}},
     {"M1": {"1": "A", "4": "D"}}),
    ({}, {"M9": {"1": None, "2": "B"}, "M8": {"1": 5}},
     {"M9": {"2": "B"}, "M8": {}}),
    ({"M1": {"1": 5, "2": ["y"]}}, {"M1": {"1": "A"}}, {"M1": {"1": "A", "2": ["y"]}}),
    ({"M1": {"1": "A", "x": 7}, "M2": {"1": "B"}}, {"M1": {"2": "C"}},
     {"M1": {"1": "A", "x": 7, "2": "C"}, "M2": {"1": "B"}}),
    ({"M1": {"1": "A", "2": "B"}}, {"M1": {}}, {"M1": {"1": "A", "2": "B"}}),
    ({"M1": {"1": "A"}}, {"M1": {"1": ""}}, {"M1": {"1": ""}}),
], ids=["not-text-ignored", "not-text-of-a-new-model", "text-over-unusable-here",
        "others-kept", "empty-mapping", "empty-name"])
def test_only_names_of_slots_are_taken(home, tmp_path, watch, here, there, result):
    """10.5f.3 K1: only text taken, also of a model new here ("" too, the
    name removed as config reads it); anything else of the export left
    out, never in place of a name here; what the import isn't about kept
    as it is."""
    assert _slot_names_merged(tmp_path, here, there) == result


HIDDEN = "before_hidden"


def _axes_merged(tmp_path, here, there):
    """axes.json here as here (None: missing), the export's as there;
    imported, the safety copy holding axes.json as it was: (what axes.json
    holds then, config.read_axis_roles() of it)."""
    this_computer()
    axes = config.CONFIG_DIR / "settings" / "axes.json"
    if here is None:
        axes.unlink()
    else:
        axes.write_text(json.dumps(here))
    found = full_backup(tmp_path / "in.zip", {**GOOD_SETTINGS, "axes.json": there})
    copy = backup.safety_copy(backup.plan_import(found))
    restore, _readme, entries = _copied(copy)
    if here is None:
        assert "files/settings/axes.json" not in entries
        assert [e["state"] for e in restore["files"]
                if e["relative"] == "settings/axes.json"] == ["missing"]
    else:
        assert entries["files/settings/axes.json"] == json.dumps(here).encode()
    backup.import_(found, copy)
    return json.loads(axes.read_text()), config.read_axis_roles()[:2]


AXES_CASES = {
    # 5: an axis not in the export keeps its state, its role before too
    "not-imported-kept": (
        {"A": "hidden", "B": "brake", HIDDEN: {"A": "throttle"}},
        {"B": "clutch"},
        {"A": "hidden", "B": "clutch", HIDDEN: {"A": "throttle"}}),
    # 2: hidden in the export: its role before from the export
    "hidden-takes-its-role-before": (
        {"A": "hidden", HIDDEN: {"A": "throttle"}},
        {"A": "hidden", HIDDEN: {"A": "brake"}},
        {"A": "hidden", HIDDEN: {"A": "brake"}}),
    "hidden-new-here": (
        None, {"A": "hidden", HIDDEN: {"A": "brake"}},
        {"A": "hidden", HIDDEN: {"A": "brake"}}),
    # 3, S2: none in the export (no entry, ""): the one here removed
    "hidden-no-entry": (
        {"A": "hidden", "C": "hidden", HIDDEN: {"A": "throttle", "C": "brake"}},
        {"A": "hidden", HIDDEN: {"C": "brake"}},
        {"A": "hidden", "C": "hidden", HIDDEN: {"C": "brake"}}),
    "hidden-empty-entry": (
        {"A": "hidden", "C": "hidden", HIDDEN: {"A": "throttle", "C": "brake"}},
        {"A": "hidden", HIDDEN: {"A": ""}},
        {"A": "hidden", "C": "hidden", HIDDEN: {"C": "brake"}}),
    # S1, S6: no BEFORE_HIDDEN_KEY in the export: none; left empty: removed
    "hidden-no-container": (
        {"A": "hidden", HIDDEN: {"A": "throttle"}},
        {"A": "hidden"},
        {"A": "hidden"}),
    # S1: a BEFORE_HIDDEN_KEY that isn't a mapping: kept for a hidden axis,
    # not for one shown
    "unusable-container": (
        {"A": "hidden", "V": "hidden", HIDDEN: {"A": "throttle", "V": "gas"}},
        {"A": "hidden", "V": "brake", HIDDEN: "x"},
        {"A": "hidden", "V": "brake", HIDDEN: {"A": "throttle"}}),
    "unusable-container-list": (
        {"A": "hidden", HIDDEN: {"A": "throttle"}},
        {"A": "hidden", HIDDEN: ["A", "brake"]},
        {"A": "hidden", HIDDEN: {"A": "throttle"}}),
    # S2: an entry that isn't text: kept
    "unusable-entry": (
        {"A": "hidden", "B": "hidden", HIDDEN: {"A": "throttle", "B": "gas"}},
        {"A": "hidden", "B": "hidden", HIDDEN: {"A": 5, "B": None}},
        {"A": "hidden", "B": "hidden", HIDDEN: {"A": "throttle", "B": "gas"}}),
    # 4: shown in the export: the role before here removed, the export's
    # (contradicting) left out
    "shown-contradicting": (
        {"A": "hidden", HIDDEN: {"A": "throttle"}},
        {"A": "brake", HIDDEN: {"A": "clutch"}},
        {"A": "brake"}),
    # S4: "" is an axis shown without a role
    "empty-role": (
        {"A": "hidden", "B": "gas", HIDDEN: {"A": "throttle"}},
        {"A": ""},
        {"A": "", "B": "gas"}),
    # 6: roles before of axes the export gives no (usable) role: left out
    "isolated-entries": (
        {"A": "gas"},
        {"B": "brake", "Y": 5, HIDDEN: {"X": "throttle", "Y": "clutch", "B": "gas"}},
        {"A": "gas", "B": "brake"}),
    # S3: a role that isn't text: nothing of it taken, also with none here
    "unusable-role": (
        {"A": "brake", "J": ["old"], "H": "hidden", HIDDEN: {"H": "gas"}},
        {"A": ["x"], "J": 5, "N": 7, "H": None},
        {"A": "brake", "J": ["old"], "H": "hidden", HIDDEN: {"H": "gas"}}),
    # S5: one that isn't a mapping here: replaced only if a role before is
    # to be kept
    "unusable-here-needed": (
        {"A": "brake", HIDDEN: "junk"},
        {"A": "hidden", HIDDEN: {"A": "gas"}},
        {"A": "hidden", HIDDEN: {"A": "gas"}}),
    "unusable-here-not-needed": (
        {"A": "hidden", HIDDEN: "junk"},
        {"A": "clutch", "B": "hidden"},
        {"A": "clutch", "B": "hidden", HIDDEN: "junk"}),
    # S6: an empty one not changed stays
    "empty-here-unchanged": (
        {"A": "brake", HIDDEN: {}},
        {"B": "gas"},
        {"A": "brake", "B": "gas", HIDDEN: {}}),
    # S7: BEFORE_HIDDEN_KEY never an axis, whatever it holds
    "reserved-key-text": (
        {"A": "hidden", HIDDEN: {"A": "gas"}},
        {HIDDEN: "brake"},
        {"A": "hidden", HIDDEN: {"A": "gas"}}),
    "reserved-key-hidden": (
        {"A": "hidden", HIDDEN: {"A": "gas"}},
        {HIDDEN: "hidden"},
        {"A": "hidden", HIDDEN: {"A": "gas"}}),
    "reserved-key-as-axis": (
        {"A": "hidden", HIDDEN: {"A": "gas"}},
        {"A": "hidden", HIDDEN: {HIDDEN: "brake", "A": "clutch"}},
        {"A": "hidden", HIDDEN: {"A": "clutch"}}),
    # Rule 7: nothing here the import isn't about is cleaned up
    "others-left-as-they-are": (
        {"A": "hidden", "Z": ["junk"], "Q": "brake",
         HIDDEN: {"A": "gas", "Z": 5, "Q": "clutch", "W": ""}},
        {"B": "brake"},
        {"A": "hidden", "Z": ["junk"], "Q": "brake", "B": "brake",
         HIDDEN: {"A": "gas", "Z": 5, "Q": "clutch", "W": ""}}),
    # No role kept to one axis: the same role twice, as ever
    "same-role-twice": (
        {"A": "throttle"},
        {"B": "throttle"},
        {"A": "throttle", "B": "throttle"}),
}


@pytest.mark.parametrize("case", AXES_CASES)
def test_an_axis_comes_with_its_role_before_it_was_hidden(home, tmp_path, watch, case):
    """10.5f.3 K2: an axis the export gives a role (text) takes it, and
    with it what the export says of its role before it was hidden; what
    can't be read as such changes nothing here; everything else of here
    stays. The safety copy holds axes.json as it was."""
    here, there, result = AXES_CASES[case]
    merged, (roles, before) = _axes_merged(tmp_path, here, there)
    assert merged == result
    assert roles == {k: v for k, v in result.items() if isinstance(v, str)}
    kept = result.get(HIDDEN)
    assert before == ({k: v for k, v in kept.items() if isinstance(v, str) and v}
                      if isinstance(kept, dict) else {})
    assert watch.told == []


@pytest.mark.parametrize("there,kept", [
    ({"A": "hidden", HIDDEN: {}}, False),
    ({"A": "hidden", HIDDEN: {"A": ""}}, False),
    ({"A": "hidden"}, False),
    ({"A": "hidden", HIDDEN: {"A": 1}}, True),
    ({"A": "hidden", HIDDEN: {"A": None}}, True),
    ({"A": "hidden", HIDDEN: 0}, True),
    ({"A": "hidden", HIDDEN: None}, True),
], ids=["no-entry", "empty-entry", "no-container", "entry-number", "entry-null",
        "container-number", "container-null"])
def test_missing_and_empty_and_unusable_roles_before_differ(home, tmp_path, watch,
                                                            there, kept):
    """10.5f.3 S1, S2: for a hidden axis of the export, no role before
    (no entry, "", no BEFORE_HIDDEN_KEY) removes the one here; one that
    can't be read (not text, BEFORE_HIDDEN_KEY not a mapping) keeps it."""
    here = {"A": "hidden", HIDDEN: {"A": "throttle"}}
    merged, (_roles, before) = _axes_merged(tmp_path, here, there)
    assert before == ({"A": "throttle"} if kept else {})
    assert merged == (here if kept else {"A": "hidden"})


# -- 10.5f.4: the order an import writes in ------------------------------------
def test_every_settings_file_has_its_place_app_json_last():
    assert sorted(backup.SETTINGS_WRITE_ORDER) == sorted(backup.SETTINGS)
    assert backup.SETTINGS_WRITE_ORDER[-1] == "app.json"
    assert backup.SETTINGS_WRITE_ORDER.index("games.json") > \
        backup.SETTINGS_WRITE_ORDER.index("axes.json")


ORDERED = {
    backup.MANIFEST: json.dumps({"format": 1}),
    "presets/A.json": json.dumps({"name": "A", "values": {"FF": 1}}),
    "presets/B.json": json.dumps({"name": "B", "values": {"FF": 2}}),
    "covers/a.png": b"a",
    "covers/b.png": b"b",
    **{"settings/" + n: json.dumps(d) for n, d in GOOD_SETTINGS.items()},
}


def _export_in_order(path, names):
    """read() of an export of these entries of ORDERED, in this order."""
    with zipfile.ZipFile(path, "w") as z:
        for name in names:
            z.writestr(name, ORDERED[name])
    return backup.read(path)


@pytest.mark.parametrize("names,expected", [
    ([backup.MANIFEST, "presets/A.json", "presets/B.json", "settings/app.json",
      "settings/axes.json", "settings/games.json", "settings/slot_names.json",
      "covers/a.png", "covers/b.png"],
     ["a.png", "b.png", "A.json", "B.json", *SETTINGS_ORDER]),
    (["covers/b.png", "covers/a.png", "settings/slot_names.json",
      "settings/games.json", "settings/axes.json", "settings/app.json",
      "presets/B.json", "presets/A.json", backup.MANIFEST],
     ["b.png", "a.png", "B.json", "A.json", *SETTINGS_ORDER]),
    (["settings/games.json", "covers/b.png", "settings/app.json", "presets/B.json",
      backup.MANIFEST, "settings/slot_names.json", "covers/a.png", "presets/A.json",
      "settings/axes.json"],
     ["b.png", "a.png", "B.json", "A.json", *SETTINGS_ORDER]),
], ids=["as-exported", "reversed", "mixed"])
def test_the_write_order_is_fixed_whatever_the_order_in_the_export(
        home, tmp_path, watch, names, expected):
    """Pictures, then presets (each in the order of the export), then the
    settings files in their fixed order, app.json last: never as the
    entries of the export come."""
    found = _export_in_order(tmp_path / "in.zip", names)
    assert list(found["settings"]) == [n.split("/")[1] for n in names
                                       if n.startswith("settings/")]
    imported(found)
    assert [p.name for p in watch.writes] == expected
    assert config.read_preset(config.CONFIG_DIR / "B.json")[1] == {"FF": 2}
    assert (config.CONFIG_DIR / "covers" / "b.png").read_bytes() == b"b"
    assert config.get_setting("language") == "de"
    assert watch.told == []


@pytest.mark.parametrize("names,expected", [
    (["settings/app.json", "covers/a.png", backup.MANIFEST], ["a.png", "app.json"]),
    ([backup.MANIFEST, "settings/games.json", "presets/A.json",
      "settings/slot_names.json"], ["A.json", "slot_names.json", "games.json"]),
    ([backup.MANIFEST, "settings/app.json", "settings/axes.json"],
     ["axes.json", "app.json"]),
], ids=["no-presets", "no-pictures", "settings-only"])
def test_what_an_export_doesnt_hold_is_skipped_in_the_order(
        home, tmp_path, watch, names, expected):
    imported(_export_in_order(tmp_path / "in.zip", names))
    assert [p.name for p in watch.writes] == expected


@pytest.mark.parametrize("names,first", [
    ([backup.MANIFEST, "settings/games.json", "presets/A.json"], "A.json"),
    ([backup.MANIFEST, "settings/app.json", "settings/axes.json"], "axes.json"),
], ids=["a-preset-first", "a-settings-file-first"])
def test_the_first_write_refused_is_refused_whatever_comes_first(
        home, tmp_path, watch, monkeypatch, names, first):
    """Refused, nothing changed, whichever file comes first in the order
    (no picture, no preset in the export); nothing tried after it."""
    found = _export_in_order(tmp_path / "in.zip", names)
    this_computer()
    before = tree(tmp_path / "a")
    plan = backup.plan_import(found)
    copy = backup.safety_copy(plan)
    tried = []

    def refused(target, data, folder=None):
        tried.append(target.path.name)
        raise config.WriteRefused(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(config, "write_import_file", refused)
    with pytest.raises(backup.Refused, match="No space left on device") as stopped:
        backup.import_(found, copy)
    assert not isinstance(stopped.value, backup.Incomplete)
    assert stopped.value.verified == copy.path
    assert tried == [first]
    assert tree(tmp_path / "a") == before and watch.writes == []


def test_a_safety_copy_holds_pictures_written_over_and_notes_new_files(
        home, tmp_path, watch, monkeypatch):
    """A picture there is written over first (and stays so when the import
    stops later); the copy holds it as it was; a picture or preset new
    here is noted missing in the copy and written; app.json, not written,
    is as it was and as copied."""
    with zipfile.ZipFile(tmp_path / "in.zip", "w") as z:
        z.writestr(backup.MANIFEST, json.dumps({"format": 1}))
        z.writestr("presets/Ok.json", json.dumps({"name": "Ok", "values": {"FF": 5}}))
        z.writestr("presets/New.json", json.dumps({"name": "New", "values": {}}))
        z.writestr("covers/pic.png", b"png")
        z.writestr("covers/new.png", b"new")
        z.writestr("settings/games.json", json.dumps(GOOD_SETTINGS["games.json"]))
        z.writestr("settings/app.json", json.dumps({"language": "de"}))
    found = backup.read(tmp_path / "in.zip")
    this_computer()
    cfg = config.CONFIG_DIR
    app_before = (cfg / "settings" / "app.json").read_bytes()
    copy = backup.safety_copy(backup.plan_import(found))
    restore, _readme, entries = _copied(copy)
    assert {e["relative"]: e["state"] for e in restore["files"]} == {
        "covers/pic.png": "file", "covers/new.png": "missing", "Ok.json": "file",
        "New.json": "missing", "settings/games.json": "file", "settings/app.json": "file"}
    assert entries["files/covers/pic.png"] == b"old"
    assert entries["files/settings/app.json"] == app_before
    assert "files/covers/new.png" not in entries and "files/New.json" not in entries
    noted = config.write_import_file

    def no_room_for_app_json(target, data, folder=None):
        if target.path.name == "app.json":
            raise OSError(errno.ENOSPC, "No space left on device")
        noted(target, data, folder)
    monkeypatch.setattr(config, "write_import_file", no_room_for_app_json)
    with pytest.raises(backup.Incomplete, match="No space left on device"):
        backup.import_(found, copy)
    assert [p.name for p in watch.writes] == ["pic.png", "new.png", "Ok.json",
                                              "New.json", "games.json"]
    assert (cfg / "covers" / "pic.png").read_bytes() == b"png"
    assert (cfg / "covers" / "new.png").read_bytes() == b"new"
    assert (cfg / "New.json").is_file()
    assert (cfg / "settings" / "app.json").read_bytes() == app_before


# -- 10.5i.2: the temporary copy told by its descriptor, open until the end -----
class _OwnTemp:
    """The temporary file of our own (made by os.open() with O_CREAT, its
    name starting with prefix) watched through os.open(), os.close(),
    os.stat(), os.link() and os.unlink(), each wrapping what is there
    when made. events: (what, open) for each os.stat() ("stat"),
    os.link() ("link") and os.unlink() ("unlink") of its name and each
    os.close() ("close") of its descriptor; open: whether that was still
    open then (not closed, fstat() of it the file made). lives: each
    descriptor os.open() gave, one entry for each time its number is
    given ({"fd", "path", "made": (device, inode) as opened, "closed":
    times closed}); live: {number: entry} of those still open; problems:
    what doesn't fit (_closing())."""

    def __init__(self, monkeypatch, prefix):
        self.prefix, self.events = prefix, []
        self.lives, self.live, self.problems = [], {}, []
        self.name = self.fd = self.made = None
        self.closed = False
        self._real = {n: getattr(os, n) for n in ("open", "close", "stat", "link", "unlink",
                                                  "fstat")}
        for n in ("open", "close", "stat", "link", "unlink"):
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

    def _link(self, src, dst, **kwargs):
        self._note("link", src)
        return self._real["link"](src, dst, **kwargs)

    def _unlink(self, path, **kwargs):
        self._note("unlink", path)
        return self._real["unlink"](path, **kwargs)


def _safety_ready(tmp_path):
    """(found, its plan, the folder for safety copies, made 0700)."""
    found = full_backup(tmp_path / "in.zip")
    this_computer()
    folder = _safety_folder()
    folder.mkdir(parents=True)
    os.chmod(folder, 0o700)
    return found, backup.plan_import(found), folder


def test_the_temporary_copy_stays_open_until_the_copy_is_checked(home, tmp_path, watch,
                                                                 monkeypatch):
    """Its descriptor open while its name is checked as ours, linked to the
    copy's name, deleted and the copy read back; closed once after that,
    every descriptor once."""
    found, plan, folder = _safety_ready(tmp_path)
    real_check = backup._check_published
    with monkeypatch.context() as m:
        temp = _OwnTemp(m, ".understeer-safety-")

        def check(*args):
            temp.events.append(("check", temp.is_open()))
            return real_check(*args)
        m.setattr(backup, "_check_published", check)
        copy = backup.safety_copy(plan)
    assert temp.events == [("stat", True), ("link", True), ("stat", True), ("unlink", True),
                           ("check", True), ("close", True)]
    assert temp.closed_once()
    assert os.listdir(folder) == [copy.path.name]
    backup.import_(found, copy)                     # the copy as made is used


@pytest.mark.parametrize("when", ["before-the-check", "at-the-link"])
def test_a_file_put_in_place_of_the_temporary_copy_is_left_alone(home, tmp_path, watch,
                                                                 monkeypatch, caplog, when):
    """Someone else's under the name of our temporary file (right before
    the last check, or right before linking it fails): not published,
    not deleted; ours told by its descriptor, open all along; no import
    begun."""
    found, plan, folder = _safety_ready(tmp_path)
    real_open, real_unlink, real_close = os.open, os.unlink, os.close
    real_fsync, calls = os.fsync, []

    def theirs():
        for name in os.listdir(folder):
            if name.startswith(".understeer-safety-"):
                real_unlink(folder / name)
                fd = real_open(folder / name,
                               os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                os.write(fd, b"someone else's")
                real_close(fd)

    def fsync(fd):
        calls.append(fd)
        if when == "before-the-check" and len(calls) == 1:     # the temporary file
            theirs()
        return real_fsync(fd)

    def link(*_args, **_kwargs):
        theirs()
        raise OSError(errno.EIO, "test: not linked")
    here = tree(tmp_path / "a")
    with monkeypatch.context() as m:
        m.setattr(os, "fsync", fsync)
        if when == "at-the-link":
            m.setattr(os, "link", link)
        temp = _OwnTemp(m, ".understeer-safety-")
        with caplog.at_level("WARNING", logger="understeer.config"):
            with pytest.raises(backup.CopyFailed) as failed:
                backup.safety_copy(plan)
    if when == "before-the-check":
        assert "temporary file was replaced" in str(failed.value)
        assert temp.events == [("stat", True), ("stat", True), ("close", True)]
    else:
        assert temp.events == [("stat", True), ("link", True), ("stat", True),
                               ("close", True)]
    assert temp.closed_once()
    assert failed.value.made is None and failed.value.verified is None
    [name] = os.listdir(folder)
    assert name.startswith(".understeer-safety-")
    assert (folder / name).read_bytes() == b"someone else's"
    assert any(m.startswith("Not deleted") for m in caplog.messages)
    assert tree(tmp_path / "a") == here and watch.writes == []
    with pytest.raises(backup.Refused, match="no safety copy made"):
        backup.import_(found, None)
    assert tree(tmp_path / "a") == here and watch.writes == []


@pytest.mark.parametrize("which", ["temporary", "folder"])
def test_a_close_failing_once_the_copy_is_checked_names_it(home, tmp_path, watch,
                                                           monkeypatch, which):
    """Closing the temporary file or the folder fails (closed even so) once
    the copy was published and checked: CopyFailed naming the copy, which
    stays; closing never tried again; nothing imported."""
    _found, plan, folder = _safety_ready(tmp_path)
    temp = _OwnTemp(monkeypatch, ".understeer-safety-")
    real_close, failed = os.close, []

    def close(fd):
        real_close(fd)
        if not failed and ((which == "temporary" and fd == temp.fd)
                           or (which == "folder" and temp.closed and fd != temp.fd)):
            failed.append(fd)
            raise OSError(errno.EIO, "test: closing failed")
    here = tree(tmp_path / "a")
    monkeypatch.setattr(os, "close", close)
    with pytest.raises(backup.CopyFailed) as failed_copy:
        backup.safety_copy(plan)
    assert len(failed) == 1 and temp.closed_once()
    [name] = _copies_in(folder)
    assert os.listdir(folder) == [name]
    assert failed_copy.value.made == folder / name and failed_copy.value.verified is None
    assert "test: closing failed" in str(failed_copy.value)
    assert tree(tmp_path / "a") == here and watch.writes == []


def test_a_close_failing_after_a_copy_failed_doesnt_hide_why(home, tmp_path, watch,
                                                             monkeypatch, caplog):
    """The temporary file's fsync() fails, then closing it and the folder
    too (closed even so): CopyFailed telling that fsync(), each closing
    error logged, never tried again; nothing published, ours deleted."""
    _found, plan, folder = _safety_ready(tmp_path)
    failed = []

    def fsync(_fd):
        failed.append("fsync")
        raise OSError(errno.EIO, "test: not made durable")
    here = tree(tmp_path / "a")
    with monkeypatch.context() as m:
        m.setattr(os, "fsync", fsync)
        temp = _OwnTemp(m, ".understeer-safety-")
        real_close = os.close

        def close(fd):
            real_close(fd)
            if failed:
                failed.append(fd)
                raise OSError(errno.EIO, "test: closing failed")
        m.setattr(os, "close", close)
        with caplog.at_level("WARNING", logger="understeer.config"):
            with pytest.raises(backup.CopyFailed) as failed_copy:
                backup.safety_copy(plan)
    assert "test: not made durable" in str(failed_copy.value)
    assert failed_copy.value.made is None
    assert len(failed) == 3 and temp.closed_once()              # temporary file, folder
    assert temp.events == [("stat", True), ("unlink", True), ("close", True)]
    assert sum(m.startswith("Could not close") for m in caplog.messages) == 2
    assert os.listdir(folder) == []
    assert tree(tmp_path / "a") == here and watch.writes == []
