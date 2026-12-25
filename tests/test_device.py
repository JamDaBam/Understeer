import _posixsubprocess
import ast
import copy
import dataclasses
import errno
import gc
import grp
import inspect
import os
import pathlib
import pickle
import pwd
import re
import stat
import subprocess
from types import SimpleNamespace
from unittest import mock

import pytest

from understeer import device

ROOT = pathlib.Path(__file__).resolve().parent.parent
_REAL_RUN_PRIVILEGED = device.run_privileged

# Below Popen, the ways Python can still start a program
_LOW_LEVEL_STARTS = ("execv", "execve", "execvp", "execvpe", "execl", "execle",
                     "execlp", "execlpe", "spawnv", "spawnve", "spawnvp",
                     "spawnvpe", "spawnl", "spawnle", "spawnlp", "spawnlpe",
                     "posix_spawn", "posix_spawnp", "system", "popen")


@pytest.fixture(autouse=True)
def no_programs(monkeypatch):
    """No test here starts a program, whatever program it is: subprocess.run
    and friends all go through Popen."""
    def refuse(args, *a, **kw):
        pytest.fail(f"a test started a program: {args!r}")
    monkeypatch.setattr(subprocess, "Popen", refuse)


@pytest.fixture(autouse=True)
def no_privileged(monkeypatch):
    """Anything run as root fails the test unless the test replaces
    run_privileged() with the privileged fixture."""
    def refuse(script):
        pytest.fail(f"something was run as root: {script!r}")
    monkeypatch.setattr(device, "run_privileged", refuse)


@pytest.fixture(autouse=True)
def no_real_sysfs(monkeypatch, tmp_path):
    """No test looks for tuning folders or rumble in the real sysfs (as
    write_values() does through is_tuning_path()): the globs point to a
    folder below tmp_path that isn't there. The sysfs fixture points them
    to its fake sysfs instead."""
    nowhere = tmp_path / "no-sysfs-here"
    monkeypatch.setattr(device, "SYSFS_GLOB", str(nowhere / "ftec_tuning" / "*"))
    monkeypatch.setattr(device, "RUMBLE_GLOB", str(nowhere / "hid" / "*" / "rumble"))


def _beside(tmp_path, name="0003:0EB7:183B.0001", **attrs):
    """A folder beside the tuning folders (a HID device, as for rumble),
    with attrs as files: no tuning path."""
    d = tmp_path / "hid" / name
    d.mkdir(parents=True)
    for k, v in attrs.items():
        (d / k).write_text(f"{v}\n")
    return d


@pytest.fixture
def sysfs(tmp_path, monkeypatch):
    """Empty fake sysfs; returns a function that adds a device folder."""
    monkeypatch.setattr(device, "SYSFS_GLOB", str(tmp_path / "ftec_tuning" / "*"))
    monkeypatch.setattr(device, "RUMBLE_GLOB", str(tmp_path / "hid" / "*" / "rumble"))

    def make(name, **attrs):
        d = tmp_path / "ftec_tuning" / name
        d.mkdir(parents=True)
        for k, v in attrs.items():
            (d / k).write_text(f"{v}\n")
        return d
    return make


@pytest.fixture
def privileged(monkeypatch):
    """Records privileged calls instead of asking for a password."""
    priv = mock.Mock(return_value=True)
    monkeypatch.setattr(device, "run_privileged", priv)
    return priv


@pytest.fixture
def no_write_access(monkeypatch):
    real_open = open

    def deny(path, mode="r", *args, **kwargs):
        if "w" in mode:
            raise PermissionError(path)
        return real_open(path, mode, *args, **kwargs)
    monkeypatch.setattr("builtins.open", deny)


# -- finding the device -----------------------------------------------------
def test_nothing_connected(sysfs):
    assert device.find_device_path() is None
    assert device.find_rumble_path() is None


def test_prefers_device_with_ff(sysfs, monkeypatch):
    pedals = sysfs("pedals", brF=50)
    wheel = sysfs("wheel", FF=70)
    # pedals listed first, so only the FF check can pick the wheel
    monkeypatch.setattr(device.glob, "glob", lambda p: [str(pedals), str(wheel)])
    assert device.find_device_path() == str(wheel)


def test_takes_device_without_ff(sysfs):
    pedals = sysfs("pedals", brF=50)
    assert device.find_device_path() == str(pedals)


def test_rumble(sysfs, tmp_path):
    r = tmp_path / "hid" / "0003:0EB7:183B.0001" / "rumble"
    r.parent.mkdir(parents=True)
    r.write_text("0")
    assert device.find_rumble_path() == str(r)


@pytest.mark.parametrize("folder, model", [
    ("0003:0EB7:0020.0005", "0EB7:0020"),
    ("0003:0eb7:0020.001A", "0EB7:0020"),       # same model after reconnect
    ("/sys/class/ftec_tuning/0003:0EB7:0006.0002/", "0EB7:0006"),
    ("something-else", "something-else"),
])
def test_model_id(folder, model):
    assert device.model_id(folder) == model


@pytest.mark.parametrize("folder, expected", [
    ("0003:0EB7:0020.0005", (2520, 2530)),      # CSL DD: Auto reads 2530
    ("0003:0EB7:0007.0001", (2520, 2530)),      # Podium DD2
    ("0003:0EB7:0E03.0001", (1080, 1090)),      # CSL Elite
    ("0003:0EB7:0004.0001", (900, None)),       # ClubSport V2.5: no Auto
    ("something-else", (1080, 1090)),           # the driver's default
])
def test_steering_range(folder, expected):
    assert device.steering_range(folder) == expected


# -- reading and writing ----------------------------------------------------
def test_read_int(sysfs):
    d = sysfs("w", FF=" 70 ", BAD="abc")
    assert device.read_int(d / "FF") == 70
    assert device.read_int(d / "BAD") is None
    assert device.read_int(d / "MISSING") is None


def test_write_values(sysfs, tmp_path, privileged):
    """Beside the tuning folders: written directly, in order, once."""
    d = _beside(tmp_path, FF=70, SEN=900)
    assert device.write_values({str(d / "FF"): 55, str(d / "SEN"): 1080.0}) == []
    assert (d / "FF").read_text() == "55"
    assert (d / "SEN").read_text() == "1080"
    privileged.assert_not_called()


def test_missing_attribute_fails(tmp_path, privileged):
    path = str(tmp_path / "nowhere" / "FF")
    assert device.write_values({path: 1}) == [path]
    privileged.assert_not_called()


def test_denied_writes_fail_without_a_password(sysfs, tmp_path,
                                               no_write_access):
    """Without write access nothing is written another way: no password is
    asked for, nothing is run as root (no_privileged) and no program is
    started (no_programs)."""
    d = _beside(tmp_path, FF=70, SEN=900)
    paths = [str(d / "FF"), str(d / "SEN")]
    assert device.write_values({paths[0]: 55, paths[1]: 1080}) == paths
    assert (d / "FF").read_text() == "70\n"
    assert (d / "SEN").read_text() == "900\n"


def test_denied_writes_are_logged(sysfs, tmp_path, no_write_access, caplog):
    d = _beside(tmp_path, FF=70)
    with caplog.at_level("WARNING", logger="understeer.device"):
        device.write_values({str(d / "FF"): 55})
    assert "No write access, not written: FF=55" in caplog.text


@pytest.fixture
def denied_paths(monkeypatch):
    """Paths whose direct write is denied (the others are written as
    usual); counts every direct write."""
    denied, attempts = set(), []
    real_open = open

    def opener(path, mode="r", *args, **kwargs):
        if "w" in mode:
            attempts.append(str(path))
            if str(path) in denied:
                raise PermissionError(path)
        return real_open(path, mode, *args, **kwargs)
    monkeypatch.setattr("builtins.open", opener)
    return denied, attempts


def test_mixed_writes(tmp_path, denied_paths):
    """Written, denied and failed side by side: each path is tried once,
    in order, and the ones not written are returned in that order."""
    denied, attempts = denied_paths
    ok_a, ok_b = str(tmp_path / "FF"), str(tmp_path / "SEN")
    no_access, gone = str(tmp_path / "DPR"), str(tmp_path / "gone" / "SPR")
    for name in ("FF", "SEN", "DPR"):
        (tmp_path / name).write_bytes(b"0")
    attempts.clear()
    denied.add(no_access)
    writes = {no_access: 3, ok_a: 1, gone: 2, ok_b: 4}
    assert device.write_values(writes) == [no_access, gone]
    assert attempts == list(writes)             # once each, no second try
    assert (tmp_path / "FF").read_text() == "1"
    assert (tmp_path / "SEN").read_text() == "4"
    assert (tmp_path / "DPR").read_text() == "0"


def test_failed_list_keeps_the_order(tmp_path, denied_paths):
    denied, attempts = denied_paths
    paths = [str(tmp_path / n) for n in ("A", "B", "C", "D")]
    denied.update({paths[3], paths[1]})
    assert device.write_values(dict.fromkeys(paths, 1)) == [paths[1], paths[3]]
    assert attempts == paths


def test_nothing_to_write(denied_paths):
    assert device.write_values({}) == []
    assert denied_paths[1] == []


def test_direct_writes_are_unchanged(sysfs, tmp_path, denied_paths,
                                     privileged):
    """With write access everything beside the tuning folders is written
    as before: directly, once, without a newline."""
    _denied, attempts = denied_paths
    d = _beside(tmp_path, FF=70, SEN=900)
    writes = {str(d / "FF"): 55, str(d / "SEN"): 1080}
    assert device.write_values(writes) == []
    assert attempts == list(writes)
    assert (d / "FF").read_text() == "55"
    assert (d / "SEN").read_text() == "1080"
    privileged.assert_not_called()


# -- the safety net of these tests -----------------------------------------
@pytest.mark.parametrize("argv", [
    ["pkexec", "/bin/sh", "-c", "true"], ["sudo", "true"], ["su", "-c", "true"],
    ["doas", "true"], ["true"], ["/bin/sh", "-c", "true"], ["git", "describe"],
])
def test_no_program_can_be_started(argv):
    with pytest.raises(pytest.fail.Exception, match="started a program"):
        subprocess.run(argv)
    with pytest.raises(pytest.fail.Exception, match="started a program"):
        subprocess.Popen(argv)


def test_nothing_runs_as_root_unless_replaced():
    with pytest.raises(pytest.fail.Exception, match="run as root"):
        device.run_privileged("true")
    with pytest.raises(pytest.fail.Exception, match="run as root"):
        device.join_group()


def _refuse_low_level_starts(monkeypatch, tmp_path):
    """Besides the Popen guard of no_programs: every lower way to start a
    program fails the test as well, and PATH holds only an empty folder,
    so a program name is found nowhere. PATH alone doesn't guard against
    an absolute path; the refusals do."""
    def refuse(name):
        def start(*args, **kwargs):
            pytest.fail(f"a test started a program ({name}): {args[:2]!r}")
        return start
    for name in _LOW_LEVEL_STARTS:
        if hasattr(os, name):
            monkeypatch.setattr(os, name, refuse(f"os.{name}"))
    monkeypatch.setattr(_posixsubprocess, "fork_exec", refuse("fork_exec"))
    if hasattr(subprocess, "_fork_exec"):
        monkeypatch.setattr(subprocess, "_fork_exec", refuse("fork_exec"))
    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    return empty


def test_the_safety_net_is_not_caught_by_the_code(monkeypatch, tmp_path):
    # run_privileged() catches OSError and CalledProcessError, never the
    # failing test: pkexec is not started. Not even if the Popen guard
    # failed: below it every start is refused, and PATH finds nothing.
    empty = _refuse_low_level_starts(monkeypatch, tmp_path)
    monkeypatch.setattr(device, "run_privileged", _REAL_RUN_PRIVILEGED)
    asked = []
    monkeypatch.setattr(device.shutil, "which",
                        lambda name: asked.append(name) or f"/usr/bin/{name}")
    with pytest.raises(pytest.fail.Exception, match="started a program"):
        device.join_group()
    assert asked == ["pkexec"]
    assert os.environ["PATH"] == str(empty) and list(empty.iterdir()) == []


@pytest.mark.parametrize("name", ["execv", "execve", "posix_spawn", "posix_spawnp"])
def test_low_level_starts_are_refused(monkeypatch, tmp_path, name):
    """The refusals below Popen hold for an absolute path, which PATH
    doesn't guard. The path doesn't exist: had a refusal failed, nothing
    could have started either."""
    _refuse_low_level_starts(monkeypatch, tmp_path)
    program = "/nonexistent-understeer-test/pkexec"
    args = {"execv": (program, [program]),
            "execve": (program, [program], {}),
            "posix_spawn": (program, [program], {}),
            "posix_spawnp": (program, [program], {})}[name]
    with pytest.raises(pytest.fail.Exception, match="started a program"):
        getattr(os, name)(*args)


# -- what may run as root ----------------------------------------------------
def _users_of(name):
    """[(file, function)] of every function in the understeer package that
    names `name`: calls it, passes it on or reads it."""
    found = set()
    for source in sorted((ROOT / "understeer").rglob("*.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for n in ast.walk(node):
                    if (isinstance(n, ast.Name) and n.id == name) or (
                            isinstance(n, ast.Attribute) and n.attr == name):
                        found.add((source.relative_to(ROOT).as_posix(), node.name))
    return sorted(found)


def test_only_joining_the_group_runs_as_root():
    """run_privileged() is the only way to root, joining "games" is the only
    use of it, and only a click starts that: the banner button and the
    button in the preferences."""
    assert _users_of("run_privileged") == [("understeer/device.py", "join_group")]
    assert _users_of("join_group") == [("understeer/ui/window.py", "_join_group")]
    assert _users_of("_join_group") == [("understeer/ui/window.py", "_fix_permissions")]
    assert _users_of("_fix_permissions") == [
        ("understeer/ui/preferences.py", "_build_preferences"),
        ("understeer/ui/window.py", "_on_banner_button")]
    assert _users_of("_on_banner_button") == [("understeer/ui/window.py", "_build_ui")]


def test_programs_are_started_only_where_known():
    """No write to the wheelbase starts a program: the only places that
    use subprocess are joining the group, the version from git and the
    restart after an update."""
    assert _users_of("subprocess") == [
        ("understeer/device.py", "run_privileged"),
        ("understeer/log.py", "version"),
        ("understeer/updates.py", "restart")]


def test_pkexec_and_sudo_only_in_run_privileged():
    word = re.compile(r"\b(pkexec|sudo)\b")
    found = set()
    for source in sorted((ROOT / "understeer").rglob("*.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                where = node.name
            else:
                continue
            for n in ast.walk(node):
                if isinstance(n, ast.Constant) and isinstance(n.value, str) \
                        and word.search(n.value):
                    found.add((source.relative_to(ROOT).as_posix(), where))
        module_level = [n for n in tree.body
                        if not isinstance(n, (ast.FunctionDef, ast.ClassDef))]
        for stmt in module_level:
            for n in ast.walk(stmt):
                if isinstance(n, ast.Constant) and isinstance(n.value, str) \
                        and word.search(n.value):
                    found.add((source.relative_to(ROOT).as_posix(), "<module>"))
    assert found == {("understeer/device.py", "run_privileged")}


@pytest.mark.parametrize("name", [
    "install_udev_rule", "UDEV_RULE", "UDEV_RULE_PATH", "_run_write_batch",
    "_write_privileged", "_batch_script", "_parse_batch", "_Write"])
def test_privileged_writing_is_gone(name):
    assert not hasattr(device, name)


# -- permissions ------------------------------------------------------------
GROUP_WRITABLE = stat.S_IFREG | 0o664
GAMES_GID = 60


@pytest.fixture
def account(monkeypatch):
    """The user racer (uid 1000) and the group games (GAMES_GID), faked;
    set the attributes for the case to test. games False: no such group;
    members: its member list; primary: racer's primary group in passwd;
    session, gid, egid: the groups of this session."""
    a = SimpleNamespace(games=True, members=[], primary=1000, session=[1000],
                        gid=1000, egid=1000)

    def getgrnam(name):
        assert name == "games"
        if not a.games:
            raise KeyError(name)
        return grp.struct_group(("games", "x", GAMES_GID, list(a.members)))
    monkeypatch.setattr(device.grp, "getgrnam", getgrnam)
    monkeypatch.setattr(device.pwd, "getpwuid", lambda uid: pwd.struct_passwd(
        ("racer", "x", 1000, a.primary, "", "/home/racer", "/bin/sh")))
    monkeypatch.setattr(device.os, "getgroups", lambda: list(a.session))
    monkeypatch.setattr(device.os, "getgid", lambda: a.gid)
    monkeypatch.setattr(device.os, "getegid", lambda: a.egid)
    monkeypatch.setattr(device.os, "getuid", lambda: 1000)
    return a


@pytest.mark.parametrize("setup, state", [
    (dict(session=[1000, GAMES_GID]), "session"),       # a group of the session
    (dict(primary=GAMES_GID, gid=GAMES_GID), "session"),  # primary, in effect
    (dict(egid=GAMES_GID), "session"),
    (dict(primary=GAMES_GID), "primary"),       # set as primary, not in effect yet
    (dict(members=["racer"]), "listed"),        # joined, not logged in again
    (dict(members=["someone"]), "none"),
    ({}, "none"),
])
def test_games_membership(account, setup, state):
    vars(account).update(setup)
    assert device.games_membership() == (state, GAMES_GID)


def test_games_membership_without_the_group(account):
    account.games = False
    assert device.games_membership() == ("missing", None)


def test_games_membership_of_an_unknown_user(account, monkeypatch):
    def unknown(uid):
        raise KeyError(uid)
    monkeypatch.setattr(device.pwd, "getpwuid", unknown)
    assert device.games_membership() == ("none", GAMES_GID)


@pytest.fixture
def settings_file(monkeypatch):
    """Mode and group of FF of the fake wheelbase /sys/fake."""
    f = SimpleNamespace(mode=GROUP_WRITABLE, gid=GAMES_GID)
    real_stat = os.stat

    def fake_stat(path, *args, **kwargs):     # only fake our device file
        if str(path).startswith("/sys/fake/"):
            return mock.Mock(st_mode=f.mode, st_gid=f.gid)
        return real_stat(path, *args, **kwargs)
    monkeypatch.setattr(device.os, "stat", fake_stat)
    return f


@pytest.mark.parametrize("setup, expected", [
    ({}, ("join", "games")),
    (dict(members=["racer"]), ("relogin", "games")),
    (dict(primary=GAMES_GID), ("relogin", "games")),
    (dict(session=[1000, GAMES_GID]), ("driver", None)),   # has it, can't write
    (dict(games=False), ("driver", None)),
])
def test_permission_hint(account, settings_file, privileged, setup, expected):
    vars(account).update(setup)
    assert device.permission_hint("/sys/fake") == expected
    privileged.assert_not_called()          # looks only


@pytest.mark.parametrize("mode, gid", [
    (stat.S_IFREG | 0o644, GAMES_GID),      # the group can't write
    (GROUP_WRITABLE, 0),                    # another group: not the driver's rule
    (GROUP_WRITABLE, 1000),
])
def test_permission_hint_when_joining_cannot_help(account, settings_file, mode, gid):
    settings_file.mode, settings_file.gid = mode, gid
    assert device.permission_hint("/sys/fake") == ("driver", None)


def test_permission_hint_missing_file(tmp_path, account):
    assert device.permission_hint(str(tmp_path)) == ("driver", None)


GROUP_READABLE = stat.S_IFCHR | 0o640
INPUT = "/dev/fake-input/"


@pytest.fixture
def input_files(monkeypatch):
    """Fake input devices under /dev/fake-input/: {name: (mode, gid, uid)}
    or {name: an OSError}; any other device there (e.g. one given as None
    in a case below) can't be looked at. Records which ones were looked
    at."""
    f = SimpleNamespace(files={}, looked=[])
    real_stat = os.stat

    def fake_stat(path, *args, **kwargs):     # only fake our device files
        if not str(path).startswith(INPUT):
            return real_stat(path, *args, **kwargs)
        f.looked.append(str(path))
        found = f.files.get(str(path)[len(INPUT):],
                            FileNotFoundError(2, "No such file", str(path)))
        if isinstance(found, OSError):
            raise found
        mode, gid, uid = found
        return mock.Mock(st_mode=mode, st_gid=gid, st_uid=uid)
    monkeypatch.setattr(device.os, "stat", fake_stat)
    return f


READABLE = (GROUP_READABLE, GAMES_GID, 0)        # the group may read it
OTHER_GROUP = (GROUP_READABLE, 1000, 0)          # another group
NOT_FOR_GROUP = (stat.S_IFCHR | 0o600, GAMES_GID, 0)   # the group may not read
ROOT_GROUP = (GROUP_READABLE, 0, 0)
OWN = (stat.S_IFCHR | 0o040, GAMES_GID, 1000)    # the user's own: owner rights count
DENIED = PermissionError(13, "Permission denied")


@pytest.mark.parametrize("setup, files, expected", [
    # every one would be readable after joining
    ({}, dict(a=READABLE), ("join", "games", True)),
    ({}, dict(a=READABLE, b=READABLE), ("join", "games", True)),
    (dict(members=["racer"]), dict(a=READABLE), ("relogin", "games", True)),
    (dict(primary=GAMES_GID), dict(a=READABLE), ("relogin", "games", True)),
    # mixed causes: joining helps for some, not all
    ({}, dict(a=READABLE, b=OTHER_GROUP), ("join", "games", False)),
    ({}, dict(a=READABLE, b=NOT_FOR_GROUP), ("join", "games", False)),
    ({}, dict(a=READABLE, b=DENIED), ("join", "games", False)),
    ({}, dict(a=READABLE, b=OWN), ("join", "games", False)),
    ({}, dict(a=READABLE, b=None), ("join", "games", False)),   # b: can't look
    (dict(members=["racer"]), dict(a=READABLE, b=OTHER_GROUP),
     ("relogin", "games", False)),
    # joining can't help
    ({}, dict(a=OTHER_GROUP), ("none", None, False)),
    ({}, dict(a=NOT_FOR_GROUP, b=ROOT_GROUP), ("none", None, False)),
    ({}, dict(a=OWN), ("none", None, False)),
    ({}, dict(a=DENIED), ("none", None, False)),
    ({}, dict(a=None), ("none", None, False)),               # can't look at it
    (dict(session=[1000, GAMES_GID]), dict(a=READABLE), ("none", None, False)),
    (dict(primary=GAMES_GID, gid=GAMES_GID), dict(a=READABLE), ("none", None, False)),
    (dict(games=False), dict(a=READABLE), ("none", None, False)),
])
def test_input_permission_hint(account, input_files, privileged, setup, files,
                               expected):
    vars(account).update(setup)
    input_files.files.update({n: f for n, f in files.items() if f is not None})
    devnodes = [INPUT + n for n in sorted(files)]
    assert device.input_permission_hint(devnodes) == expected
    # Without the group, or with it in effect already, nothing is looked at
    settled = setup in (dict(session=[1000, GAMES_GID]), dict(games=False),
                        dict(primary=GAMES_GID, gid=GAMES_GID))
    assert input_files.looked == ([] if settled else devnodes)
    privileged.assert_not_called()          # looks only


def test_input_permission_hint_looks_at_each_device(account, input_files):
    input_files.files.update(a=OTHER_GROUP, b=READABLE)
    devnodes = [INPUT + "a", INPUT + "b"]
    assert device.input_permission_hint(devnodes) == ("join", "games", False)
    assert input_files.looked == devnodes


def test_input_permission_hint_without_devices(account, input_files):
    assert device.input_permission_hint([]) == ("none", None, False)
    assert input_files.looked == []


def test_input_permission_hint_only_looks():
    """The devices are only looked at: never opened, changed or joined."""
    for function in (device.input_permission_hint, device._games_could_read):
        source = inspect.getsource(function)
        for word in ("open", "write", "chmod", "chown", "remove", "unlink",
                     "run_privileged", "join_group", "subprocess"):
            assert word not in source, (function.__name__, word)


# -- the udev rule of older versions ---------------------------------------
def test_old_udev_rule_path():
    assert device.OLD_UDEV_RULE_PATH == "/etc/udev/rules.d/99-fanatec-tuner.rules"
    default = inspect.signature(device.old_udev_rule).parameters["path"].default
    assert default == device.OLD_UDEV_RULE_PATH


def test_old_udev_rules_are_three_contents():
    rules = device.OLD_UDEV_RULES
    assert len(rules) == len(set(rules)) == 3
    assert all(r.endswith("\n") and not r.endswith("\n\n") for r in rules)
    assert all(len(r.encode()) <= device._OLD_RULE_LIMIT for r in rules)


@pytest.mark.parametrize("index", range(3))
def test_old_udev_rule_of_understeer(tmp_path, index):
    rule = tmp_path / "99-fanatec-tuner.rules"
    data = device.OLD_UDEV_RULES[index].encode()
    rule.write_bytes(data)
    rule.chmod(0o644)
    assert device.old_udev_rule(str(rule)) == "understeer"
    assert rule.read_bytes() == data                    # left as it is
    assert stat.S_IMODE(rule.stat().st_mode) == 0o644


def test_no_old_udev_rule(tmp_path):
    assert device.old_udev_rule(str(tmp_path / "99-fanatec-tuner.rules")) is None
    assert device.old_udev_rule(str(tmp_path / "gone" / "x.rules")) is None


@pytest.mark.parametrize("change", [
    lambda r: r.replace("chmod 666", "chmod 664"),      # changed by hand
    lambda r: r.replace("0644", "0666"),
    lambda r: r.rstrip("\n"),                          # last newline gone
    lambda r: r + "\n",                                # a line more
    lambda r: r + 'SUBSYSTEM=="usb", MODE="0666"\n',
    lambda r: "# my own rule\n" + r,
    lambda r: r.replace("\n", "\r\n"),
    lambda r: r.upper(),
    lambda r: "",
])
def test_changed_or_foreign_rule_is_other(tmp_path, change):
    rule = tmp_path / "99-fanatec-tuner.rules"
    for known in device.OLD_UDEV_RULES:
        if change(known) == known:
            continue
        rule.write_bytes(change(known).encode())
        assert device.old_udev_rule(str(rule)) == "other"


def test_old_udev_rule_too_long(tmp_path):
    rule = tmp_path / "99-fanatec-tuner.rules"
    rule.write_bytes(device.OLD_UDEV_RULES[2].encode()
                     + b"#" * device._OLD_RULE_LIMIT)
    assert device.old_udev_rule(str(rule)) == "other"


def test_old_udev_rule_not_utf8(tmp_path):
    rule = tmp_path / "99-fanatec-tuner.rules"
    rule.write_bytes(b"\xff\xfe" + device.OLD_UDEV_RULES[0].encode())
    assert device.old_udev_rule(str(rule)) == "other"


def test_old_udev_rule_links_are_not_followed(tmp_path):
    """A link can't be checked without following it: unknown, not other."""
    real = tmp_path / "real.rules"
    real.write_bytes(device.OLD_UDEV_RULES[2].encode())
    (tmp_path / "link.rules").symlink_to(real)
    (tmp_path / "dangling.rules").symlink_to(tmp_path / "nowhere")
    assert device.old_udev_rule(str(tmp_path / "link.rules")) == "unknown"
    assert device.old_udev_rule(str(tmp_path / "dangling.rules")) == "unknown"
    assert not (tmp_path / "nowhere").exists()


def test_old_udev_rule_not_a_plain_file(tmp_path):
    (tmp_path / "folder.rules").mkdir()
    os.mkfifo(tmp_path / "fifo.rules")      # opened without blocking, not read
    assert device.old_udev_rule(str(tmp_path / "folder.rules")) == "unknown"
    assert device.old_udev_rule(str(tmp_path / "fifo.rules")) == "unknown"


def test_old_udev_rule_path_cannot_be_looked_at(tmp_path):
    """A path whose folder is a file isn't "no such file": unknown."""
    (tmp_path / "file").write_text("x")
    assert device.old_udev_rule(str(tmp_path / "file" / "x.rules")) == "unknown"


def test_old_udev_rule_states():
    """Missing, of Understeer, clearly other, and can't be checked are four
    different answers, and the source tells each one apart."""
    source = inspect.getsource(device.old_udev_rule)
    for answer in ("return None", '"understeer"', '"other"', '"unknown"'):
        assert answer in source, answer


def test_old_udev_rule_unreadable(tmp_path, monkeypatch):
    rule = tmp_path / "99-fanatec-tuner.rules"
    rule.write_bytes(device.OLD_UDEV_RULES[2].encode())
    real_open = os.open

    def deny(path, *args, **kwargs):
        if str(path) == str(rule):
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, *args, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(device.os, "open", deny)
        assert device.old_udev_rule(str(rule)) == "unknown"


def test_old_udev_rule_read_error_closes_the_file(tmp_path, monkeypatch):
    rule = tmp_path / "99-fanatec-tuner.rules"
    rule.write_bytes(device.OLD_UDEV_RULES[2].encode())
    closed = []
    real_close = os.close

    def fail(fd, n):
        raise OSError(5, "Input/output error")

    def close(fd):
        closed.append(fd)
        real_close(fd)
    with monkeypatch.context() as m:
        m.setattr(device.os, "read", fail)
        m.setattr(device.os, "close", close)
        assert device.old_udev_rule(str(rule)) == "unknown"
    assert len(closed) == 1


def test_old_udev_rule_is_only_read():
    """Opened read-only, never written, moved or removed."""
    source = inspect.getsource(device.old_udev_rule)
    for word in ("O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC", "remove", "unlink",
                 "rename", "replace", "chmod", "chown", "write", "run_privileged"):
        assert word not in source, word
    assert "O_RDONLY" in source and "O_NOFOLLOW" in source


# -- joining the group ------------------------------------------------------
def test_join_group(privileged):
    user = pwd.getpwuid(os.getuid()).pw_name
    assert device.join_group()
    privileged.assert_called_once_with(f"usermod -aG games {user}")


def test_join_group_refused(privileged):
    privileged.return_value = False
    assert not device.join_group()
    privileged.assert_called_once()


def test_wheel_info(sysfs, tmp_path):
    d = sysfs("0003:0EB7:0020.0005", FF=50)
    hid = tmp_path / "hid-device"
    hid.mkdir()
    (d / "device").symlink_to(hid)
    assert device.wheel_info(str(d)) == {           # older driver
        "base": "CSL DD", "base_firmware": None, "rim_id": None,
        "rim_firmware": None}
    (hid / "fw_version").write_text("1234\n")
    (hid / "rim_id").write_text("0\n")             # no wheel reported yet
    (hid / "fw_version_rim").write_text("7\n")
    info = device.wheel_info(str(d))
    assert (info["base_firmware"], info["rim_id"], info["rim_firmware"]) == (1234, None, None)
    (hid / "rim_id").write_text("10\n")
    info = device.wheel_info(str(d))
    assert (info["rim_id"], info["rim_firmware"]) == (10, 7)
    assert device.RIMS[info["rim_id"]] == "ClubSport Steering Wheel Formula V2"


def test_wheel_info_unknown_base(sysfs):
    assert device.wheel_info(str(sysfs("0003:0EB7:0999.0001")))["base"] is None
    assert device.wheel_info(str(sysfs("odd-name")))["base"] is None


# -- Standard / Advanced tuning menu ----------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("1\n", 1), ("6\n", 6), ("auto\n", 0), ("auto", 0), ("", None), ("x\n", None)])
def test_read_slot(tmp_path, text, expected):
    """The driver writes the number of the slot, or "auto" for the Auto
    setup of the wheelbase."""
    path = tmp_path / "SLOT"
    path.write_text(text)
    assert device.read_slot(str(path)) == expected


def test_read_slot_missing(tmp_path):
    assert device.read_slot(str(tmp_path / "SLOT")) is None


@pytest.mark.parametrize("text, expected", [
    ("1\n", True), ("0\n", False), ("1", True),
    ("2\n", None), ("advanced\n", None), ("", None)])
def test_read_advanced_mode(tmp_path, text, expected):
    """The driver writes 1 or 0; anything else is not a mode."""
    path = tmp_path / "advanced_mode"
    path.write_text(text)
    assert device.read_advanced_mode(str(path)) is expected


def test_read_advanced_mode_missing(tmp_path):
    assert device.read_advanced_mode(str(tmp_path / "advanced_mode")) is None


@pytest.fixture
def mode_file(sysfs):
    """advanced_mode of a wheelbase in Advanced mode, next to its settings."""
    return sysfs("0003:0EB7:0020.0005", advanced_mode=1, FF=70, SEN=900, SLOT=2
                 ) / "advanced_mode"


def _refuse_writes(monkeypatch):
    """From now on fails the test on any attempt to write: open() for
    writing, os.open() with a write flag, os.write(), write_values() and
    write_tuning(). Refuses, so nothing is passed on."""
    def refuse(what):
        raise AssertionError(f"a write was tried: {what!r}")
    real_open, real_os_open = open, os.open

    def opener(path, mode="r", *args, **kwargs):
        if any(c in mode for c in "wax+"):
            refuse(path)
        return real_open(path, mode, *args, **kwargs)

    def os_opener(path, flags, *args, **kwargs):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
            refuse(path)
        return real_os_open(path, flags, *args, **kwargs)
    monkeypatch.setattr("builtins.open", opener)
    monkeypatch.setattr(os, "open", os_opener)
    monkeypatch.setattr(os, "write", lambda fd, data: refuse(fd))
    monkeypatch.setattr(device, "write_values", lambda writes: refuse(writes))
    monkeypatch.setattr(device, "write_tuning",
                        lambda permit, values: refuse(values))


def test_mode_is_read_when_attached(mode_file):
    mode = device.TuningMode()
    assert mode.path is None and mode.advanced is None and mode.poll() is None
    mode.attach(str(mode_file))
    assert mode.advanced is True
    assert mode.poll() is None          # nothing happened since


def test_tuning_mode_has_no_way_to_write():
    """Switching the menu is ModeChange's: no switch(), no retries, no
    state of a switch of its own."""
    mode = device.TuningMode()
    for name in ("switch", "switching", "busy", "SWITCHED", "FAILED",
                 "_wanted", "_deadline", "_retry_at", "_settled_at",
                 "_clock"):
        assert not hasattr(mode, name), name
    for name in ("MODE_SWITCH_SECONDS", "MODE_RETRY_SECONDS"):
        assert not hasattr(device, name), name
    assert device.MODE_SETTLE_SECONDS == 2.5        # the app's pause only
    with pytest.raises(TypeError):
        device.TuningMode(lambda: 0.0)              # no clock to wait with


def test_tuning_mode_source_writes_nothing():
    """Its code calls nothing but the reading of the mode."""
    tree = ast.parse(inspect.getsource(device.TuningMode))
    called = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            called.add(f.attr if isinstance(f, ast.Attribute)
                       else getattr(f, "id", None))
    assert called == {"read_mode_strict"}


def test_tuning_mode_never_writes(mode_file, tmp_path, monkeypatch):
    """Attached, read again, changed, unreadable, gone, attached anew:
    never a write of any kind; every other byte as it was."""
    folder = mode_file.parent
    texts = ("0\n", "2\n", "1\n")
    ready = []
    for i, text in enumerate(texts):
        p = tmp_path / f"mode-{i}"
        p.write_text(text)
        ready.append(p)
    others = {p.name: p.read_bytes() for p in folder.iterdir()
              if p.name != "advanced_mode"}
    _refuse_writes(monkeypatch)
    mode = device.TuningMode()
    mode.attach(str(mode_file))
    assert mode.poll() is None
    for p, (event, advanced) in zip(ready, (("changed", False), (None, False),
                                            ("changed", True))):
        os.replace(p, mode_file)        # the driver shows another mode
        assert mode.poll() == event and mode.advanced is advanced
        assert mode.poll() is None
    mode_file.unlink()                  # gone: the last mode stays
    assert mode.poll() is None and mode.advanced is True
    mode.attach(str(folder / "missing"))
    assert mode.advanced is None and mode.poll() is None
    mode.attach(None)
    assert mode.poll() is None and mode.advanced is None
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == others


def test_mode_changed_on_the_wheelbase(mode_file):
    mode = device.TuningMode()
    mode.attach(str(mode_file))
    mode_file.write_text("0\n")
    assert mode.poll() == mode.CHANGED and mode.advanced is False
    assert mode.poll() is None
    mode_file.write_text("1\n")
    assert mode.poll() == mode.CHANGED and mode.advanced is True


def test_mode_read_for_the_first_time_is_no_change(mode_file):
    mode_file.write_text("\n")          # nothing to read yet
    mode = device.TuningMode()
    mode.attach(str(mode_file))
    assert mode.advanced is None
    mode_file.write_text("1\n")
    assert mode.poll() is None and mode.advanced is True


def test_mode_file_missing(tmp_path, privileged):
    """An older driver, or the wheelbase unplugged meanwhile: nothing to
    read, nothing made, nothing run."""
    mode = device.TuningMode()
    mode.attach(str(tmp_path / "advanced_mode"))
    assert mode.advanced is None and mode.poll() is None
    assert not (tmp_path / "advanced_mode").exists()
    mode.attach(None)
    assert mode.poll() is None
    privileged.assert_not_called()


def test_mode_file_gone_keeps_last_mode(mode_file):
    mode = device.TuningMode()
    mode.attach(str(mode_file))
    mode_file.unlink()
    assert mode.poll() is None and mode.advanced is True
    assert mode.current is None


@pytest.mark.parametrize("text, advanced", [("0\n", False), ("1\n", True)])
def test_first_strict_mode_after_invalid_observation(mode_file, text, advanced):
    mode_file.write_text("auto\n")
    mode = device.TuningMode()
    mode.attach(str(mode_file))
    assert mode.current is None and mode.advanced is None
    mode_file.write_text(text)
    assert mode.poll() is None and mode.current is advanced
    assert mode.advanced is advanced


@pytest.mark.parametrize("error", [errno.EIO, errno.EACCES, errno.ENOENT])
@pytest.mark.parametrize("restored, event", [(True, None), (False, "changed")])
def test_mode_observation_recovers_after_open_failure(mode_file, monkeypatch,
                                                      error, restored, event):
    path = str(mode_file)
    mode = device.TuningMode()
    replacement = mode_file.with_name("restored-mode")
    replacement.write_text("1\n" if restored else "0\n")
    _refuse_writes(monkeypatch)
    mode.attach(path)
    assert mode.current is True
    open_read_only = os.open

    def fail_mode(name, flags, *args, **kwargs):
        if name == path and not flags & (os.O_WRONLY | os.O_RDWR):
            raise OSError(error, "synthetic mode read failure", path)
        return open_read_only(name, flags, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(os, "open", fail_mode)
        for _ in range(2):
            assert mode.poll() is None and mode.current is None
            assert mode.advanced is True

    os.replace(replacement, mode_file)       # the fake driver recovers
    assert mode.poll() == event and mode.current is restored
    assert mode.advanced is restored and mode.poll() is None


@pytest.mark.parametrize("text", ["auto", "00", "+1", "2", "", "bad"])
def test_invalid_mode_contents_are_not_current(mode_file, text):
    mode = device.TuningMode()
    mode.attach(str(mode_file))
    mode_file.write_text(text)
    assert mode.poll() is None and mode.current is None and mode.advanced is True


def test_same_mode_path_for_another_identity_starts_without_a_hold(mode_file):
    mode = device.TuningMode()
    path = str(mode_file)
    mode.attach(path, identity="first wheelbase")
    assert mode.current is True
    mode_file.write_text("auto\n")
    mode.attach(path, identity="replacement wheelbase")
    assert mode.path == path and mode.current is None and mode.advanced is None
    mode_file.write_text("0\n")
    assert mode.poll() is None and mode.current is False and mode.advanced is False


def test_mode_file_read_only(mode_file, no_write_access):
    """Without write access it is followed as before: it only reads, no
    password is asked for (no_privileged)."""
    mode = device.TuningMode()
    mode.attach(str(mode_file))
    assert mode.advanced is True and mode.poll() is None
    assert mode_file.read_text() == "1\n"


def test_attach_again_reads_the_new_file(mode_file, tmp_path):
    """A wheelbase plugged in again gets a new folder: its mode is read
    anew, which is no change."""
    mode = device.TuningMode()
    mode.attach(str(mode_file))
    other = tmp_path / "advanced_mode"
    other.write_text("0\n")
    mode.attach(str(other))
    assert mode.advanced is False and mode.poll() is None
    other.write_text("1\n")
    assert mode.poll() == mode.CHANGED


def test_slots_in_menu():
    """Standard has Auto and Custom (auto and 1), Advanced the slots; Auto
    first in either, in Advanced only for a model shown to take it."""
    assert device.slots_in_menu(False, 5) == [0, 1]
    assert device.slots_in_menu(False, 5, True) == [0, 1]
    assert device.slots_in_menu(True, 5) == [1, 2, 3, 4, 5]
    assert device.slots_in_menu(True, 5, auto=True) == [0, 1, 2, 3, 4, 5]
    assert device.slots_in_menu(None, 6) == [1, 2, 3, 4, 5, 6]   # no mode file


def test_slot_auto_is_never_written_directly(sysfs, denied_paths, caplog):
    """Switching the slot, Auto too, is SlotChange's: refused unopened."""
    _denied, attempts = denied_paths
    d = sysfs("0003:0EB7:0020.0005", SLOT=2)
    path = str(d / "SLOT")
    with caplog.at_level("WARNING", logger="understeer.device"):
        assert device.write_values({path: "auto"}) == [path]
    assert (d / "SLOT").read_text() == "2\n"
    assert attempts == []
    assert "a tuning path is written under a permit only" in caplog.text


# -- telling whether tuning settings may be written --------------------------
BASE = "0003:0EB7:0020.0005"


@pytest.fixture
def no_center_opened(monkeypatch):
    """Fails the test as soon as anything opens a file named CENTER, in
    whatever way it is named: the spy refuses, it opens nothing then."""
    real_open, real_os_open = open, os.open

    def refuse_center(path):
        if isinstance(path, int):
            return
        path = os.fsdecode(path)
        names = {os.path.basename(path), os.path.basename(os.path.normpath(path)),
                 os.path.basename(os.path.realpath(path))}
        if device.CENTER in names:
            raise AssertionError(f"CENTER opened: {path}")

    def opener(path, *args, **kwargs):
        refuse_center(path)
        return real_open(path, *args, **kwargs)

    def os_opener(path, *args, **kwargs):
        refuse_center(path)
        return real_os_open(path, *args, **kwargs)
    monkeypatch.setattr("builtins.open", opener)
    monkeypatch.setattr(os, "open", os_opener)


def _tuning(sysfs, tmp_path, name=BASE, center=True, wheel_id=False,
            rim_id=True, **attrs):
    """A tuning folder linked to its HID folder (as the driver makes it),
    with CENTER unless center is False and rim_id in the HID folder unless
    rim_id is False."""
    d = sysfs(name, **attrs)
    hid = tmp_path / "hid-devices" / name
    hid.mkdir(parents=True)
    (d / "device").symlink_to(hid)
    if center:
        (d / device.CENTER).write_bytes(b"0\n")
    if rim_id:
        (hid / "rim_id").write_text("0\n")
    if wheel_id:
        (hid / "wheel_id").write_text("0x0a\n")
    return d, hid


def _contents(folder):
    """Every entry below folder: kind and bytes, links not followed."""
    out = {}
    for p in sorted(pathlib.Path(folder).rglob("*")):
        if p.is_symlink():
            out[str(p)] = ("link", os.readlink(p))
        elif p.is_file():
            out[str(p)] = ("file", p.read_bytes())
        else:
            out[str(p)] = ("other", None)
    return out


@pytest.mark.parametrize("attrs", [{}, {"SLOT": "auto", "FF": 50}])
def test_slot_interface_ok(sysfs, tmp_path, no_center_opened, attrs):
    """CENTER as a plain file and no wheel_id: the interface of 0.3.0,
    told from metadata only; nothing is changed."""
    d, _hid = _tuning(sysfs, tmp_path, **attrs)
    before = _contents(tmp_path)
    assert device.slot_interface(str(d)) == device.INTERFACE_OK
    assert _contents(tmp_path) == before


@pytest.mark.parametrize("attrs", [{}, {"SLOT": 1}, {"SLOT": "auto", "FF": 50}])
def test_slot_interface_without_center(sysfs, tmp_path, attrs):
    """A tuning folder without CENTER is outdated, whatever else is in it,
    SLOT or not."""
    d, _hid = _tuning(sysfs, tmp_path, center=False, **attrs)
    assert device.slot_interface(str(d)) == device.INTERFACE_OUTDATED


def test_slot_interface_without_center_and_hid_folder(sysfs):
    assert device.slot_interface(str(sysfs(BASE))) == device.INTERFACE_OUTDATED


def test_slot_interface_center_and_wheel_id(sysfs, tmp_path, no_center_opened):
    d, _hid = _tuning(sysfs, tmp_path, wheel_id=True)
    assert device.slot_interface(str(d)) == device.INTERFACE_CONFLICT


@pytest.mark.parametrize("kind", ["folder", "link to a file", "dangling link",
                                  "link to a folder", "fifo"])
def test_slot_interface_center_not_a_plain_file(sysfs, tmp_path, no_center_opened,
                                                kind):
    d, _hid = _tuning(sysfs, tmp_path, center=False)
    center = d / device.CENTER
    target = tmp_path / "elsewhere"
    if kind == "folder":
        center.mkdir()
    elif kind == "link to a file":
        target.write_bytes(b"0\n")
        center.symlink_to(target)
    elif kind == "dangling link":
        center.symlink_to(target)
    elif kind == "link to a folder":
        target.mkdir()
        center.symlink_to(target)
    else:
        os.mkfifo(center)
    before = _contents(tmp_path)
    assert device.slot_interface(str(d)) == device.INTERFACE_CONFLICT
    assert _contents(tmp_path) == before


@pytest.mark.parametrize("setup", ["none", "empty", "missing", "a file",
                                   "no HID link", "HID link to a file",
                                   "dangling HID link"])
def test_slot_interface_unknown(sysfs, tmp_path, no_center_opened, setup):
    """No folder, or one that can't be told: never INTERFACE_OK."""
    if setup == "none":
        assert device.slot_interface(None) == device.INTERFACE_UNKNOWN
        return
    if setup == "empty":
        assert device.slot_interface("") == device.INTERFACE_UNKNOWN
        return
    if setup == "missing":
        path = tmp_path / "ftec_tuning" / BASE
    elif setup == "a file":
        path = tmp_path / "ftec_tuning"
        path.mkdir()
        path = path / BASE
        path.write_text("x")
    else:
        path = sysfs(BASE)
        (path / device.CENTER).write_bytes(b"0\n")
        if setup == "HID link to a file":
            (tmp_path / "hid-file").write_text("x")
            (path / "device").symlink_to(tmp_path / "hid-file")
        elif setup == "dangling HID link":
            (path / "device").symlink_to(tmp_path / "gone")
    assert device.slot_interface(str(path)) == device.INTERFACE_UNKNOWN


@pytest.mark.parametrize("failing", ["folder", "CENTER", "HID folder", "wheel_id",
                                     "rim_id"])
def test_slot_interface_metadata_errors(sysfs, tmp_path, monkeypatch,
                                        no_center_opened, failing):
    """A stat that fails other than "not there" can't tell: unknown."""
    d, hid = _tuning(sysfs, tmp_path)
    target = {"folder": str(d), "CENTER": str(d / device.CENTER),
              "HID folder": str(d / "device"),
              "wheel_id": str(d / "device" / "wheel_id"),
              "rim_id": str(d / "device" / "rim_id")}[failing]
    real_stat, real_lstat = os.stat, os.lstat

    def fail_for(real):
        def look(path, *args, **kwargs):
            if os.fspath(path) == target:
                raise PermissionError(13, "Permission denied", target)
            return real(path, *args, **kwargs)
        return look
    with monkeypatch.context() as m:
        m.setattr(os, "stat", fail_for(real_stat))
        m.setattr(os, "lstat", fail_for(real_lstat))
        assert device.slot_interface(str(d)) == device.INTERFACE_UNKNOWN


def test_slot_interface_states_are_four():
    assert len({device.INTERFACE_OK, device.INTERFACE_OUTDATED,
                device.INTERFACE_CONFLICT, device.INTERFACE_UNKNOWN}) == 4


@pytest.mark.parametrize("text, expected", [
    ("auto", (device.SLOT_READY, 0)), ("auto\n", (device.SLOT_READY, 0)),
    ("1", (device.SLOT_READY, 1)), ("5\n", (device.SLOT_READY, 5)),
    (" 2 \n", (device.SLOT_READY, 2)),
    ("-1", (device.SLOT_NOT_READY, None)), ("-1\n", (device.SLOT_NOT_READY, None)),
    ("0", (device.SLOT_INVALID, None)), ("0\n", (device.SLOT_INVALID, None)),
    ("6", (device.SLOT_INVALID, None)), ("15", (device.SLOT_INVALID, None)),
    ("00", (device.SLOT_INVALID, None)), ("03", (device.SLOT_INVALID, None)),
    ("+3", (device.SLOT_INVALID, None)), ("-2", (device.SLOT_INVALID, None)),
    ("3.0", (device.SLOT_INVALID, None)), ("Auto", (device.SLOT_INVALID, None)),
    ("auto 1", (device.SLOT_INVALID, None)), ("1 2", (device.SLOT_INVALID, None)),
    ("x", (device.SLOT_INVALID, None)), ("", (device.SLOT_INVALID, None)),
    ("\n", (device.SLOT_INVALID, None)), ("٣", (device.SLOT_INVALID, None)),
])
def test_parse_slot(text, expected):
    """Ready only for auto and the slots the driver can switch to; -1 is
    the driver not set up yet; 0 and everything else never are."""
    assert device.parse_slot(text, 5) == expected


def test_parse_slot_count():
    assert device.parse_slot("6", 6) == (device.SLOT_READY, 6)
    assert device.parse_slot("7", 6) == (device.SLOT_INVALID, None)
    assert device.parse_slot("1", 0) == (device.SLOT_INVALID, None)


@pytest.mark.parametrize("text, expected", [
    ("\t2\r\n", (device.SLOT_READY, 2)), (" \r\nauto \t", (device.SLOT_READY, 0)),
    ("\r-1\t", (device.SLOT_NOT_READY, None)),
])
def test_parse_slot_spaces_tabs_cr_lf(text, expected):
    """Spaces, tabs, CR and LF around it are taken away."""
    assert device.parse_slot(text, 5) == expected


@pytest.mark.parametrize("text", [
    "\x0b1", "1\x0b", "\x0c2", "2\x0c", "\x003", "3\x00", "auto\x1c",
    "\x1fauto", "-1\x1e", "\x1d-1", "4\x85", "\xa04", "4 ", "\x1b5",
    "auto\x7f",
])
def test_parse_slot_other_control_characters(text):
    """Nothing else is: any other control character or space (str.strip()
    would take some of them away) leaves it invalid, never ready."""
    assert device.parse_slot(text, 5) == (device.SLOT_INVALID, None)


@pytest.mark.parametrize("data, expected", [
    (b"auto\n", (device.SLOT_READY, 0)), (b"3\n", (device.SLOT_READY, 3)),
    (b"-1\n", (device.SLOT_NOT_READY, None)), (b"0\n", (device.SLOT_INVALID, None)),
    (b"\xff\n", (device.SLOT_INVALID, None)), (b"\xc2\xb3", (device.SLOT_INVALID, None)),
    (b"1" * 65, (device.SLOT_INVALID, None)), (b" " * 63 + b"1", (device.SLOT_READY, 1)),
    (b"", (device.SLOT_INVALID, None)),
])
def test_read_slot_strict(tmp_path, data, expected):
    path = tmp_path / "SLOT"
    path.write_bytes(data)
    assert device.read_slot_strict(str(path), 5) == expected
    assert path.read_bytes() == data            # only read


def test_read_slot_strict_missing(tmp_path):
    assert device.read_slot_strict(str(tmp_path / "SLOT"), 5) == (
        device.SLOT_NOT_READY, None)


def test_read_slot_strict_not_a_plain_file(tmp_path):
    (tmp_path / "SLOT").mkdir()
    assert device.read_slot_strict(str(tmp_path / "SLOT"), 5) == (
        device.SLOT_INVALID, None)


def test_read_slot_strict_does_not_follow_a_link(tmp_path):
    (tmp_path / "real").write_text("3\n")
    (tmp_path / "SLOT").symlink_to(tmp_path / "real")
    assert device.read_slot_strict(str(tmp_path / "SLOT"), 5) == (
        device.SLOT_NOT_READY, None)


def test_read_slot_strict_read_error_closes_the_file(tmp_path, monkeypatch):
    path = tmp_path / "SLOT"
    path.write_text("3\n")
    opened, closed = [], []
    real_open, real_close = os.open, os.close

    def opener(*args, **kwargs):
        fd = real_open(*args, **kwargs)
        opened.append(fd)
        return fd

    def closer(fd):
        closed.append(fd)
        return real_close(fd)

    def fail(*args):
        raise OSError(5, "Input/output error")
    with monkeypatch.context() as m:
        m.setattr(os, "open", opener)
        m.setattr(os, "close", closer)
        m.setattr(os, "read", fail)
        assert device.read_slot_strict(str(path), 5) == (device.SLOT_NOT_READY, None)
    assert opened and opened == closed


@pytest.mark.parametrize("data", [b"3\x0b", b"\x0c3", b"auto\x00", b"\x1c2\n",
                                  b"\x1f-1\n"])
def test_read_slot_strict_other_control_characters(tmp_path, data):
    path = tmp_path / "SLOT"
    path.write_bytes(data)
    assert device.read_slot_strict(str(path), 5) == (device.SLOT_INVALID, None)
    assert path.read_bytes() == data


_SLOT_MUST = os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY
_SLOT_NEVER = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


def _slot_open_spy(m, target, seen):
    """Checks the flags of every os.open() of target before the open the
    test had so far (the guards of the fixtures stay): refuses with an
    AssertionError, opening nothing, if the open could follow a link,
    wait on a FIFO, take a terminal or write. Records the flags."""
    real_open = os.open

    def spy(path, flags, *args, **kwargs):
        if os.fsdecode(os.fspath(path)) == str(target):
            seen.append(flags)
            if flags & _SLOT_MUST != _SLOT_MUST or flags & _SLOT_NEVER:
                raise AssertionError(f"SLOT opened with flags {flags:#o}")
        return real_open(path, flags, *args, **kwargs)
    m.setattr(os, "open", spy)


def test_read_slot_strict_open_flags(tmp_path, monkeypatch, no_center_opened):
    """Read-only, O_NOFOLLOW, O_NONBLOCK and O_NOCTTY; nothing else
    changes what a plain SLOT reads as."""
    path = tmp_path / "SLOT"
    path.write_bytes(b"3\n")
    seen = []
    with monkeypatch.context() as m:
        _slot_open_spy(m, path, seen)
        assert device.read_slot_strict(str(path), 5) == (device.SLOT_READY, 3)
    assert len(seen) == 1
    assert path.read_bytes() == b"3\n"


def test_read_slot_strict_fifo(tmp_path, monkeypatch, no_center_opened):
    """A FIFO put there as SLOT: opened without waiting for a writer,
    never read, invalid. The flags are checked before the real open, so
    should O_NONBLOCK (or O_NOFOLLOW, O_NOCTTY) go, the test fails instead
    of hanging."""
    fifo = tmp_path / "SLOT"
    os.mkfifo(fifo)
    seen, reads = [], []
    real_read = os.read

    def read(fd, n):
        reads.append(fd)
        return real_read(fd, n)
    with monkeypatch.context() as m:
        _slot_open_spy(m, fifo, seen)
        m.setattr(os, "read", read)
        assert device.read_slot_strict(str(fifo), 5) == (device.SLOT_INVALID, None)
    assert len(seen) == 1 and reads == []
    assert stat.S_ISFIFO(os.lstat(fifo).st_mode)


@pytest.mark.parametrize("flag", ["O_NOFOLLOW", "O_NONBLOCK", "O_NOCTTY"])
def test_read_slot_strict_fifo_without_a_flag_is_refused(tmp_path, monkeypatch,
                                                         flag):
    """The spy above catches each flag gone before anything is opened: the
    FIFO test can fail on such a change, it can't hang."""
    fifo = tmp_path / "SLOT"
    os.mkfifo(fifo)
    seen = []
    with monkeypatch.context() as m:
        m.setattr(device, "_SLOT_FLAGS", device._SLOT_FLAGS & ~getattr(os, flag))
        _slot_open_spy(m, fifo, seen)
        with pytest.raises(AssertionError, match="SLOT opened with flags"):
            device.read_slot_strict(str(fifo), 5)
    assert len(seen) == 1


def _fake_reads(m, parts):
    """os.read() gives parts in turn, each bytes or an OSError to raise;
    records how much was asked for. Asking once more after the parts, for
    nothing or for less than a part fails the test (AssertionError, which
    read_slot_strict() doesn't take for a read error)."""
    parts, asked = list(parts), []

    def read(fd, n):
        if n <= 0 or not parts:
            raise AssertionError(f"read({n}) not expected")
        asked.append(n)
        part = parts.pop(0)
        if isinstance(part, OSError):
            raise part
        if len(part) > n:
            raise AssertionError(f"read({n}) asked for less than {len(part)}")
        return part
    m.setattr(os, "read", read)
    return asked, parts


def _fd_spies(m):
    opened, closed = [], []
    real_open, real_close = os.open, os.close

    def opener(*args, **kwargs):
        fd = real_open(*args, **kwargs)
        opened.append(fd)
        return fd

    def closer(fd):
        closed.append(fd)
        return real_close(fd)
    m.setattr(os, "open", opener)
    m.setattr(os, "close", closer)
    return opened, closed


@pytest.mark.parametrize("parts, expected", [
    ([b"au", b"to", b"\n", b""], (device.SLOT_READY, 0)),
    ([b"1", b"x", b""], (device.SLOT_INVALID, None)),       # "1" alone is ready
    ([b"1", b"5", b""], (device.SLOT_INVALID, None)),       # 15 is no slot of 5
    ([b"3", b"\x0b", b""], (device.SLOT_INVALID, None)),
    ([b" " * 32, b" " * 31, b"4", b""], (device.SLOT_READY, 4)),  # 64 in all
])
def test_read_slot_strict_reads_to_the_end(tmp_path, monkeypatch, parts, expected):
    """A short read is no end: read on until the end of the file, asking
    each time only for what is left of _SLOT_LIMIT + 1 bytes."""
    path = tmp_path / "SLOT"
    path.write_bytes(b"")
    with monkeypatch.context() as m:
        opened, closed = _fd_spies(m)
        asked, left = _fake_reads(m, parts)
        assert device.read_slot_strict(str(path), 5) == expected
    assert left == []
    assert asked == [device._SLOT_LIMIT + 1 - sum(len(p) for p in parts[:i])
                     for i in range(len(parts))]
    assert len(opened) == 1 and opened == closed


@pytest.mark.parametrize("parts", [
    [b" " * 40, b" " * 25],
    [b"1" * 64, b"1"],
    [b" "] * 65,
])
def test_read_slot_strict_over_the_limit_in_parts(tmp_path, monkeypatch, parts):
    """65 bytes in all are too long, however they come; nothing is read
    after them (the fake would fail the test)."""
    path = tmp_path / "SLOT"
    path.write_bytes(b"")
    with monkeypatch.context() as m:
        opened, closed = _fd_spies(m)
        asked, left = _fake_reads(m, parts)
        assert device.read_slot_strict(str(path), 5) == (device.SLOT_INVALID, None)
    assert left == []
    assert asked[0] == device._SLOT_LIMIT + 1 and asked[-1] == len(parts[-1])
    assert len(opened) == 1 and opened == closed


def test_read_slot_strict_long_file(tmp_path):
    path = tmp_path / "SLOT"
    data = b" " * 64 + b"1" * 1000
    path.write_bytes(data)
    assert device.read_slot_strict(str(path), 5) == (device.SLOT_INVALID, None)
    assert path.read_bytes() == data


@pytest.mark.parametrize("parts", [
    [b"3", OSError(5, "Input/output error")],
    [b"auto", OSError(19, "No such device")],
    [b" " * 64, OSError(5, "Input/output error")],
])
def test_read_slot_strict_error_after_a_part(tmp_path, monkeypatch, parts):
    """What was read before an error counts for nothing: not ready, and
    the file is closed once."""
    path = tmp_path / "SLOT"
    path.write_bytes(b"")
    with monkeypatch.context() as m:
        opened, closed = _fd_spies(m)
        _asked, left = _fake_reads(m, parts)
        assert device.read_slot_strict(str(path), 5) == (device.SLOT_NOT_READY, None)
    assert left == []
    assert len(opened) == 1 and opened == closed


# --- D2a: read_value_strict(), a tuning value read strictly ---------------------

READY, MISSING = device.VALUE_READY, device.VALUE_MISSING
UNREADABLE, INVALID = device.VALUE_UNREADABLE, device.VALUE_INVALID


@pytest.mark.parametrize("data, expected", [
    (b"70\n", (READY, 70, None)), (b"-5\n", (READY, -5, None)),
    (b"0\n", (READY, 0, None)), (b" \t42\r\n", (READY, 42, None)),
    (b"35\n", (READY, 35, None)),           # no multiple of 10: still a value
    (b"2530\n", (READY, 2530, None)), (b"1270", (READY, 1270, None)),
    (b" " * 63 + b"1", (READY, 1, None)),
    (b"", (INVALID, None, None)), (b"\n", (INVALID, None, None)),
    (b"auto\n", (INVALID, None, None)), (b"abc\n", (INVALID, None, None)),
    (b"7.5\n", (INVALID, None, None)), (b"+3\n", (INVALID, None, None)),
    (b"1_0\n", (INVALID, None, None)), (b"--1\n", (INVALID, None, None)),
    (b"- 1\n", (INVALID, None, None)), (b"1 2\n", (INVALID, None, None)),
    (b"3\x0b", (INVALID, None, None)), (b"\x0c3", (INVALID, None, None)),
    (b"4\x00", (INVALID, None, None)), (b"\xff\n", (INVALID, None, None)),
    (b"\xc2\xb3", (INVALID, None, None)), (b"\xd9\xa3\n", (INVALID, None, None)),
    (b"1" * 65, (INVALID, None, None)), (b"unreadable\n", (INVALID, None, None)),
])
def test_read_value_strict(tmp_path, data, expected):
    """A whole number as the driver writes it is a value, whatever its
    steps; anything else is invalid, never a value cut or guessed."""
    path = tmp_path / "FF"
    path.write_bytes(data)
    assert device.read_value_strict(str(path)) == expected
    assert path.read_bytes() == data            # only read


def test_read_value_strict_missing(tmp_path):
    """No file: missing, with ENOENT, told apart from every other error."""
    assert device.read_value_strict(str(tmp_path / "DRI")) == (
        MISSING, None, errno.ENOENT)


def test_read_value_strict_not_a_plain_file(tmp_path):
    (tmp_path / "FF").mkdir()
    assert device.read_value_strict(str(tmp_path / "FF")) == (INVALID, None, None)


def test_read_value_strict_does_not_follow_a_link(tmp_path):
    """A link is not followed: unreadable (ELOOP), never missing or the
    value of what it points to; the file it points to stays as it is."""
    (tmp_path / "real").write_text("70\n")
    (tmp_path / "FF").symlink_to(tmp_path / "real")
    assert device.read_value_strict(str(tmp_path / "FF")) == (
        UNREADABLE, None, errno.ELOOP)
    assert (tmp_path / "real").read_text() == "70\n"


@pytest.mark.parametrize("code", [errno.EACCES, errno.EPERM, errno.EIO,
                                  errno.ENODEV, errno.ENXIO])
def test_read_value_strict_open_fails(tmp_path, monkeypatch, code):
    """An open that fails: unreadable with its errno, so that callers can
    tell a passing read error (EIO) from the others; injected, so that it
    doesn't depend on who runs the test (root may read anything)."""
    path = tmp_path / "FF"
    path.write_text("70\n")
    real_open = os.open

    def refuse(p, flags, *args, **kwargs):
        if os.fsdecode(os.fspath(p)) == str(path):
            raise OSError(code, os.strerror(code))
        return real_open(p, flags, *args, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(os, "open", refuse)
        assert device.read_value_strict(str(path)) == (UNREADABLE, None, code)
    assert path.read_text() == "70\n"


@pytest.mark.parametrize("path", ["FF\x00", 7.5, None, b"F\x00F"])
def test_read_value_strict_no_path(path):
    """What can't be a path is unreadable, nothing told about why."""
    assert device.read_value_strict(path) == (UNREADABLE, None, None)


@pytest.mark.parametrize("parts, code", [
    ([OSError(errno.EIO, "Input/output error")], errno.EIO),
    ([b"7", OSError(errno.EIO, "Input/output error")], errno.EIO),
    ([OSError(errno.ENODEV, "No such device")], errno.ENODEV),
    ([b"70", OSError(errno.ENODEV, "No such device")], errno.ENODEV),
])
def test_read_value_strict_read_error(tmp_path, monkeypatch, parts, code):
    """A read that fails, also after a part was read: unreadable with its
    errno (EIO and ENODEV told apart), nothing of the part counts, the
    file is closed once."""
    path = tmp_path / "FF"
    path.write_bytes(b"")
    with monkeypatch.context() as m:
        opened, closed = _fd_spies(m)
        _asked, left = _fake_reads(m, parts)
        assert device.read_value_strict(str(path)) == (UNREADABLE, None, code)
    assert left == []
    assert len(opened) == 1 and opened == closed


@pytest.mark.parametrize("parts, expected", [
    ([b"7", b"0", b"\n", b""], (READY, 70, None)),
    ([b"-", b"5", b""], (READY, -5, None)),
    ([b"1", b"x", b""], (INVALID, None, None)),     # "1" alone is a value
    ([b" " * 32, b" " * 31, b"4", b""], (READY, 4, None)),  # 64 in all
])
def test_read_value_strict_reads_to_the_end(tmp_path, monkeypatch, parts, expected):
    """A short read is no end: read on until the end of the file, asking
    each time only for what is left of _SLOT_LIMIT + 1 bytes."""
    path = tmp_path / "FF"
    path.write_bytes(b"")
    with monkeypatch.context() as m:
        opened, closed = _fd_spies(m)
        asked, left = _fake_reads(m, parts)
        assert device.read_value_strict(str(path)) == expected
    assert left == []
    assert asked == [device._SLOT_LIMIT + 1 - sum(len(p) for p in parts[:i])
                     for i in range(len(parts))]
    assert len(opened) == 1 and opened == closed


@pytest.mark.parametrize("parts", [[b"1" * 64, b"1"], [b" " * 40, b"2" * 25]])
def test_read_value_strict_over_the_limit_in_parts(tmp_path, monkeypatch, parts):
    path = tmp_path / "FF"
    path.write_bytes(b"")
    with monkeypatch.context() as m:
        opened, closed = _fd_spies(m)
        _asked, left = _fake_reads(m, parts)
        assert device.read_value_strict(str(path)) == (INVALID, None, None)
    assert left == []
    assert len(opened) == 1 and opened == closed


def test_read_value_strict_open_flags(tmp_path, monkeypatch, no_center_opened):
    """Opened as SLOT is: read-only, O_NOFOLLOW, O_NONBLOCK, O_NOCTTY."""
    path = tmp_path / "FF"
    path.write_bytes(b"70\n")
    seen = []
    with monkeypatch.context() as m:
        _slot_open_spy(m, path, seen)
        assert device.read_value_strict(str(path)) == (READY, 70, None)
    assert len(seen) == 1
    assert path.read_bytes() == b"70\n"


def test_read_value_strict_fifo(tmp_path, monkeypatch, no_center_opened):
    """A FIFO there: opened without waiting, never read, invalid."""
    fifo = tmp_path / "FF"
    os.mkfifo(fifo)
    seen, reads = [], []
    real_read = os.read

    def read(fd, n):
        reads.append(fd)
        return real_read(fd, n)
    with monkeypatch.context() as m:
        _slot_open_spy(m, fifo, seen)
        m.setattr(os, "read", read)
        assert device.read_value_strict(str(fifo)) == (INVALID, None, None)
    assert len(seen) == 1 and reads == []
    assert stat.S_ISFIFO(os.lstat(fifo).st_mode)


def test_read_value_strict_reads_only(tmp_path, monkeypatch):
    """Nothing but reading: no open for writing, no write, no unlink."""
    path = tmp_path / "SHO"
    path.write_bytes(b"40\n")
    real_open = os.open
    flags_seen = []

    def spy(p, flags, *args, **kwargs):
        flags_seen.append(flags)
        return real_open(p, flags, *args, **kwargs)

    def refuse(*args, **kwargs):
        raise AssertionError("not for reading")
    with monkeypatch.context() as m:
        m.setattr(os, "open", spy)
        for name in ("write", "unlink", "remove", "truncate", "rename", "replace"):
            m.setattr(os, name, refuse)
        assert device.read_value_strict(str(path)) == (READY, 40, None)
    assert flags_seen and all(f & (os.O_WRONLY | os.O_RDWR | os.O_CREAT
                                   | os.O_TRUNC | os.O_APPEND) == 0
                              for f in flags_seen)
    assert path.read_bytes() == b"40\n"


def test_read_int_is_unchanged(tmp_path):
    """read_int() stays as it was for its other callers: it still takes
    what int() takes and gives None for anything else."""
    path = tmp_path / "FF"
    for data, expected in ((b"70\n", 70), (b"+3\n", 3), (b"abc", None)):
        path.write_bytes(data)
        assert device.read_int(str(path)) == expected
    assert device.read_int(str(tmp_path / "gone")) is None


def test_read_slot_is_unchanged(tmp_path):
    """read_slot() still shows the slot as before: 0 for auto, numbers as
    they are."""
    path = tmp_path / "SLOT"
    for text, expected in (("auto\n", 0), ("0\n", 0), ("-1\n", -1), ("3\n", 3)):
        path.write_text(text)
        assert device.read_slot(str(path)) == expected


def test_tuning_identity(sysfs, tmp_path):
    d, hid = _tuning(sysfs, tmp_path)
    first = device.tuning_identity(str(d))
    st = os.stat(d)
    assert first == (str(d.resolve()), st.st_dev, st.st_ino, str(hid.resolve()))
    assert device.tuning_identity(str(d)) == first          # read again


def test_tuning_identity_of_a_folder_made_anew(sysfs, tmp_path):
    """Plugged in again under the same name: another folder."""
    d, _hid = _tuning(sysfs, tmp_path)
    first = device.tuning_identity(str(d))
    d.rename(tmp_path / "before")
    d.mkdir()
    (d / "device").symlink_to(tmp_path / "hid-devices" / BASE)
    assert device.tuning_identity(str(d)) != first


def test_tuning_identity_with_another_hid_folder(sysfs, tmp_path):
    d, _hid = _tuning(sysfs, tmp_path)
    first = device.tuning_identity(str(d))
    other = tmp_path / "hid-devices" / "other"
    other.mkdir()
    (d / "device").unlink()
    (d / "device").symlink_to(other)
    assert device.tuning_identity(str(d)) != first


def test_tuning_identity_follows_the_class_link(tmp_path, monkeypatch):
    """/sys/class/ftec_tuning/X links to the folder of the device."""
    real = tmp_path / "devices" / "usb" / "ftec_tuning" / BASE
    real.mkdir(parents=True)
    link = tmp_path / "class" / "ftec_tuning" / BASE
    link.parent.mkdir(parents=True)
    link.symlink_to(real)
    assert device.tuning_identity(str(link)) == device.tuning_identity(str(real))
    assert device.tuning_identity(str(link))[0] == str(real.resolve())
    assert device.tuning_identity(str(link))[3] is None     # no HID link


@pytest.mark.parametrize("setup", ["none", "empty", "missing", "a file"])
def test_tuning_identity_unknown(tmp_path, setup):
    path = {"none": None, "empty": "", "missing": str(tmp_path / "gone"),
            "a file": str(tmp_path / "file")}[setup]
    if setup == "a file":
        (tmp_path / "file").write_text("x")
    assert device.tuning_identity(path) is None


@pytest.mark.parametrize("name", ["SLOT", "CENTER", "FF", "RESET",
                                  "advanced_mode", "NOT_THERE"])
def test_is_tuning_path_without_the_file(sysfs, name):
    """A file of a tuning folder is one whether it is there or not: SLOT or
    CENTER gone make no difference."""
    d = sysfs(BASE)                         # an empty tuning folder
    assert device.is_tuning_path(str(d / name))
    assert device.is_tuning_path(d / name)  # also as a path object


@pytest.mark.parametrize("path", [
    "class/ftec_tuning/0003:0EB7:0020.0005/SLOT",
    "devices/pci0000:00/0000:00:14.0/usb1/1-2/1-2:1.0/0003:0EB7:0020.0005"
    "/ftec_tuning/0003:0EB7:0020.0005/FF",
    "class/ftec_tuning/x/../x/CENTER",
    "class/other/../ftec_tuning/x/SLOT",
    "class/ftec_tuning/x/device/rumble",
])
def test_is_tuning_path_by_place(sysfs, tmp_path, path):
    """By the folder in the path, below a fake root: nothing there."""
    assert device.is_tuning_path(os.path.join(str(tmp_path), path))


def test_is_tuning_path_through_a_link(sysfs, tmp_path):
    """Named through another folder that leads into a tuning folder."""
    d = sysfs(BASE)
    (tmp_path / "shortcut").symlink_to(d)
    assert device.is_tuning_path(str(tmp_path / "shortcut" / "SLOT"))


def test_is_tuning_path_by_the_folders_found(tmp_path, monkeypatch):
    """A folder SYSFS_GLOB finds counts by its place, whatever its name."""
    folder = tmp_path / "tuning" / "a"
    folder.mkdir(parents=True)
    monkeypatch.setattr(device, "SYSFS_GLOB", str(tmp_path / "tuning" / "*"))
    assert device.is_tuning_path(str(folder / "SLOT"))
    assert device.is_tuning_path(str(folder / "CENTER"))
    assert not device.is_tuning_path(str(tmp_path / "tuning" / "SLOT"))


@pytest.mark.parametrize("path", [
    "bus/hid/devices/0003:0EB7:183B.0001/rumble",
    "bus/hid/devices/0003:0EB7:0020.0005/display",
    "class/leds/0003:0EB7:0020.0005::RPM1/brightness",
    "class/ftec_tuningX/x/SLOT",
    "class/x/ftec_tuning",
])
def test_is_not_tuning_path(sysfs, tmp_path, path):
    """Rumble, display and LEDs are written as before (below a fake root;
    the tuning folder found is elsewhere)."""
    sysfs(BASE)
    assert not device.is_tuning_path(os.path.join(str(tmp_path), "root", path))


@pytest.mark.parametrize("spelling", ["CENTER", "./CENTER", "x/../CENTER",
                                      "CENTER/"])
def test_center_is_never_written(sysfs, no_center_opened, denied_paths,
                                 caplog, spelling):
    """Refused without being opened, its bytes as they were, logged."""
    _denied, attempts = denied_paths
    d = sysfs(BASE, CENTER=123)
    (d / "x").mkdir()
    path = os.path.join(str(d), spelling)
    with caplog.at_level("WARNING", logger="understeer.device"):
        assert device.write_values({path: 5}) == [path]
    assert (d / "CENTER").read_bytes() == b"123\n"
    assert attempts == []
    assert "CENTER is never written" in caplog.text


def test_center_through_a_link_is_never_written(sysfs, tmp_path, no_center_opened):
    d = sysfs(BASE, CENTER=123)
    (tmp_path / "harmless").symlink_to(d / "CENTER")
    path = str(tmp_path / "harmless")
    assert device.write_values({path: 5}) == [path]
    assert (d / "CENTER").read_bytes() == b"123\n"


def test_center_outside_a_tuning_folder_is_never_written(tmp_path, no_center_opened):
    """Refused anywhere; one that isn't there isn't made."""
    there, gone = tmp_path / "CENTER", tmp_path / "gone" / "CENTER"
    there.write_bytes(b"1\n")
    assert device.write_values({str(there): 0, str(gone): 0}) == [str(there), str(gone)]
    assert there.read_bytes() == b"1\n"
    assert not gone.parent.exists()


def test_center_among_other_writes(sysfs, tmp_path, no_center_opened,
                                   denied_paths):
    """The others (beside the tuning folders) are written as before, in
    order, once each."""
    _denied, attempts = denied_paths
    d = sysfs(BASE, CENTER=0)
    o = _beside(tmp_path, FF=70, SEN=900)
    ff, center, sen = str(o / "FF"), str(d / "CENTER"), str(o / "SEN")
    assert device.write_values({ff: 55, center: 9, sen: 1080}) == [center]
    assert attempts == [ff, sen]
    assert (o / "FF").read_text() == "55"
    assert (o / "SEN").read_text() == "1080"
    assert (d / "CENTER").read_bytes() == b"0\n"


@pytest.mark.parametrize("name", ["center", "XCENTER", "CENTER_X", "CENTERS"])
def test_other_names_are_written_as_before(tmp_path, denied_paths, name):
    _denied, attempts = denied_paths
    path = tmp_path / name
    path.write_text("0")
    assert device.write_values({str(path): 4}) == []
    assert attempts == [str(path)]
    assert path.read_text() == "4"


@pytest.mark.parametrize("spelling", [b"CENTER", b"./CENTER", b"x/../CENTER",
                                      b"CENTER/", b"\xff/../CENTER"])
def test_center_as_bytes_is_never_written(sysfs, no_center_opened, denied_paths,
                                          caplog, spelling):
    """A bytes path too (also one that isn't UTF-8): refused without being
    opened, its bytes as they were, logged."""
    _denied, attempts = denied_paths
    d = sysfs(BASE, CENTER=123)
    (d / "x").mkdir()
    os.mkdir(os.path.join(os.fsencode(d), b"\xff"))
    path = os.path.join(os.fsencode(d), spelling)
    with caplog.at_level("WARNING", logger="understeer.device"):
        assert device.write_values({path: 5}) == [path]
    assert (d / "CENTER").read_bytes() == b"123\n"
    assert attempts == []
    assert "CENTER is never written" in caplog.text


def test_center_as_bytes_through_a_link_is_never_written(sysfs, tmp_path,
                                                         no_center_opened,
                                                         denied_paths):
    _denied, attempts = denied_paths
    d = sysfs(BASE, CENTER=123)
    (tmp_path / "harmless").symlink_to(d / "CENTER")
    path = os.fsencode(tmp_path / "harmless")
    assert device.write_values({path: 5}) == [path]
    assert (d / "CENTER").read_bytes() == b"123\n"
    assert attempts == []


def test_center_as_bytes_among_other_writes(sysfs, tmp_path, no_center_opened,
                                            denied_paths):
    """The others are written as before, in order, once each; CENTER is
    returned as it was given."""
    _denied, attempts = denied_paths
    d = sysfs(BASE, CENTER=0)
    o = _beside(tmp_path, FF=70, SEN=900)
    ff, center, sen = str(o / "FF"), os.fsencode(d / "CENTER"), str(o / "SEN")
    assert device.write_values({ff: 55, center: 9, sen: 1080}) == [center]
    assert attempts == [ff, sen]
    assert (o / "FF").read_text() == "55"
    assert (o / "SEN").read_text() == "1080"
    assert (d / "CENTER").read_bytes() == b"0\n"


@pytest.mark.parametrize("name", [b"center", b"XCENTER"])
def test_other_names_as_bytes_are_written_as_before(tmp_path, denied_paths, name):
    _denied, attempts = denied_paths
    path = os.path.join(os.fsencode(tmp_path), name)
    with open(path, "w") as f:
        f.write("0")
    attempts.clear()
    assert device.write_values({path: 4}) == []
    assert attempts == [str(path)]
    with open(path, "rb") as f:
        assert f.read() == b"4"


def test_independent_paths_are_written_as_before(sysfs, tmp_path, denied_paths,
                                                 privileged):
    """Rumble, display and LEDs: not tuning paths, written directly as
    before."""
    _denied, attempts = denied_paths
    rumble = tmp_path / "hid" / "0003:0EB7:183B.0001" / "rumble"
    led = tmp_path / "leds" / "0003:0EB7:0020.0005::RPM1" / "brightness"
    for p in (rumble, led):
        p.parent.mkdir(parents=True)
        p.write_text("0")
    writes = {str(rumble): 0x10203, str(led): 1}
    assert not any(device.is_tuning_path(p) for p in writes)
    assert device.write_values(writes) == []
    assert attempts == list(writes)
    assert rumble.read_text() == str(0x10203)
    assert led.read_text() == "1"
    privileged.assert_not_called()


def _no_open(monkeypatch):
    """From now on fails the test on any open() or os.open(), whatever it
    is for: nothing is passed on."""
    def refuse(path, *args, **kwargs):
        raise AssertionError(f"opened: {path!r}")
    monkeypatch.setattr("builtins.open", refuse)
    monkeypatch.setattr(os, "open", refuse)


@pytest.mark.parametrize("form", ["str", "bytes"])
@pytest.mark.parametrize("name", ["SLOT", "advanced_mode", "RESET", "FF", "SEN",
                                  "brF", "MISSING"])
def test_write_values_refuses_tuning_paths(sysfs, tmp_path, monkeypatch, caplog,
                                           name, form):
    """Every file of a tuning folder, also one that isn't there: refused
    before anything is opened, returned as given, logged; nothing below
    the fake sysfs changes, nothing is made."""
    d, _hid = _base(sysfs, tmp_path)
    path = str(d / name)
    if form == "bytes":
        path = os.fsencode(path)
    before = _contents(tmp_path)
    with monkeypatch.context() as m, caplog.at_level(
            "WARNING", logger="understeer.device"):
        _no_open(m)
        assert device.write_values({path: 1}) == [path]
    assert _contents(tmp_path) == before
    assert "a tuning path is written under a permit only" in caplog.text


@pytest.mark.parametrize("how", ["link to the file", "link as bytes",
                                 "linked folder", "dotted", "found by place",
                                 "folder gone"])
def test_write_values_refuses_tuning_paths_however_named(sysfs, tmp_path,
                                                         monkeypatch, how):
    d, _hid = _base(sysfs, tmp_path)
    if how == "link to the file":
        (tmp_path / "harmless").symlink_to(d / "SLOT")
        path = str(tmp_path / "harmless")
    elif how == "link as bytes":
        (tmp_path / "harmless").symlink_to(d / "FF")
        path = os.fsencode(tmp_path / "harmless")
    elif how == "linked folder":
        (tmp_path / "shortcut").symlink_to(d)
        path = str(tmp_path / "shortcut" / "RESET")
    elif how == "dotted":
        (d / "x").mkdir()
        path = os.path.join(str(d), "x", "..", "advanced_mode")
    elif how == "found by place":
        other = tmp_path / "tuning" / "a"
        other.mkdir(parents=True)
        (other / "SLOT").write_text("1\n")
        monkeypatch.setattr(device, "SYSFS_GLOB", str(tmp_path / "tuning" / "*"))
        path = str(other / "SLOT")
    else:
        path = str(tmp_path / "ftec_tuning" / "gone" / "SLOT")
    before = _contents(tmp_path)
    with monkeypatch.context() as m:
        _no_open(m)
        assert device.write_values({path: 2}) == [path]
    assert _contents(tmp_path) == before


def test_rumble_is_written_beside_refused_tuning_paths(sysfs, tmp_path,
                                                      denied_paths,
                                                      no_center_opened):
    """Rumble and LEDs written as before, in order, once each; the tuning
    paths among them refused unopened and returned in order."""
    _denied, attempts = denied_paths
    d, _hid = _base(sysfs, tmp_path)
    rumble = tmp_path / "hid" / "0003:0EB7:183B.0001" / "rumble"
    led = tmp_path / "leds" / "0003:0EB7:0020.0005::RPM1" / "brightness"
    for p in (rumble, led):
        p.parent.mkdir(parents=True)
        p.write_text("0")
    assert device.find_rumble_path() == str(rumble)
    before = _contents(d)
    slot, ff, reset = str(d / "SLOT"), str(d / "FF"), str(d / "RESET")
    writes = {str(rumble): 0x10203, slot: "auto", ff: 5, str(led): 1, reset: 1}
    assert device.write_values(writes) == [slot, ff, reset]
    assert attempts == [str(rumble), str(led)]
    assert rumble.read_text() == str(0x10203)
    assert led.read_text() == "1"
    assert _contents(d) == before


def test_building_blocks_only_look(sysfs, tmp_path, no_center_opened, denied_paths,
                                   driver):
    """None of them writes: every byte below the fake sysfs stays. Giving
    a permit and checking it again write nothing either."""
    _denied, attempts = denied_paths
    d, _hid = _tuning(sysfs, tmp_path, SLOT="1", advanced_mode=0, FF=50)
    on_auto, _ahid = _tuning(sysfs, tmp_path, name="0003:0EB7:0020.0007",
                             SLOT="auto", advanced_mode=0, FF=50)
    before = _contents(tmp_path)
    device.slot_interface(str(d))
    device.read_slot_strict(str(d / "SLOT"), 5)
    device.read_mode_strict(str(d / "advanced_mode"))
    device.tuning_identity(str(d))
    device.is_tuning_path(str(d / "SLOT"))
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d), attrs={"FF"})
    assert device.revalidate(permit) is None
    # Auto: values are refused, a switch from it is given and checked as any
    expected = _expect(guard, on_auto)
    assert device.check_tuning(guard, expected, device.OP_VALUES, {"FF"}) == (
        None, device.REFUSED_AUTO_READ_ONLY)
    switch = _permit(guard, expected, device.OP_SLOT, {"SLOT"}, 1)
    assert device.revalidate(switch) is None
    assert attempts == []
    assert driver.opened == []
    assert _contents(tmp_path) == before


def _call_sites(names):
    """{name: [(file below the repository, function it is called in, the
    ast.Call, whether it is inside a loop of that function)]} of every
    call of a function or method of names in understeer/."""
    found = {}

    def visit(node, path, owner, looped):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(child, path, child.name, False)
                continue
            if isinstance(child, ast.Call):
                f = child.func
                name = (f.attr if isinstance(f, ast.Attribute)
                        else f.id if isinstance(f, ast.Name) else None)
                if name in names:
                    found.setdefault(name, []).append((path, owner, child, looped))
            visit(child, path, owner,
                  looped or isinstance(child, (ast.For, ast.While, ast.comprehension)))
    for file in sorted((ROOT / "understeer").rglob("*.py")):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        visit(tree, file.relative_to(ROOT).as_posix(), None, False)
    return found


def _where(sites):
    return sorted((path, owner) for path, owner, _call, _looped in sites)


def test_the_app_writes_the_wheelbase_only_under_the_guard():
    """Every write of a tuning path goes through write_tuning(), called
    only by the window's _write_values() and a switch's start(); the
    guard's checks are made where the user acts; write_values() is used
    for rumble only; no other way opens a tuning file to write."""
    sites = _call_sites({"write_tuning", "_write_attr", "_write_in",
                         "write_values", "expect_tuning", "check_tuning",
                         "start", "observe", "release"})
    assert _where(sites["write_tuning"]) == [
        ("understeer/device.py", "start"),
        ("understeer/ui/window.py", "_write_values")]
    assert _where(sites["_write_attr"]) == [("understeer/device.py", "write_tuning")]
    assert _where(sites["_write_in"]) == [("understeer/device.py", "_write_attr")]
    rumble = [(path, owner, ast.unparse(call.args[0]))
              for path, owner, call, _looped in sites["write_values"]]
    assert [(p, o) for p, o, _a in rumble] == [("understeer/ui/window.py",
                                               "_send_rumble")]
    assert rumble[0][2].startswith("{self.rumble_path:")
    assert _where(sites["expect_tuning"]) == [("understeer/ui/window.py",
                                               "_expect_values")]
    assert _where(sites["check_tuning"]) == [
        ("understeer/ui/window.py", "_bind_values"),
        ("understeer/ui/window.py", "_on_mode_chosen"),
        ("understeer/ui/window.py", "_on_slot_selected"),
        ("understeer/ui/window.py", "_write_values")]
    starts = sorted((path, owner, ast.unparse(call.func))
                    for path, owner, call, _looped in sites["start"]
                    if ast.unparse(call.func).endswith("Change.start"))
    assert starts == [("understeer/ui/window.py", "_on_mode_chosen", "ModeChange.start"),
                      ("understeer/ui/window.py", "_on_slot_selected",
                       "SlotChange.start")]
    assert [(p, o) for p, o, c, _l in sites["observe"]
            if ast.unparse(c.func).endswith("guard.observe")] == [
        ("understeer/ui/window.py", "_observe_state")]
    assert [(p, o) for p, o, c, _l in sites["release"]
            if ast.unparse(c.func).endswith("guard.release")] == [
        ("understeer/ui/window.py", "_load_from_device")]
    # The only flags that open to write, only in _write_in(); open() to
    # write only in write_values(), which refuses tuning paths
    tree = ast.parse((ROOT / "understeer" / "device.py").read_text(encoding="utf-8"))
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
        for call in (n for n in ast.walk(fn) if isinstance(n, ast.Call)):
            text = ast.unparse(call)
            if text.startswith("os.open(") and "_WRITE_FLAGS" in text:
                assert fn.name == "_write_in", text
            if text.startswith("open(") and any(
                    isinstance(a, ast.Constant) and isinstance(a.value, str)
                    and set(a.value) & set("wax+") for a in call.args[1:2]):
                assert fn.name == "write_values", text


def test_no_special_permit_is_left_to_switch_a_held_guard():
    """RT.6a: the RT.4 special permit (a single slot write inside a held
    Advanced Auto guard) is gone with the reason for it: Auto is a valid
    state, released and switched from like any other, with the regular
    expectation, permit and switch. No name of it is left in the app, and
    nothing in it bypasses guard.busy."""
    gone = {"can_recover_slot", "check_slot_recovery", "_auto_recovery_state",
            "_auto_recovery", "_auto_recovery_used", "_slot_recovery_ready",
            "_advanced_auto", "recovery", "permitted_slots"}
    for file in sorted((ROOT / "understeer").rglob("*.py")):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        names = ({n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
                 | {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
                 | {n.name for n in ast.walk(tree)
                    if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
                 | {a.arg for n in ast.walk(tree) if isinstance(n, ast.arguments)
                    for a in n.args + n.kwonlyargs}
                 | {t.target.id for t in ast.walk(tree)
                    if isinstance(t, ast.AnnAssign) and isinstance(t.target, ast.Name)})
        assert not names & gone, (file, names & gone)
    # The only reasons a switch is let go are the ones release() reads now
    assert "recovery" not in inspect.getsource(device)


def test_reset_center_and_the_tuning_menu_are_never_written():
    """RESET and CENTER are never written (device._NEVER, nor named
    anywhere else in the app); TuningMode only reads advanced_mode."""
    tree = ast.parse((ROOT / "understeer" / "device.py").read_text(encoding="utf-8"))
    never = [n for n in ast.walk(tree) if isinstance(n, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id == "_NEVER" for t in n.targets)]
    assert len(never) == 1 and device._NEVER == frozenset({device.CENTER, "RESET"})
    mode = next(n for n in ast.walk(tree)
                if isinstance(n, ast.ClassDef) and n.name == "TuningMode")
    writes = {"open", "write_tuning", "write_values", "_write_attr", "_write_in",
              "write", "write_text", "write_bytes", "start"}
    for call in (n for n in ast.walk(mode) if isinstance(n, ast.Call)):
        f = call.func
        name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
        text = ast.unparse(call)
        assert name not in writes or text.startswith("os.open(") and "O_RDONLY" in text, \
            text
    for file in sorted((ROOT / "understeer").rglob("*.py")):
        if file.name == "device.py":
            continue
        other = ast.parse(file.read_text(encoding="utf-8"))
        for n in ast.walk(other):
            if isinstance(n, ast.Constant):
                assert n.value not in ("RESET", "CENTER"), file
            if isinstance(n, ast.Name):
                assert n.id not in ("RESET", "CENTER"), file
            if isinstance(n, ast.Attribute) and n.attr in ("RESET", "CENTER"):
                # Only GTK's own (Gtk.Align.CENTER, Gtk.Justification.CENTER)
                assert ast.unparse(n.value) in ("Gtk.Align", "Gtk.Justification"), \
                    (file, ast.unparse(n))


def test_nothing_is_written_again_or_by_itself():
    """No retry: write_tuning() and a switch's start() are never called
    in a loop, a switch's start() writes once. Nothing applied or written
    by what runs by itself (the watch of the wheelbase, a switch followed,
    a wheelbase plugged in): none of them calls a write, a switch or a
    preset to apply. No preset is applied when a wheelbase gets connected
    (no connected=, no _apply_running_game_preset())."""
    sites = _call_sites({"write_tuning", "start", "_apply_preset"})
    assert not [s for s in sites["write_tuning"] if s[3]]
    assert not [s for s in sites["start"]
                if ast.unparse(s[2].func).endswith("Change.start") and s[3]]
    assert [ast.unparse(s[2].func) for s in sites["write_tuning"]
            if s[1] == "start"] == ["write_tuning"]
    for _path, _owner, call, _looped in sites["_apply_preset"]:
        assert "connected" not in [k.arg for k in call.keywords], ast.unparse(call)
    assert _where(sites["_apply_preset"]) == [
        ("understeer/ui/presets.py", "_ask_apply_preset"),
        ("understeer/ui/window.py", "_check_games")]
    automatic = {"_check_device", "_check_plugged", "_detect_device",
                 "_check_tuning_mode", "_follow_switch", "_check_preset",
                 "_switch_ended", "_load_from_device", "_observe_state",
                 "_check_wheel", "_check_capabilities", "_refresh_device_state",
                 "_device_changed", "_offer_apply", "_check_apply_offer",
                 "_game_preset_missing"}
    acting = {"write_tuning", "write_values", "_write_values", "_write_pending",
              "_flush_pending", "flush_live", "_flush_live", "_flush_before_switch",
              "_apply_values", "_apply_preset", "_apply_preset_values",
              "_ask_apply_preset", "apply_from_tray", "apply_offered",
              "_apply_not_written", "_on_slot_selected",
              "_show_preset_name", "check_slot_recovery",
              "_preset_blocked", "_on_mode_chosen", "set_selected", "set_active"}
    seen = set()
    for file in sorted((ROOT / "understeer" / "ui").glob("*.py")):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
            if fn.name in ("_apply_running_game_preset",):
                raise AssertionError(f"{file}: {fn.name}")
            if fn.name not in automatic:
                continue
            seen.add(fn.name)
            for call in (n for n in ast.walk(fn) if isinstance(n, ast.Call)):
                f = call.func
                name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
                assert name not in acting, (fn.name, ast.unparse(call))
    assert {"_check_device", "_check_plugged", "_detect_device", "_check_tuning_mode",
            "_follow_switch", "_check_preset", "_load_from_device",
            "_observe_state", "_offer_apply", "_check_apply_offer",
            "_game_preset_missing"} <= seen


# -- tuning interface: rim_id, paths that can't be told, strict mode --------
def test_slot_interface_without_rim_id(sysfs, tmp_path, no_center_opened):
    """CENTER without rim_id is no interface of the driver: a conflict."""
    d, _hid = _tuning(sysfs, tmp_path, rim_id=False)
    assert device.slot_interface(str(d)) == device.INTERFACE_CONFLICT


@pytest.mark.parametrize("kind", ["folder", "link to a file", "dangling link",
                                  "fifo"])
def test_slot_interface_rim_id_not_a_plain_file(sysfs, tmp_path,
                                                no_center_opened, kind):
    d, hid = _tuning(sysfs, tmp_path, rim_id=False)
    rim, target = hid / "rim_id", tmp_path / "elsewhere"
    if kind == "folder":
        rim.mkdir()
    elif kind == "link to a file":
        target.write_text("0\n")
        rim.symlink_to(target)
    elif kind == "dangling link":
        rim.symlink_to(target)
    else:
        os.mkfifo(rim)
    before = _contents(tmp_path)
    assert device.slot_interface(str(d)) == device.INTERFACE_CONFLICT
    assert _contents(tmp_path) == before


def test_slot_interface_never_opens_rim_id(sysfs, tmp_path, monkeypatch,
                                          no_center_opened):
    d, _hid = _tuning(sysfs, tmp_path)
    opened, real_open = [], os.open

    def spy(path, *args, **kwargs):
        opened.append(os.fsdecode(os.fspath(path)))
        return real_open(path, *args, **kwargs)
    monkeypatch.setattr(os, "open", spy)
    assert device.slot_interface(str(d)) == device.INTERFACE_OK
    assert opened == []


def test_slot_interface_and_identity_take_bytes(sysfs, tmp_path,
                                               no_center_opened):
    d, _hid = _tuning(sysfs, tmp_path)
    assert device.slot_interface(os.fsencode(d)) == device.INTERFACE_OK
    assert device.slot_interface(d) == device.INTERFACE_OK
    identity = device.tuning_identity(str(d))
    assert identity is not None
    assert device.tuning_identity(os.fsencode(d)) == identity


def test_is_tuning_path_with_bytes(sysfs, tmp_path):
    d = sysfs(BASE, SLOT=1)
    assert device.is_tuning_path(os.fsencode(d / "SLOT"))
    assert device.is_tuning_path(os.fsencode(d / device.CENTER))
    assert not device.is_tuning_path(os.fsencode(tmp_path / "hid" / "rumble"))
    # bytes that aren't UTF-8 can be told as well
    odd = os.fsencode(tmp_path / "hid") + b"/rumble" + bytes([0xFF])
    assert not device.is_tuning_path(odd)


@pytest.mark.parametrize("path", [
    "/sys/class/ftec_tuning/" + BASE + chr(0) + "/SLOT",
    os.fsencode("/somewhere/else" + chr(0) + "x"),
    5, 1.5, None, object()])
def test_paths_that_cant_be_told(sysfs, path):
    """A NUL in it or no path at all: never a folder to write to, always
    taken for a tuning path and for CENTER (fail closed), read as not
    ready; nothing raises."""
    assert device.slot_interface(path) == device.INTERFACE_UNKNOWN
    assert device.tuning_identity(path) is None
    assert device.is_tuning_path(path)
    assert device._is_center(path)
    assert device.read_slot_strict(path, 5) == (device.SLOT_NOT_READY, None)
    assert device.read_mode_strict(path) == (device.SLOT_NOT_READY, None)


def test_paths_that_cant_be_resolved_fail_closed(sysfs, tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError(errno.ELOOP, os.strerror(errno.ELOOP))
    monkeypatch.setattr(os.path, "realpath", broken)
    assert device.is_tuning_path(str(tmp_path / "hid" / "rumble"))
    assert device._is_center(str(tmp_path / "hid" / "rumble"))
    assert device.tuning_identity(str(tmp_path)) is None


def test_write_values_refuses_a_path_that_cant_be_told(tmp_path, denied_paths):
    _denied, attempts = denied_paths
    path = str(tmp_path / "FF") + chr(0) + "x"
    assert device.write_values({path: 1}) == [path]
    assert attempts == []


@pytest.mark.parametrize("text, expected", [
    ("0", (device.SLOT_READY, False)),
    ("1", (device.SLOT_READY, True)),
    ("1\n", (device.SLOT_READY, True)),
    (" 0\t\r\n", (device.SLOT_READY, False)),
    ("2", (device.SLOT_INVALID, None)),
    ("-1", (device.SLOT_INVALID, None)),
    ("01", (device.SLOT_INVALID, None)),
    ("1 1", (device.SLOT_INVALID, None)),
    ("true", (device.SLOT_INVALID, None)),
    ("", (device.SLOT_INVALID, None)),
    ("1" + chr(0), (device.SLOT_INVALID, None)),
    ("1" + chr(11), (device.SLOT_INVALID, None)),
])
def test_parse_mode(text, expected):
    assert device.parse_mode(text) == expected


def test_read_mode_strict(tmp_path):
    path = tmp_path / "advanced_mode"
    assert device.read_mode_strict(str(path)) == (device.SLOT_NOT_READY, None)
    path.write_text("1\n")
    assert device.read_mode_strict(str(path)) == (device.SLOT_READY, True)
    assert device.read_mode_strict(os.fsencode(path)) == (device.SLOT_READY, True)
    path.write_bytes(b"0" * 100)
    assert device.read_mode_strict(str(path)) == (device.SLOT_INVALID, None)
    path.write_bytes(bytes([0xFF]))
    assert device.read_mode_strict(str(path)) == (device.SLOT_INVALID, None)
    path.write_text("0\n")
    link = tmp_path / "link"
    link.symlink_to(path)
    assert device.read_mode_strict(str(link)) == (device.SLOT_NOT_READY, None)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    assert device.read_mode_strict(str(fifo)) == (device.SLOT_INVALID, None)


@pytest.mark.parametrize("advanced, count, slots", [
    (False, 5, (0, 1)),
    (False, 15, (0, 1)),
    (True, 5, (0, 1, 2, 3, 4, 5)),
    (True, 15, (0, 1, 2, 3, 4, 5)),
    (True, 3, (0, 1, 2, 3)),
    (True, 0, (0,)),
    (None, 5, ()),
    (1, 5, ()),
    (True, "5", ()),
    (True, True, ()),
])
def test_observable_slots(advanced, count, slots):
    """The states the wheelbase may be read in and be valid: Standard Auto
    and slot 1; Advanced Auto and slots 1 to at most 5. Auto is one of them
    in both menus: it says nothing about what may be written or switched
    to."""
    assert device.observable_slots(advanced, count) == slots


@pytest.mark.parametrize("advanced, count, auto, slots", [
    (False, 5, False, (0, 1)),
    (False, 5, True, (0, 1)),
    (True, 5, False, (1, 2, 3, 4, 5)),
    (True, 15, False, (1, 2, 3, 4, 5)),
    (True, 5, True, (0, 1, 2, 3, 4, 5)),
    (True, 3, True, (0, 1, 2, 3)),
    (True, 0, False, ()),
    (None, 5, True, ()),
    (1, 5, True, ()),
    (True, "5", True, ()),
    (True, True, True, ()),
])
def test_selectable_slots(advanced, count, auto, slots):
    """What may be switched to: in Standard Auto and slot 1, in Advanced
    slots 1 to at most 5, and Auto only where it is offered."""
    assert device.selectable_slots(advanced, count, auto) == slots


def test_advanced_auto_is_offered_for_no_model_yet():
    """The only identification is the USB product id, shared by the CSL DD,
    DD Pro and ClubSport DD (and not told apart by the driver either):
    nothing is offered Auto in the Advanced menu from it alone. An Advanced
    menu found on Auto is another matter (observable_slots())."""
    assert device.ADVANCED_AUTO_MODELS == frozenset()
    for hid in (f"/sys/devices/x/{BASE}", BASE, "0003:0EB7:0020.0001",
                "0003:0EB7:0E03.0005", "0003:0EB7:0006.0003", "0020", "x",
                "", None, 20, b"0003:0EB7:0020.0005"):
        assert device.advanced_auto_offered(hid) is False


def test_advanced_auto_is_offered_for_the_models_listed(monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(device, "ADVANCED_AUTO_MODELS", frozenset({"0EB7:0020"}))
        assert device.advanced_auto_offered(f"/sys/devices/x/{BASE}") is True
        assert device.advanced_auto_offered("0003:0eb7:0020.0009") is True
        for hid in ("0003:0EB7:0E03.0005", "0003:0EB7:0006.0003", "0020",
                    "", None, 20, b"0003:0EB7:0020.0005",
                    "0003:0EB7:00200.0005"):
            assert device.advanced_auto_offered(hid) is False
    assert device.advanced_auto_offered(f"/sys/devices/x/{BASE}") is False


# -- writing tuning settings under a permit ----------------------------------
_W_MUST = (os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY
           | os.O_CLOEXEC)
_W_NEVER = os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
VALUES = ("FF", "SEN", "DPR", "FOR")


_DIR_WALK = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _confine(path, dir_fd, roots, real):
    """Where an open to write would land, told by the test alone (not by
    what the code under test checked): (parent descriptor, whether it is
    ours to close, name, full path) if inside one of roots (the fake
    sysfs, as given and resolved); AssertionError otherwise, before
    anything outside is opened or followed. An absolute path is first
    checked by its text, then walked from the root one folder at a time
    without following a link; a relative path needs dir_fd, a plain name
    and a folder descriptor inside a root (as the kernel tells,
    /proc/self/fd)."""
    try:
        path = os.fsdecode(os.fspath(path))
    except TypeError as e:
        raise AssertionError(f"write open of no path: {path!r}") from e
    if chr(0) in path:
        raise AssertionError(f"write open of a path with NUL: {path!r}")
    if os.path.isabs(path):
        norm = os.path.normpath(path)
        parent, name = os.path.split(norm)
        root = next((r for r in roots
                     if parent == r or parent.startswith(r + os.sep)), None)
        if root is None or name in ("", ".", ".."):
            raise AssertionError(f"write open outside the fake sysfs: {path}")
        rel = os.path.relpath(parent, root)
        fd = real.open(root, _DIR_WALK)
        try:
            for part in ([] if rel == "." else rel.split(os.sep)):
                nxt = real.open(part, _DIR_WALK, dir_fd=fd)
                real.close(fd)
                fd = nxt
        except OSError as e:
            real.close(fd)
            raise AssertionError(f"write open through a link or no folder: "
                                 f"{path}") from e
        return fd, True, name, norm
    if dir_fd is None:
        raise AssertionError(f"write open of a relative path: {path!r}")
    if os.sep in path or path in ("", ".", ".."):
        raise AssertionError(f"write open of no plain name: {path!r}")
    try:
        if type(dir_fd) is not int or not stat.S_ISDIR(real.fstat(dir_fd).st_mode):
            raise AssertionError(f"write open in no folder: {dir_fd!r}")
        parent = real.readlink(f"/proc/self/fd/{dir_fd}")
    except OSError as e:
        raise AssertionError(f"write open in no folder: {dir_fd!r}") from e
    if not any(parent == r or parent.startswith(r + os.sep) for r in roots):
        raise AssertionError(f"write open in a folder outside the fake sysfs: "
                             f"{parent}")
    return dir_fd, False, path, os.path.join(parent, path)


@pytest.fixture
def driver(monkeypatch, tmp_path):
    """Stands in for the driver behind the fake sysfs for files opened to
    write: records every such os.open() (path, flags), also refused ones,
    and every os.write() to them (name, bytes). Each open to write is
    first confined to the fake sysfs by the test itself (_confine()): one
    elsewhere, of a relative path without dir_fd, in a folder descriptor
    outside, through a linked folder, or of a link without O_NOFOLLOW
    fails the test (AssertionError) and is never passed on; a link with
    O_NOFOLLOW fails with ELOOP, passed on neither. forwarded: the opens
    passed on. deny_open: names whose open() is denied. fail {name:
    errno}: that write fails after its bytes went in (the driver changes
    its copy before sending). short: names written one byte short.
    swallow: names whose write leaves the file as it is (SLOT,
    advanced_mode: the driver shows a switch only when the wheelbase
    reports it). after {name: function}: called after that write, as a
    report coming in. close_fail: names whose close() fails. open_fds:
    descriptors opened to write and not closed yet."""
    real = SimpleNamespace(open=os.open, close=os.close, fstat=os.fstat,
                           stat=os.stat, readlink=os.readlink)
    real_write = os.write
    fake = os.path.normpath(str(tmp_path / "ftec_tuning"))
    roots = (fake, os.path.realpath(fake))
    drv = SimpleNamespace(opened=[], writes=[], deny_open=set(), fail={},
                          short=set(), swallow={"SLOT", "advanced_mode"},
                          after={}, close_fail=set(), open_fds={},
                          forwarded=[])

    def opener(path, flags, *args, dir_fd=None, **kwargs):
        if not flags & (os.O_WRONLY | os.O_RDWR):
            return real.open(path, flags, *args, dir_fd=dir_fd, **kwargs)
        pfd, ours, name, shown = _confine(path, dir_fd, roots, real)
        try:
            drv.opened.append((shown, flags))
            try:
                st = real.stat(name, dir_fd=pfd, follow_symlinks=False)
            except FileNotFoundError:
                st = None
            if st is not None and stat.S_ISLNK(st.st_mode):
                if not flags & os.O_NOFOLLOW:
                    raise AssertionError(f"write open of a link: {shown}")
                raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), shown)
            if name in drv.deny_open:
                raise PermissionError(errno.EACCES, os.strerror(errno.EACCES),
                                      shown)
            drv.forwarded.append(shown)
            fd = real.open(name, flags, *args, dir_fd=pfd, **kwargs)
        finally:
            if ours:
                real.close(pfd)
        drv.open_fds[fd] = name
        return fd

    def writer(fd, data):
        name = drv.open_fds.get(fd)
        if name is None:
            return real_write(fd, data)
        data = bytes(data)
        drv.writes.append((name, data))
        if name in drv.swallow:
            n = len(data)
        elif name in drv.short:
            n = real_write(fd, data[:-1])
        else:
            n = real_write(fd, data)
        if name in drv.fail:
            code = drv.fail[name]
            raise OSError(code, os.strerror(code))
        if name in drv.after:
            drv.after[name]()
        return n

    def closer(fd):
        name = drv.open_fds.pop(fd, None)
        real.close(fd)
        if name is not None and name in drv.close_fail:
            raise OSError(errno.EIO, os.strerror(errno.EIO))
    monkeypatch.setattr(os, "open", opener)
    monkeypatch.setattr(os, "write", writer)
    monkeypatch.setattr(os, "close", closer)
    return drv


class _Clock:
    """A monotonic clock the test moves on."""
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def _base(sysfs, tmp_path, slot="1", mode="1", **attrs):
    """A tuning folder with the interface of 0.3.0 (CENTER, rim_id, no
    wheel_id), SLOT, advanced_mode, RESET and the settings VALUES, all
    "0" so far."""
    values = dict.fromkeys(VALUES, 0)
    values.update(attrs)
    return _tuning(sysfs, tmp_path, SLOT=slot, advanced_mode=mode, RESET=0,
                   **values)


def _expect(guard, d, count=5):
    expected, why = device.expect_tuning(guard, str(d), count)
    assert why is None, why
    return expected


def _permit(guard, expected, op=device.OP_VALUES, attrs=VALUES, target=None):
    permit, why = device.check_tuning(guard, expected, op, attrs, target)
    assert why is None, why
    return permit


def _set(d, name, text):
    """The driver shows text in name now (a report came in)."""
    (d / name).write_text(text)


def _replug(tmp_path, d):
    """The wheelbase plugged in again: the old folder goes, a new one of
    the same name and with the same files comes, with another HID
    folder."""
    gone = d.with_name(d.name + ".gone")
    os.rename(d, gone)
    d.mkdir()
    for p in gone.iterdir():
        if p.name not in ("device", device.CENTER):
            (d / p.name).write_bytes(p.read_bytes())
    (d / device.CENTER).write_bytes(b"0\n")
    hid = tmp_path / "hid-devices" / (BASE + ".again")
    hid.mkdir(parents=True)
    (hid / "rim_id").write_text("0\n")
    (d / "device").symlink_to(hid)


def _alter(tmp_path, d, hid, change):
    """Changes the wheelbase behind the folder d as change tells."""
    if change == "slot":
        _set(d, "SLOT", "3\n")
    elif change == "mode":
        _set(d, "advanced_mode", "0\n")
    elif change == "Auto in Advanced":
        _set(d, "SLOT", "auto\n")
    elif change == "slot 3 in Standard":
        _set(d, "SLOT", "3\n")
        _set(d, "advanced_mode", "0\n")
    elif change == "slot 6 in Advanced":
        _set(d, "SLOT", "6\n")
    elif change == "slot not ready":
        _set(d, "SLOT", "-1\n")
    elif change == "slot invalid":
        _set(d, "SLOT", "0\n")
    elif change == "mode invalid":
        _set(d, "advanced_mode", "2\n")
    elif change == "wheel_id":
        (hid / "wheel_id").write_text("0x0a\n")
    elif change == "no rim_id":
        (hid / "rim_id").unlink()
    elif change == "no CENTER":
        (d / device.CENTER).unlink()
    elif change == "gone":
        os.rename(d, d.with_name(d.name + ".gone"))
    elif change == "plugged in again":
        _replug(tmp_path, d)
    else:
        raise AssertionError(change)


def test_write_tuning_writes_each_once_in_order(sysfs, tmp_path,
                                                no_center_opened, driver):
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d))
    kept = ("CENTER", "RESET", "SLOT", "advanced_mode")
    before = {n: (d / n).read_bytes() for n in kept}
    result = device.write_tuning(permit, {"FF": 55, "SEN": 900, "DPR": 10,
                                          "FOR": -5})
    assert result == device.TuningWriteResult(written=VALUES)
    assert result.complete
    assert driver.writes == [("FF", b"55"), ("SEN", b"900"), ("DPR", b"10"),
                             ("FOR", b"-5")]
    real = os.path.realpath(d)
    assert [p for p, _f in driver.opened] == [os.path.join(real, n)
                                              for n in VALUES]
    for _path, flags in driver.opened:
        assert flags & _W_MUST == _W_MUST
        assert not flags & _W_NEVER
    assert driver.open_fds == {}
    assert {n: (d / n).read_bytes() for n in kept} == before


@pytest.mark.parametrize("pause, kept", [(0, False), (None, True)])
def test_reports_on_their_way_undo_no_value(sysfs, tmp_path, monkeypatch,
                                            driver, pause, kept):
    """As hid-fanatecff does: the wheelbase answers each write with a
    report of all values as they were then, and it replaces all the driver
    knows (here: the files) when it comes in 2 ms later. Without a pause
    that undoes values written meanwhile."""
    d, _hid = _base(sysfs, tmp_path)
    now, reports = [0.0], []

    def passes(seconds):
        now[0] += seconds
        while reports and reports[0][0] <= now[0]:
            for name, text in reports.pop(0)[1].items():
                _set(d, name, text)

    def answered():
        reports.append((now[0] + 0.002, {n: (d / n).read_text() for n in VALUES}))
        passes(0.001)
    driver.after.update(dict.fromkeys(VALUES, answered))
    monkeypatch.setattr(device.time, "sleep", passes)
    if pause is not None:
        monkeypatch.setattr(device, "WRITE_PAUSE_S", pause)
    guard = device.TuningGuard()
    wanted = dict(zip(VALUES, (11, 22, 33, 44)))
    result = device.write_tuning(_permit(guard, _expect(guard, d)), wanted)
    passes(1)
    assert result.complete
    assert ({n: int((d / n).read_text()) for n in VALUES} == wanted) is kept


def test_pauses_only_between_values(sysfs, tmp_path, monkeypatch, driver):
    d, _hid = _base(sysfs, tmp_path)
    pauses = []
    monkeypatch.setattr(device.time, "sleep",
                        lambda s: pauses.append((s, len(driver.writes))))
    guard = device.TuningGuard()
    expected = _expect(guard, d)
    device.write_tuning(_permit(guard, expected, attrs={"FF"}), {"FF": 1})
    assert pauses == [] and len(driver.writes) == 1
    driver.writes.clear()
    device.write_tuning(_permit(guard, expected), dict(zip(VALUES, (1, 2, 3, 4))))
    assert pauses == [(device.WRITE_PAUSE_S, n) for n in (1, 2, 3)]
    assert 0.01 <= device.WRITE_PAUSE_S <= 0.05


def test_the_answers_are_heard_around_each_write(sysfs, tmp_path, driver):
    """Looked for before each write, then told of it if the driver took it;
    also after a failure nothing else."""
    d, _hid = _base(sysfs, tmp_path)
    calls = []

    class Heard:
        def begin(self):
            calls.append("begin")

        def look(self, folder):
            assert folder == os.path.realpath(d)
            calls.append(("look", len(driver.writes)))

        def wrote(self, name):
            calls.append((name, len(driver.writes)))
    guard = device.TuningGuard()
    driver.fail["DPR"] = errno.EIO
    result = device.write_tuning(_permit(guard, _expect(guard, d)),
                                 dict(zip(VALUES, (1, 2, 3, 4))), Heard())
    assert result.written == ("FF", "SEN")
    assert calls == ["begin", ("look", 0), ("FF", 1), ("look", 1), ("SEN", 2),
                     ("look", 2)]


def test_another_slot_during_the_pause_ends_the_batch(sysfs, tmp_path,
                                                      monkeypatch, driver):
    d, _hid = _base(sysfs, tmp_path, slot="2")
    monkeypatch.setattr(device.time, "sleep", lambda _s: _set(d, "SLOT", "3\n"))
    guard = device.TuningGuard()
    result = device.write_tuning(_permit(guard, _expect(guard, d)),
                                 dict(zip(VALUES, (1, 2, 3, 4))))
    assert result == device.TuningWriteResult(
        written=("FF",), refused=(("SEN", device.REFUSED_SLOT),),
        not_tried=("DPR", "FOR"))
    assert [n for n, _b in driver.writes] == ["FF"]


def test_write_tuning_through_a_link_to_the_folder(sysfs, tmp_path, driver):
    """The folder is resolved when the user acts: written there only."""
    d, _hid = _base(sysfs, tmp_path)
    link = tmp_path / "shortcut"
    link.symlink_to(d)
    guard = device.TuningGuard()
    expected = _expect(guard, link)
    assert expected.folder == os.path.realpath(d)
    result = device.write_tuning(_permit(guard, expected, attrs={"FF"}),
                                 {"FF": 1})
    assert result.written == ("FF",)
    assert driver.opened[0][0] == os.path.join(os.path.realpath(d), "FF")


@pytest.mark.parametrize("op, attrs, target", [
    ("reset", {"RESET"}, None),
    ("center", {device.CENTER}, None),
    (None, {"FF"}, None),
    (["values"], {"FF"}, None),
    (device.OP_VALUES, {"RESET"}, None),
    (device.OP_VALUES, {device.CENTER}, None),
    (device.OP_VALUES, {"FF", "RESET"}, None),
    (device.OP_VALUES, {"FF", device.CENTER}, None),
    (device.OP_VALUES, {"SLOT"}, None),
    (device.OP_VALUES, {"advanced_mode"}, None),
    (device.OP_VALUES, {"rumble"}, None),
    (device.OP_VALUES, {"ff"}, None),
    (device.OP_VALUES, {"/sys/class/ftec_tuning/" + BASE + "/FF"}, None),
    (device.OP_VALUES, {"../FF"}, None),
    (device.OP_VALUES, set(), None),
    (device.OP_VALUES, None, None),
    (device.OP_VALUES, {"FF"}, 2),
    (device.OP_SLOT, {"SLOT", "FF"}, 2),
    (device.OP_SLOT, {"RESET"}, 2),
    (device.OP_SLOT, {"FF"}, 2),
    (device.OP_MODE, {"SLOT"}, False),
    (device.OP_MODE, {device.CENTER}, False),
])
def test_check_tuning_refuses_what_isnt_allowed(sysfs, tmp_path,
                                                no_center_opened, driver,
                                                op, attrs, target):
    """No RESET, no CENTER, no attribute of another operation, no unknown
    attribute, no path: nothing is opened."""
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    expected = _expect(guard, d)
    before = _contents(tmp_path)
    permit, why = device.check_tuning(guard, expected, op, attrs, target)
    assert permit is None
    assert why in (device.REFUSED_OPERATION, device.REFUSED_ATTRIBUTE,
                   device.REFUSED_VALUE)
    assert driver.opened == []
    assert _contents(tmp_path) == before


@pytest.mark.parametrize("mode, slot, op, target", [
    ("1", "1", device.OP_SLOT, 0),      # no Auto in Advanced
    ("1", "1", device.OP_SLOT, 6),      # at most 5 slots
    ("1", "1", device.OP_SLOT, 15),
    ("1", "1", device.OP_SLOT, 1),      # the slot it is in
    ("1", "1", device.OP_SLOT, "2"),
    ("1", "1", device.OP_SLOT, "auto"),
    ("1", "1", device.OP_SLOT, True),
    ("1", "1", device.OP_SLOT, None),
    ("0", "1", device.OP_SLOT, 2),      # Standard: Auto and slot 1 only
    ("0", "auto", device.OP_SLOT, 0),
    ("1", "1", device.OP_MODE, True),   # already Advanced
    ("1", "1", device.OP_MODE, 0),
    ("0", "1", device.OP_MODE, 1),
    ("1", "1", device.OP_MODE, None),
])
def test_check_tuning_refuses_targets(sysfs, tmp_path, driver, mode, slot, op,
                                      target):
    d, _hid = _base(sysfs, tmp_path, slot=slot, mode=mode)
    guard = device.TuningGuard()
    expected = _expect(guard, d, count=15)
    attrs = {"SLOT"} if op == device.OP_SLOT else {"advanced_mode"}
    assert device.check_tuning(guard, expected, op, attrs, target) == (
        None, device.REFUSED_VALUE)
    assert driver.opened == []


def test_check_tuning_without_an_expectation(sysfs, tmp_path, driver):
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    expected = _expect(guard, d)
    for g, e in ((guard, None), (guard, str(d)), (None, expected),
                 (SimpleNamespace(busy=False), expected)):
        assert device.check_tuning(g, e, device.OP_VALUES, {"FF"}) == (
            None, device.REFUSED_PERMIT)
    assert driver.opened == []


@pytest.mark.parametrize("permit", [None, "FF", SimpleNamespace(
    op=device.OP_VALUES, attrs=frozenset({"FF"}), target=None)])
def test_write_tuning_without_a_permit(sysfs, tmp_path, driver, permit):
    d, _hid = _base(sysfs, tmp_path)
    result = device.write_tuning(permit, {"FF": 1})
    assert result.refused == (("FF", device.REFUSED_PERMIT),)
    assert not result.written and not result.complete
    assert device.revalidate(permit) == device.REFUSED_PERMIT
    assert driver.opened == []


@pytest.mark.parametrize("values", [
    None, "FF", [("FF", 1)], {"FF": 1}.items(),
    {"FF": 1},                                              # fewer
    {"FF": 1, "SEN": 1, "DPR": 1, "FOR": 1, "SPR": 1},      # more
    {"FF": 1, "SEN": 1, "DPR": 1, "RESET": 1},
    {"FF": 1, "SEN": 1, "DPR": 1, device.CENTER: 1},
])
def test_write_tuning_only_the_attributes_of_its_permit(sysfs, tmp_path,
                                                         no_center_opened,
                                                         driver, values):
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d))
    result = device.write_tuning(permit, values)
    assert result.refused
    assert all(why == device.REFUSED_ATTRIBUTE for _n, why in result.refused)
    assert not result.written and not result.complete
    assert driver.opened == []


@pytest.mark.parametrize("value", [True, False, "55", 5.5, None, b"55"])
def test_write_tuning_only_whole_numbers(sysfs, tmp_path, driver, value):
    """A value that isn't one refuses the whole batch before any write."""
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d))
    values = dict.fromkeys(VALUES, 1)
    values["SEN"] = value
    result = device.write_tuning(permit, values)
    assert result.refused == tuple((n, device.REFUSED_VALUE) for n in VALUES)
    assert driver.opened == []


def test_a_permit_is_used_once(sysfs, tmp_path, driver):
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d))
    values = dict.fromkeys(VALUES, 7)
    assert device.write_tuning(permit, values).complete
    again = device.write_tuning(permit, values)
    assert again.refused == tuple((n, device.REFUSED_SPENT) for n in VALUES)
    assert len(driver.writes) == len(VALUES)


@pytest.mark.parametrize("op, attrs, target, values", [
    (device.OP_VALUES, {"RESET"}, None, {"RESET": 1}),
    (device.OP_VALUES, {device.CENTER}, None, {device.CENTER: 1}),
    ("reset", {"RESET"}, None, {"RESET": 1}),
    (device.OP_SLOT, {"SLOT"}, 6, {"SLOT": 6}),
    (device.OP_SLOT, {"SLOT"}, 0, {"SLOT": 0}),     # no Auto in Advanced
    (device.OP_SLOT, {"SLOT"}, 2, {"SLOT": 3}),
    (device.OP_MODE, {"advanced_mode"}, True, {"advanced_mode": True}),
])
def test_write_tuning_checks_a_permit_made_by_hand(sysfs, tmp_path,
                                                   no_center_opened, driver,
                                                   op, attrs, target, values):
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    permit = device.TuningPermit(guard, _expect(guard, d), op,
                                 frozenset(attrs), target)
    result = device.write_tuning(permit, values)
    assert result.refused and not result.written
    assert driver.opened == []


@pytest.mark.parametrize("kind", ["missing", "link to a file", "dangling link",
                                  "folder", "fifo"])
def test_write_tuning_needs_a_plain_file(sysfs, tmp_path, no_center_opened,
                                         driver, kind):
    """Nothing is made, no link followed: the batch ends there."""
    d, _hid = _base(sysfs, tmp_path)
    ff, target = d / "FF", tmp_path / "elsewhere"
    ff.unlink()
    if kind == "link to a file":
        target.write_text("0\n")
        ff.symlink_to(target)
    elif kind == "dangling link":
        ff.symlink_to(target)
    elif kind == "folder":
        ff.mkdir()
    elif kind == "fifo":
        os.mkfifo(ff)
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d), attrs={"SEN", "FF", "DPR"})
    before = _contents(tmp_path)
    result = device.write_tuning(permit, {"SEN": 1, "FF": 2, "DPR": 3})
    reason = (device.REFUSED_MISSING if kind == "missing"
              else device.REFUSED_NOT_PLAIN)
    assert result == device.TuningWriteResult(
        written=("SEN",), refused=(("FF", reason),), not_tried=("DPR",))
    assert driver.writes == [("SEN", b"1")]
    before[str(d / "SEN")] = ("file", b"1\n")
    assert _contents(tmp_path) == before


@pytest.mark.parametrize("kind", ["link to a file", "fifo"])
def test_write_tuning_opens_safely_if_swapped_after_looking(
        sysfs, tmp_path, monkeypatch, no_center_opened, driver, kind):
    """Swapped for a link or FIFO after lstat(): open() follows no link
    and doesn't wait on a FIFO; the write fails and ends the batch."""
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d), attrs={"FF", "SEN"})
    ff, target = d / "FF", tmp_path / "elsewhere"
    target.write_text("0\n")
    plain = os.lstat(d / "SEN")
    ff.unlink()
    if kind == "link to a file":
        ff.symlink_to(target)
    else:
        os.mkfifo(ff)
    real_lstat = os.lstat

    def lying(path, *args, **kwargs):
        if os.path.basename(os.fsdecode(os.fspath(path))) == "FF":
            return plain
        return real_lstat(path, *args, **kwargs)
    monkeypatch.setattr(os, "lstat", lying)
    result = device.write_tuning(permit, {"FF": 7, "SEN": 8})
    assert result.written == ()
    assert [n for n, _e in result.failed] == ["FF"]
    assert result.not_tried == ("SEN",)
    assert driver.writes == []
    assert driver.open_fds == {}
    assert target.read_text() == "0\n"


def test_write_tuning_checks_what_it_opened(sysfs, tmp_path, monkeypatch,
                                            driver):
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d), attrs={"FF", "SEN"})
    real_fstat = os.fstat

    def fstat(fd):
        if driver.open_fds.get(fd) == "FF":
            return SimpleNamespace(st_mode=stat.S_IFCHR | 0o666)
        return real_fstat(fd)
    monkeypatch.setattr(os, "fstat", fstat)
    result = device.write_tuning(permit, {"FF": 7, "SEN": 8})
    assert result.failed == (("FF", "not a plain file"),)
    assert result.not_tried == ("SEN",)
    assert driver.writes == []
    assert driver.open_fds == {}


@pytest.mark.parametrize("change, reason", [
    ("slot", device.REFUSED_SLOT),
    ("mode", device.REFUSED_MODE),
    ("Auto in Advanced", device.REFUSED_SLOT),
    ("slot 3 in Standard", device.REFUSED_MODE),
    ("slot 6 in Advanced", device.REFUSED_SLOT),
    ("slot not ready", device.REFUSED_SLOT),
    ("slot invalid", device.REFUSED_SLOT),
    ("mode invalid", device.REFUSED_MODE),
    ("wheel_id", device.REFUSED_INTERFACE),
    ("no rim_id", device.REFUSED_INTERFACE),
    ("no CENTER", device.REFUSED_INTERFACE),
    ("gone", device.REFUSED_GENERATION),
    ("plugged in again", device.REFUSED_GENERATION),
])
def test_a_stale_expectation_gets_no_permit(sysfs, tmp_path, driver, change,
                                            reason):
    """What the user acted on no longer there: no permit, nothing opened.
    The generation is told from the folder now, nobody asked for it in
    between."""
    d, hid = _base(sysfs, tmp_path, slot="2")
    guard = device.TuningGuard()
    expected = _expect(guard, d)
    _alter(tmp_path, d, hid, change)
    assert device.check_tuning(guard, expected, device.OP_VALUES, {"FF"}) == (
        None, reason)
    assert driver.opened == []


def test_the_expectation_is_what_the_user_acted_on(sysfs, tmp_path, driver):
    """Reading the wheelbase again gives a new expectation; the old one
    doesn't become right by it."""
    d, hid = _base(sysfs, tmp_path, slot="2")
    guard = device.TuningGuard()
    old = _expect(guard, d)
    _alter(tmp_path, d, hid, "slot")
    new = _expect(guard, d)
    assert (old.slot, new.slot) == (2, 3)
    assert device.check_tuning(guard, old, device.OP_VALUES, {"FF"}) == (
        None, device.REFUSED_SLOT)
    result = device.write_tuning(_permit(guard, new, attrs={"FF"}), {"FF": 1})
    assert result.written == ("FF",)


def test_a_permit_checked_again_before_use(sysfs, tmp_path, driver):
    d, hid = _base(sysfs, tmp_path, slot="2")
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d), attrs={"FF"})
    assert device.revalidate(permit) is None
    _alter(tmp_path, d, hid, "slot")
    assert device.revalidate(permit) == device.REFUSED_SLOT
    result = device.write_tuning(permit, {"FF": 1})
    assert result.refused == (("FF", device.REFUSED_SLOT),)
    assert driver.opened == []


@pytest.mark.parametrize("change, reason", [
    ("slot", device.REFUSED_SLOT),
    ("mode", device.REFUSED_MODE),
    ("slot not ready", device.REFUSED_SLOT),
    ("wheel_id", device.REFUSED_INTERFACE),
    ("gone", device.REFUSED_GENERATION),
    ("plugged in again", device.REFUSED_GENERATION),
])
def test_permit_lost_in_the_middle_of_a_batch(sysfs, tmp_path, driver, change,
                                              reason):
    """A report after the second write changes the wheelbase: the third is
    refused, the fourth not tried; the two written stay written."""
    d, hid = _base(sysfs, tmp_path, slot="2")
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d))
    driver.after["SEN"] = lambda: _alter(tmp_path, d, hid, change)
    result = device.write_tuning(permit, dict(zip(VALUES, (1, 2, 3, 4))))
    assert result == device.TuningWriteResult(
        written=("FF", "SEN"), refused=(("DPR", reason),), not_tried=("FOR",))
    assert not result.complete
    assert [n for n, _b in driver.writes] == ["FF", "SEN"]


@pytest.mark.parametrize("failure", ["EIO", "EACCES", "EINVAL", "ENODEV",
                                     "open denied", "short write", "close"])
def test_a_failed_write_ends_the_batch(sysfs, tmp_path, no_center_opened,
                                       driver, failure):
    """The second write fails: the third is not tried, nothing is tried
    again or undone."""
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d))
    if failure == "open denied":
        driver.deny_open.add("SEN")
    elif failure == "short write":
        driver.short.add("SEN")
    elif failure == "close":
        driver.close_fail.add("SEN")
    else:
        driver.fail["SEN"] = getattr(errno, failure)
    result = device.write_tuning(permit, dict(zip(VALUES, (11, 22, 33, 44))))
    assert result.written == ("FF",)
    assert [n for n, _e in result.failed] == ["SEN"]
    assert result.not_tried == ("DPR", "FOR")
    assert not result.refused and not result.complete
    tried = ["FF"] if failure == "open denied" else ["FF", "SEN"]
    assert [n for n, _b in driver.writes] == tried
    assert [os.path.basename(p) for p, _f in driver.opened] == ["FF", "SEN"]
    assert driver.open_fds == {}


def test_read_back_after_a_failed_write_proves_nothing(sysfs, tmp_path, driver):
    """The driver's copy shows the value although sending it failed: it
    stays failed, and the permit can't try it again."""
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d))
    driver.fail["SEN"] = errno.EIO
    values = dict(zip(VALUES, (11, 900, 33, 44)))
    result = device.write_tuning(permit, values)
    assert (d / "SEN").read_bytes().startswith(b"900")
    assert "SEN" not in result.written
    assert result.failed[0][0] == "SEN"
    again = device.write_tuning(permit, values)
    assert again.refused and not again.written
    assert [n for n, _b in driver.writes] == ["FF", "SEN"]


# -- Auto: a valid state whose values are never written ----------------------
ALL_VALUES = tuple(sorted(device._OP_ATTRS[device.OP_VALUES]))


@pytest.mark.parametrize("mode", ["0", "1"])
def test_the_values_of_auto_are_never_written(sysfs, tmp_path, driver, mode):
    """Auto, in the Standard and in the Advanced menu: no permit for any
    setting, alone or together, nothing opened, nothing written. The
    guard says so itself (REFUSED_AUTO_READ_ONLY), whatever the app does."""
    d, _hid = _base(sysfs, tmp_path, slot="auto", mode=mode)
    guard = device.TuningGuard()
    expected = _expect(guard, d)
    assert (expected.slot, expected.advanced) == (0, mode == "1")
    for attrs in [{name} for name in ALL_VALUES] + [set(ALL_VALUES), {"FF", "SEN"}]:
        assert device.check_tuning(guard, expected, device.OP_VALUES, attrs) == (
            None, device.REFUSED_AUTO_READ_ONLY)
    # What is wrong with the request itself is told first, as always
    assert device.check_tuning(guard, expected, device.OP_VALUES, {"SLOT"}) == (
        None, device.REFUSED_ATTRIBUTE)
    assert device.check_tuning(guard, expected, device.OP_VALUES, {"FF"}, 3) == (
        None, device.REFUSED_VALUE)
    assert driver.opened == [] and driver.writes == []
    assert not guard.busy


@pytest.mark.parametrize("mode", ["0", "1"])
def test_a_permit_for_values_is_refused_again_on_auto_before_each_write(
        sysfs, tmp_path, driver, mode):
    """A permit however it came about (here: made by hand for an
    expectation bound to Auto and registered with the guard, as no path of
    the app can) writes nothing: the guard asks again before every write."""
    d, _hid = _base(sysfs, tmp_path, slot="auto", mode=mode)
    guard = device.TuningGuard()
    expected = _expect(guard, d)
    forged = device.TuningPermit(guard, expected, device.OP_VALUES, frozenset({"FF", "SEN"}))
    guard._register_permit(forged)
    assert device.revalidate(forged) == device.REFUSED_AUTO_READ_ONLY
    result = device.write_tuning(forged, {"FF": 1, "SEN": 2})
    assert result.refused == (("FF", device.REFUSED_AUTO_READ_ONLY),)
    assert result.not_tried == ("SEN",) and not result.written
    assert driver.opened == [] and driver.writes == []


@pytest.mark.parametrize("mode", ["0", "1"])
def test_a_values_permit_goes_stale_when_the_wheelbase_moves_to_auto(
        sysfs, tmp_path, driver, mode):
    """A permit for slot 1 made before, the wheelbase on Auto by the time
    of the write: refused for what is read now (REFUSED_SLOT), nothing
    opened."""
    d, _hid = _base(sysfs, tmp_path, slot="1", mode=mode)
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d), attrs={"FF", "SEN"})
    _set(d, "SLOT", "auto\n")              # chosen on the wheelbase
    assert device.revalidate(permit) == device.REFUSED_SLOT
    result = device.write_tuning(permit, {"FF": 1, "SEN": 2})
    assert result.refused == (("FF", device.REFUSED_SLOT),)
    assert driver.opened == [] and driver.writes == []


@pytest.mark.parametrize("stale, reason", [
    ("slot", device.REFUSED_SLOT),
    ("mode", device.REFUSED_MODE),
    ("slot 6 in Advanced", device.REFUSED_SLOT),
    ("plugged in again", device.REFUSED_GENERATION),
    ("no CENTER", device.REFUSED_INTERFACE),
    ("gone", device.REFUSED_GENERATION),
])
def test_auto_read_only_never_hides_the_real_reason_of_a_stale_context(
        sysfs, tmp_path, driver, stale, reason):
    """The state read now comes first: an expectation bound to Auto that
    no longer fits is told as that, not as Auto being read only."""
    d, hid = _base(sysfs, tmp_path, slot="auto", mode="1")
    guard = device.TuningGuard()
    expected = _expect(guard, d)
    _alter(tmp_path, d, hid, stale)
    assert device.check_tuning(guard, expected, device.OP_VALUES, {"FF"}) == (
        None, reason)
    assert driver.opened == []


def test_a_seen_change_still_comes_before_auto_read_only(sysfs, tmp_path, driver):
    """Auto, seen otherwise in between and back: stale (REFUSED_GENERATION),
    as for any state."""
    d, _hid = _base(sysfs, tmp_path, slot="auto", mode="1")
    guard = device.TuningGuard()
    expected = _expect(guard, d)
    _set(d, "SLOT", "2\n")
    guard.observe(d)
    _set(d, "SLOT", "auto\n")
    assert device.check_tuning(guard, expected, device.OP_VALUES, {"FF"}) == (
        None, device.REFUSED_GENERATION)


@pytest.mark.parametrize("mode, target, text", [
    ("0", 1, b"1"),         # Standard: Auto -> Custom
    ("1", 3, b"3"),         # Advanced: Auto -> slot 3
])
def test_leaving_auto_is_a_regular_switch(sysfs, tmp_path, driver, mode, target, text):
    d, _hid, guard, clock, _e, change = _slot_change(
        sysfs, tmp_path, driver, target, slot="auto", mode=mode)
    assert driver.writes == [("SLOT", text)]
    assert guard.busy and change.state == device.CHANGE_WAITING
    _set(d, "SLOT", f"{target}\n")
    clock.now = 101.0
    assert change.poll() == device.CHANGE_CONFIRMED
    assert guard.release(change, folder=d, sample=device.sample_tuning(d)) is None
    fresh = _expect(guard, d)
    assert fresh.slot == target
    assert device.check_tuning(guard, fresh, device.OP_VALUES, {"FF"})[1] is None
    assert driver.writes == [("SLOT", text)]


def test_entering_auto_in_standard_is_a_regular_switch(sysfs, tmp_path, driver):
    d, _hid, guard, clock, _e, change = _slot_change(
        sysfs, tmp_path, driver, 0, slot="1", mode="0")
    assert driver.writes == [("SLOT", b"auto")]
    _set(d, "SLOT", "auto\n")
    clock.now = 101.0
    assert change.poll() == device.CHANGE_CONFIRMED
    assert guard.release(change, folder=d, sample=device.sample_tuning(d)) is None
    assert not guard.busy
    fresh = _expect(guard, d)
    assert (fresh.slot, fresh.advanced) == (0, False)
    assert device.check_tuning(guard, fresh, device.OP_VALUES, {"FF"}) == (
        None, device.REFUSED_AUTO_READ_ONLY)


def test_auto_is_no_target_in_the_advanced_menu_of_a_model_not_listed(
        sysfs, tmp_path, driver, monkeypatch):
    """Switching to Auto in the Advanced menu only for a model listed
    (ADVANCED_AUTO_MODELS): none yet, so nothing opened; listed, the same
    wheelbase takes it as a regular switch. Standard's Auto isn't bound to
    it."""
    d, _hid = _base(sysfs, tmp_path, slot="2", mode="1")
    guard = device.TuningGuard()
    expected = _expect(guard, d)
    assert expected.auto is False
    assert device.check_tuning(guard, expected, device.OP_SLOT, {"SLOT"}, 0) == (
        None, device.REFUSED_VALUE)
    assert driver.opened == []
    with monkeypatch.context() as m:
        m.setattr(device, "ADVANCED_AUTO_MODELS", frozenset({"0EB7:0020"}))
        listed = _expect(guard, d)
        assert listed.auto is True
        # what was asked of the state before still isn't the listed one's
        assert device.check_tuning(guard, expected, device.OP_SLOT, {"SLOT"}, 0) == (
            None, device.REFUSED_VALUE)
        permit = _permit(guard, listed, device.OP_SLOT, {"SLOT"}, 0)
        change = device.SlotChange.start(permit, _Clock())
    assert driver.writes == [("SLOT", b"auto")]
    _set(d, "SLOT", "auto\n")
    assert change.poll() == device.CHANGE_CONFIRMED
    assert guard.release(change) is None
    assert _expect(guard, d).slot == 0
    # a model with another product id isn't offered it
    other, _ohid = _plug_new(sysfs, tmp_path, name="0003:0EB7:0E03.0005", slot="2")
    with monkeypatch.context() as m:
        m.setattr(device, "ADVANCED_AUTO_MODELS", frozenset({"0EB7:0020"}))
        guard2 = device.TuningGuard()
        assert _expect(guard2, other).auto is False


@pytest.mark.parametrize("mode", ["0", "1"])
def test_a_value_lock_survives_a_visit_to_auto(sysfs, tmp_path, driver, mode):
    """A failed value write holds values back until another slot or menu is
    read: switching to Auto and back to the slot it failed in lifts
    nothing (Auto is no way around it); the hold is not asked on Auto,
    which refuses values for its own reason."""
    slot = "1"
    d, _hid = _base(sysfs, tmp_path, slot=slot, mode=mode)
    guard, clock = device.TuningGuard(), _Clock()
    expected = _expect(guard, d)
    permit = _permit(guard, expected, attrs={"FF", "SEN"})
    driver.fail["SEN"] = errno.EIO
    result = device.write_tuning(permit, {"FF": 11, "SEN": 900})
    assert [n for n, _e in result.failed] == ["SEN"]
    driver.fail.clear()
    _values_refused(guard, d)
    # into Auto, regularly (Auto is a target in Standard; in Advanced of a
    # model listed)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(device, "ADVANCED_AUTO_MODELS", frozenset({"0EB7:0020"}))
        to_auto = device.SlotChange.start(
            _permit(guard, _expect(guard, d), device.OP_SLOT, {"SLOT"}, 0), clock)
    _set(d, "SLOT", "auto\n")
    assert to_auto.poll() == device.CHANGE_CONFIRMED
    assert guard.release(to_auto) is None
    on_auto = _expect(guard, d)
    assert device.check_tuning(guard, on_auto, device.OP_VALUES, {"FF"}) == (
        None, device.REFUSED_AUTO_READ_ONLY)
    # ... and back to the slot it failed in
    back = device.SlotChange.start(
        _permit(guard, on_auto, device.OP_SLOT, {"SLOT"}, int(slot)), clock)
    _set(d, "SLOT", f"{slot}\n")
    clock.now = 101.0
    assert back.poll() == device.CHANGE_CONFIRMED
    assert guard.release(back) is None
    _values_refused(guard, d)
    assert [n for n, _b in driver.writes] == ["FF", "SEN", "SLOT", "SLOT"]


# -- switching slot and tuning menu ------------------------------------------
def _slot_change(sysfs, tmp_path, driver, target, slot="1", mode="1"):
    d, hid = _base(sysfs, tmp_path, slot=slot, mode=mode)
    guard, clock = device.TuningGuard(), _Clock()
    expected = _expect(guard, d)
    permit = _permit(guard, expected, device.OP_SLOT, {"SLOT"}, target)
    change = device.SlotChange.start(permit, clock)
    return d, hid, guard, clock, expected, change


def test_slot_switch_confirmed(sysfs, tmp_path, no_center_opened, driver):
    d, _hid, guard, clock, expected, change = _slot_change(
        sysfs, tmp_path, driver, 3)
    assert driver.writes == [("SLOT", b"3")]
    assert change.state == device.CHANGE_WAITING and guard.busy
    # nothing else may be written meanwhile
    assert device.expect_tuning(guard, str(d), 5) == (None, device.REFUSED_BUSY)
    assert device.check_tuning(guard, expected, device.OP_VALUES, {"FF"}) == (
        None, device.REFUSED_BUSY)
    clock.now = 101.0
    assert change.poll() == device.CHANGE_WAITING     # still slot 1
    _set(d, "SLOT", "3\n")
    clock.now = 101.5
    assert change.poll() == device.CHANGE_CONFIRMED
    # confirmed, but held until the app lets it go with a new state read
    assert guard.busy
    assert device.expect_tuning(guard, str(d), 5) == (None, device.REFUSED_BUSY)
    assert guard.release(change) is None
    assert not guard.busy and guard.switches == 1
    assert _expect(guard, d).slot == 3
    # an action from before the switch never fits again
    assert device.check_tuning(guard, expected, device.OP_VALUES, {"FF"}) == (
        None, device.REFUSED_BUSY)
    assert driver.writes == [("SLOT", b"3")]


def test_slot_switch_to_auto_writes_auto(sysfs, tmp_path, driver):
    d, _hid, guard, _clock, _e, change = _slot_change(
        sysfs, tmp_path, driver, 0, mode="0")
    assert driver.writes == [("SLOT", b"auto")]
    _set(d, "SLOT", "auto\n")
    assert change.poll() == device.CHANGE_CONFIRMED
    assert guard.release(change) is None
    assert _expect(guard, d).slot == 0


def test_slot_switch_not_read_back_in_time(sysfs, tmp_path, driver):
    """No second write, no way back to slot 1; a report read back late
    changes nothing; no permit until the app lets the switch go."""
    d, _hid, guard, clock, _e, change = _slot_change(sysfs, tmp_path, driver, 3)
    clock.now = 101.9
    assert change.poll() == device.CHANGE_WAITING
    clock.now = 102.0
    assert change.poll() == device.CHANGE_TIMED_OUT
    assert guard.busy
    assert device.expect_tuning(guard, str(d), 5) == (None, device.REFUSED_BUSY)
    _set(d, "SLOT", "3\n")
    clock.now = 110.0
    assert change.poll() == device.CHANGE_TIMED_OUT
    assert guard.busy
    assert driver.writes == [("SLOT", b"3")]
    assert guard.release(change) is None
    assert _expect(guard, d).slot == 3
    assert driver.writes == [("SLOT", b"3")]


def test_slot_read_back_only_after_the_deadline_is_too_late(sysfs, tmp_path,
                                                            driver):
    d, _hid, guard, clock, _e, change = _slot_change(sysfs, tmp_path, driver, 3)
    _set(d, "SLOT", "3\n")
    clock.now = 102.0
    assert change.poll() == device.CHANGE_TIMED_OUT
    assert guard.busy


@pytest.mark.parametrize("name, text", [("SLOT", "4\n"), ("SLOT", "2\n"),
                                        ("advanced_mode", "0\n")])
def test_slot_switched_elsewhere(sysfs, tmp_path, driver, name, text):
    d, _hid, guard, _clock, _e, change = _slot_change(
        sysfs, tmp_path, driver, 3)
    _set(d, name, text)
    assert change.poll() == device.CHANGE_ELSEWHERE
    assert guard.busy
    assert driver.writes == [("SLOT", b"3")]
    assert guard.release(change) is None
    assert not guard.busy


@pytest.mark.parametrize("change_", ["slot not ready", "slot invalid",
                                     "mode invalid", "wheel_id", "no rim_id",
                                     "gone", "plugged in again"])
def test_slot_switch_aborted(sysfs, tmp_path, driver, change_):
    """Gone, replaced or unreadable: aborted, nothing written again; a
    new wheelbase gets no permit either until the app lets it go. Let go
    only for a new state read now: a wheelbase plugged in again is one;
    gone, unreadable or another interface keep it held."""
    d, hid, guard, _clock, _e, change = _slot_change(sysfs, tmp_path, driver, 3)
    _alter(tmp_path, d, hid, change_)
    assert change.poll() == device.CHANGE_ABORTED
    assert guard.busy
    assert device.expect_tuning(guard, str(d), 5) == (None, device.REFUSED_BUSY)
    assert change.poll() == device.CHANGE_ABORTED
    assert driver.writes == [("SLOT", b"3")]
    held = {"slot not ready": device.REFUSED_SLOT,
            "slot invalid": device.REFUSED_SLOT,
            "mode invalid": device.REFUSED_MODE,
            "wheel_id": device.REFUSED_INTERFACE,
            "no rim_id": device.REFUSED_INTERFACE,
            "gone": device.REFUSED_FOLDER,
            "plugged in again": None}[change_]
    assert guard.release(change) == held
    assert guard.busy == (held is not None)
    assert driver.writes == [("SLOT", b"3")]


def test_slot_switch_write_fails(sysfs, tmp_path, driver):
    """It may have switched all the same: unclear, no permit until let go,
    not tried again."""
    d, _hid = _base(sysfs, tmp_path)
    guard, clock = device.TuningGuard(), _Clock()
    permit = _permit(guard, _expect(guard, d), device.OP_SLOT, {"SLOT"}, 2)
    driver.fail["SLOT"] = errno.EIO
    change = device.SlotChange.start(permit, clock)
    assert change.state == device.CHANGE_NOT_WRITTEN and change.done
    assert [n for n, _e in change.result.failed] == ["SLOT"]
    assert guard.busy and guard.switches == 1
    clock.now = 110.0
    assert change.poll() == device.CHANGE_NOT_WRITTEN
    assert driver.writes == [("SLOT", b"2")]
    # the old slot read again is no new state
    assert guard.release(change) == device.REFUSED_UNCHANGED
    assert guard.busy
    _set(d, "SLOT", "2\n")
    assert guard.release(change) is None
    assert driver.writes == [("SLOT", b"2")]


def test_slot_switch_refused_writes_nothing(sysfs, tmp_path, driver):
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d), device.OP_SLOT, {"SLOT"}, 2)
    _set(d, "SLOT", "3\n")
    change = device.SlotChange.start(permit, _Clock())
    assert change.state == device.CHANGE_NOT_WRITTEN
    assert change.result.refused == (("SLOT", device.REFUSED_SLOT),)
    assert not guard.busy and guard.switches == 0
    assert driver.opened == []


def test_a_switch_needs_its_own_permit(sysfs, tmp_path, driver):
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    expected = _expect(guard, d)
    values = _permit(guard, expected, attrs={"FF"})
    slot = _permit(guard, expected, device.OP_SLOT, {"SLOT"}, 2)
    for cls, permit in ((device.SlotChange, values), (device.SlotChange, None),
                        (device.ModeChange, slot)):
        change = cls.start(permit, _Clock())
        assert change.state == device.CHANGE_NOT_WRITTEN
        assert change.result.refused and not change.result.written
    assert not guard.busy
    assert driver.opened == []


def test_release_only_the_switch_that_ended(sysfs, tmp_path, driver):
    d, _hid, guard, clock, _e, change = _slot_change(sysfs, tmp_path, driver, 3)
    other = device.SlotChange(change.permit)
    assert guard.release(change) == device.REFUSED_BUSY     # still waiting
    assert guard.release(None) == device.REFUSED_CHANGE
    assert guard.release(other) == device.REFUSED_CHANGE
    clock.now = 102.0
    assert change.poll() == device.CHANGE_TIMED_OUT
    _set(d, "SLOT", "3\n")                   # reported late
    assert guard.release(other) == device.REFUSED_CHANGE
    assert guard.release(change) is None
    assert guard.release(change) == device.REFUSED_CHANGE


def _mode_change(sysfs, tmp_path, driver, target, slot="1", mode="0"):
    d, hid = _base(sysfs, tmp_path, slot=slot, mode=mode)
    guard, clock = device.TuningGuard(), _Clock()
    expected = _expect(guard, d)
    permit = _permit(guard, expected, device.OP_MODE, {"advanced_mode"},
                     target)
    change = device.ModeChange.start(permit, clock)
    return d, hid, guard, clock, change


def test_mode_switch_written_once(sysfs, tmp_path, driver):
    """Read back late, but within the time: never asked again."""
    d, _hid, guard, clock, change = _mode_change(sysfs, tmp_path, driver, True)
    assert driver.writes == [("advanced_mode", b"1")]
    for now in (101.0, 102.0, 103.0, 104.0, 104.9):
        clock.now = now
        assert change.poll() == device.CHANGE_WAITING
        assert device.expect_tuning(guard, str(d), 5) == (
            None, device.REFUSED_BUSY)
    _set(d, "advanced_mode", "1\n")
    clock.now = 104.95
    assert change.poll() == device.CHANGE_CONFIRMED
    assert (change.slot, change.slot_changed, change.slot_permitted) == (
        1, False, True)
    assert guard.busy
    assert guard.release(change) is None
    assert not guard.busy
    expected = _expect(guard, d)
    assert (expected.advanced, expected.slot) == (True, 1)
    assert driver.writes == [("advanced_mode", b"1")]


def test_mode_switch_to_a_menu_without_the_slot(sysfs, tmp_path, driver):
    """Slot 3 isn't in the Standard menu: nothing may be written, nothing
    corrects it; it is chosen on the wheelbase."""
    d, _hid, guard, _clock, change = _mode_change(
        sysfs, tmp_path, driver, False, slot="3", mode="1")
    assert driver.writes == [("advanced_mode", b"0")]
    _set(d, "advanced_mode", "0\n")
    assert change.poll() == device.CHANGE_CONFIRMED
    assert (change.slot, change.slot_permitted) == (3, False)
    assert guard.release(change) == device.REFUSED_NOT_PERMITTED
    assert device.expect_tuning(guard, str(d), 5) == (
        None, device.REFUSED_BUSY)
    _set(d, "SLOT", "auto\n")           # chosen on the wheelbase
    assert guard.release(change) is None
    assert _expect(guard, d).slot == 0
    assert driver.writes == [("advanced_mode", b"0")]


@pytest.mark.parametrize("start_slot", ["2", "auto", "1"])
def test_standard_auto_to_advanced_auto_is_released(sysfs, tmp_path, driver, start_slot):
    """Auto is a valid state in the Advanced menu too: a switch to it is let
    go like any other once it is read back (it used to stay held until a
    slot was chosen on the wheelbase). Replaces the held-guard test of
    RT.4 (test_advanced_auto_waits_for_a_manual_slot)."""
    d, _hid = _base(sysfs, tmp_path, slot=start_slot)
    guard, clock = device.TuningGuard(), _Clock()
    expected = _expect(guard, d)
    to_standard = device.ModeChange.start(
        _permit(guard, expected, device.OP_MODE, {"advanced_mode"}, False), clock)
    _set(d, "advanced_mode", "0\n")
    _set(d, "SLOT", "auto\n")
    assert to_standard.poll() == device.CHANGE_CONFIRMED
    assert guard.release(to_standard) is None
    assert not guard.busy
    to_advanced = device.ModeChange.start(
        _permit(guard, _expect(guard, d), device.OP_MODE, {"advanced_mode"}, True), clock)
    _set(d, "advanced_mode", "1\n")
    assert to_advanced.poll() == device.CHANGE_CONFIRMED
    assert device.sample_tuning(d)[2:] == (0, True)
    assert (to_advanced.slot, to_advanced.slot_permitted) == (0, True)
    assert guard.busy and device.expect_tuning(guard, str(d), 5) == (
        None, device.REFUSED_BUSY)
    assert guard.release(to_advanced, folder=d, sample=device.sample_tuning(d)) is None
    assert not guard.busy
    fresh = _expect(guard, d)
    assert (fresh.slot, fresh.advanced) == (0, True)
    assert device.check_tuning(guard, fresh, device.OP_VALUES, {"FF"}) == (
        None, device.REFUSED_AUTO_READ_ONLY)
    assert driver.writes == [("advanced_mode", b"0"), ("advanced_mode", b"1")]


def test_advanced_auto_to_standard_auto_is_released(sysfs, tmp_path, driver):
    d, _hid = _base(sysfs, tmp_path, slot="auto", mode="1")
    guard, clock = device.TuningGuard(), _Clock()
    change = device.ModeChange.start(
        _permit(guard, _expect(guard, d), device.OP_MODE, {"advanced_mode"}, False), clock)
    assert guard.busy and driver.writes == [("advanced_mode", b"0")]
    assert change.poll() == device.CHANGE_WAITING
    assert guard.release(change) == device.REFUSED_BUSY      # still waiting
    _set(d, "advanced_mode", "0\n")
    assert change.poll() == device.CHANGE_CONFIRMED
    assert (change.slot, change.slot_changed, change.slot_permitted) == (0, False, True)
    assert guard.release(change) is None
    fresh = _expect(guard, d)
    assert (fresh.slot, fresh.advanced) == (0, False)
    assert driver.writes == [("advanced_mode", b"0")]


@pytest.mark.parametrize(("observed_slot", "now", "state"), [
    (2, 101.0, device.CHANGE_CONFIRMED),
    (2, 102.0, device.CHANGE_TIMED_OUT),
    (1, 101.0, device.CHANGE_ELSEWHERE),
    (0, 102.0, device.CHANGE_TIMED_OUT),
])
def test_slot_from_advanced_auto_is_a_regular_single_write(
        sysfs, tmp_path, driver, observed_slot, now, state):
    """From Advanced Auto a manual slot is chosen with the regular
    expectation, permit and switch: one write, held until a new state is
    read. What RT.4's special permit did (test_advanced_auto_app_slot_is_a_
    single_write) is this."""
    d, _hid, guard, clock, mode = _mode_change(sysfs, tmp_path, driver, True, slot="auto")
    _set(d, "advanced_mode", "1\n")
    assert mode.poll() == device.CHANGE_CONFIRMED
    assert guard.release(mode) is None
    expected = _expect(guard, d)
    assert (expected.slot, expected.advanced) == (0, True)
    for invalid in (0, 6, True, "2", None, -1):
        assert device.check_tuning(guard, expected, device.OP_SLOT, {"SLOT"},
                                   invalid) == (None, device.REFUSED_VALUE)
    permit = _permit(guard, expected, device.OP_SLOT, {"SLOT"}, 2)
    assert device.write_tuning(permit, {"FF": 40}).refused
    assert device.write_tuning(permit, {"SLOT": 1}).refused
    change = device.SlotChange.start(permit, clock)
    assert guard.busy and guard.change is change
    assert device.revalidate(permit) == device.REFUSED_SPENT
    assert device.check_tuning(guard, expected, device.OP_SLOT, {"SLOT"}, 1) == (
        None, device.REFUSED_BUSY)
    _set(d, "SLOT", f"{observed_slot}\n" if observed_slot else "auto\n")
    clock.now = now
    assert change.poll() == state
    if not observed_slot:
        assert guard.release(change) == device.REFUSED_UNCHANGED
        _set(d, "SLOT", "2\n")
        assert change.poll() == state
    assert guard.release(change, folder=d, sample=device.sample_tuning(d)) is None
    assert driver.writes == [("advanced_mode", b"1"), ("SLOT", b"2")]


@pytest.mark.parametrize("change_", ["slot", "mode", "identity", "interface"])
def test_a_permit_from_advanced_auto_goes_stale(
        sysfs, tmp_path, driver, monkeypatch, change_):
    """The permit to leave Advanced Auto is an ordinary one: another state
    seen, another folder or another interface before the write refuse it,
    nothing is opened to write, nothing is held."""
    d, _hid = _base(sysfs, tmp_path, slot="auto")
    guard, clock = device.TuningGuard(), _Clock()
    permit = _permit(guard, _expect(guard, d), device.OP_SLOT, {"SLOT"}, 2)
    with monkeypatch.context():
        if change_ in ("slot", "mode"):
            attr = "SLOT" if change_ == "slot" else "advanced_mode"
            _set(d, attr, "1\n" if change_ == "slot" else "0\n")
            guard.observe(d)
            _set(d, attr, "auto\n" if change_ == "slot" else "1\n")
        elif change_ == "identity":
            _replug(tmp_path, d)
        else:
            (d / device.CENTER).rename(d / "was-center")
        refused = device.SlotChange.start(permit, clock)
    assert refused.result.refused and not refused.result.attempted
    assert not guard.busy
    assert device.revalidate(permit) == device.REFUSED_SPENT
    assert driver.writes == [] and driver.opened == []


def test_advanced_auto_observed_at_start_is_a_valid_state(sysfs, tmp_path, driver):
    """An Advanced menu found on Auto (the app started there, or the wheel
    was set to it) is read, bound and switched from like any state; only
    its values are never written. It used to be refused as a slot the menu
    doesn't offer, with a guard held after Standard to Advanced."""
    d, _hid = _base(sysfs, tmp_path, slot="auto")
    guard = device.TuningGuard()
    assert device.sample_tuning(d)[2:] == (0, True)
    expected, why = device.expect_tuning(guard, str(d), 5)
    assert why is None
    assert (expected.slot, expected.advanced) == (0, True)
    assert device.check_tuning(guard, expected, device.OP_VALUES, {"FF"}) == (
        None, device.REFUSED_AUTO_READ_ONLY)
    assert device.check_tuning(guard, expected, device.OP_MODE,
                               {"advanced_mode"}, False)[1] is None
    assert device.check_tuning(guard, expected, device.OP_SLOT, {"SLOT"}, 3)[1] is None
    for name in ("can_recover_slot", "check_slot_recovery", "_auto_recovery_state"):
        assert not hasattr(device, name), name
    assert "recovery" not in {f.name for f in dataclasses.fields(device.TuningPermit)}
    assert driver.writes == [] and driver.opened == []


def test_advanced_auto_rechecks_context_at_the_write(sysfs, tmp_path, driver):
    """The wheelbase switches menu between permit and write: the regular
    check right before the write refuses it (REFUSED_MODE); nothing opened."""
    d, _hid = _base(sysfs, tmp_path, slot="auto")
    guard, clock = device.TuningGuard(), _Clock()
    permit = _permit(guard, _expect(guard, d), device.OP_SLOT, {"SLOT"}, 2)
    _set(d, "advanced_mode", "0\n")
    refused = device.SlotChange.start(permit, clock)
    assert refused.result.refused == (("SLOT", device.REFUSED_MODE),)
    assert not refused.result.attempted and not guard.busy
    assert driver.writes == [] and driver.opened == []


def test_advanced_auto_slot_write_failure_keeps_guard_held(sysfs, tmp_path, driver):
    d, _hid = _base(sysfs, tmp_path, slot="auto")
    guard, clock = device.TuningGuard(), _Clock()
    permit = _permit(guard, _expect(guard, d), device.OP_SLOT, {"SLOT"}, 2)
    driver.fail["SLOT"] = errno.EIO
    change = device.SlotChange.start(permit, clock)
    assert change.result.attempted == ("SLOT",)
    assert change.state == device.CHANGE_NOT_WRITTEN
    assert guard.busy and guard.change is change
    assert device.expect_tuning(guard, str(d), 5) == (None, device.REFUSED_BUSY)
    assert guard.release(change) == device.REFUSED_UNCHANGED
    _set(d, "SLOT", "1\n")
    sample = device.sample_tuning(d)
    _set(d, "SLOT", "2\n")
    assert guard.release(change, folder=d, sample=sample) == device.REFUSED_GENERATION
    assert guard.change is change
    _set(d, "SLOT", "1\n")
    assert guard.release(change, folder=d, sample=sample) is None
    assert driver.writes == [("SLOT", b"2")]


@pytest.mark.parametrize("state, reason", [
    (("6", "1"), device.REFUSED_SLOT),          # the driver switches to 1-5 only
    (("3", "0"), device.REFUSED_NOT_PERMITTED),  # Standard has Auto and Custom
    (("2", "0"), device.REFUSED_NOT_PERMITTED),
    (("-1", "1"), device.REFUSED_SLOT),
    (("0", "1"), device.REFUSED_SLOT),
    (("1", "2"), device.REFUSED_MODE),
    (("x", "0"), device.REFUSED_SLOT),
])
def test_release_stays_held_for_a_state_that_isnt_valid(
        sysfs, tmp_path, driver, state, reason):
    """Auto is valid; every other state a menu doesn't have, unreadable or
    unstable still holds the switch (nothing written, no permit)."""
    d, _hid, guard, _clock, _e, change = _slot_change(sysfs, tmp_path, driver, 3)
    slot, mode = state
    _set(d, "SLOT", f"{slot}\n")
    _set(d, "advanced_mode", f"{mode}\n")
    change.poll()
    assert guard.release(change) == reason
    assert guard.busy
    assert device.expect_tuning(guard, str(d), 5) == (None, device.REFUSED_BUSY)
    assert driver.writes == [("SLOT", b"3")]


def test_mode_switch_not_read_back_in_time(sysfs, tmp_path, driver):
    d, _hid, guard, clock, change = _mode_change(sysfs, tmp_path, driver, True)
    clock.now = 105.0
    assert change.poll() == device.CHANGE_TIMED_OUT
    _set(d, "advanced_mode", "1\n")
    clock.now = 120.0
    assert change.poll() == device.CHANGE_TIMED_OUT
    assert guard.busy
    assert driver.writes == [("advanced_mode", b"1")]
    assert guard.release(change) is None


@pytest.mark.parametrize("change_", ["gone", "plugged in again",
                                     "slot not ready"])
def test_mode_switch_aborted(sysfs, tmp_path, driver, change_):
    d, hid, guard, _clock, change = _mode_change(sysfs, tmp_path, driver, True)
    _alter(tmp_path, d, hid, change_)
    assert change.poll() == device.CHANGE_ABORTED
    assert guard.busy
    assert driver.writes == [("advanced_mode", b"1")]


def test_no_mode_switch_while_the_slot_isnt_ready(sysfs, tmp_path, driver):
    d, _hid = _base(sysfs, tmp_path, slot="-1", mode="0")
    guard = device.TuningGuard()
    assert device.expect_tuning(guard, str(d), 5) == (None, device.REFUSED_SLOT)
    assert driver.opened == []


# -- a switch of the slot elsewhere while switching the menu -----------------
def test_mode_switch_with_the_slot_switched_elsewhere(sysfs, tmp_path, driver):
    """The slot reported switched, the menu not: switched elsewhere; held
    until a new state is read, nothing written again."""
    d, _hid, guard, _clock, change = _mode_change(sysfs, tmp_path, driver, True)
    _set(d, "SLOT", "auto\n")
    assert change.poll() == device.CHANGE_ELSEWHERE
    assert change.poll() == device.CHANGE_ELSEWHERE
    assert guard.busy
    assert guard.release(change) is None
    assert _expect(guard, d).slot == 0
    assert driver.writes == [("advanced_mode", b"1")]


def test_mode_switch_confirmed_with_another_slot(sysfs, tmp_path, driver):
    d, _hid, guard, _clock, change = _mode_change(sysfs, tmp_path, driver, True)
    _set(d, "SLOT", "2\n")
    _set(d, "advanced_mode", "1\n")
    assert change.poll() == device.CHANGE_CONFIRMED
    assert (change.slot, change.slot_changed, change.slot_permitted) == (
        2, True, True)
    assert guard.release(change) is None


# -- letting a switch go only for a new state --------------------------------
@pytest.mark.parametrize("op", ["slot", "mode"])
def test_no_release_with_the_old_state_after_a_switch(sysfs, tmp_path, driver,
                                                      op):
    """Timed out with slot and menu read as before: no new state, held;
    nothing written again."""
    if op == "slot":
        d, _hid, guard, clock, expected, change = _slot_change(
            sysfs, tmp_path, driver, 3)
    else:
        d, _hid, guard, clock, change = _mode_change(sysfs, tmp_path, driver,
                                                     True)
        expected = change.permit.expectation
    clock.now = 110.0
    assert change.poll() == device.CHANGE_TIMED_OUT
    assert guard.release(change) == device.REFUSED_UNCHANGED
    assert guard.release(change) == device.REFUSED_UNCHANGED
    assert guard.busy
    assert device.check_tuning(guard, expected, device.OP_VALUES, {"FF"}) == (
        None, device.REFUSED_BUSY)
    assert len(driver.writes) == 1


def test_no_release_after_gone_and_back(sysfs, tmp_path, driver):
    """Confirmed, then gone and back with the same identity: that proves
    nothing, held."""
    d, _hid, guard, _clock, _e, change = _slot_change(sysfs, tmp_path, driver, 3)
    _set(d, "SLOT", "3\n")
    assert change.poll() == device.CHANGE_CONFIRMED
    gone = d.with_name(d.name + ".away")
    os.rename(d, gone)
    guard.generation(str(d))
    os.rename(gone, d)
    assert guard.release(change) == device.REFUSED_GENERATION
    assert guard.busy
    assert driver.writes == [("SLOT", b"3")]


def test_a_late_report_after_release_changes_nothing(sysfs, tmp_path, driver):
    d, _hid, guard, clock, _e, change = _slot_change(sysfs, tmp_path, driver, 3)
    clock.now = 102.0
    assert change.poll() == device.CHANGE_TIMED_OUT
    _set(d, "SLOT", "4\n")                  # chosen on the wheelbase
    assert guard.release(change) is None
    _set(d, "SLOT", "3\n")                  # the switch reported late
    clock.now = 120.0
    assert change.poll() == device.CHANGE_TIMED_OUT
    assert not guard.busy
    assert device.revalidate(change.permit) == device.REFUSED_SPENT
    assert _expect(guard, d).slot == 3
    assert driver.writes == [("SLOT", b"3")]


def test_release_by_another_guard(sysfs, tmp_path, driver):
    d, _hid, guard, _clock, _e, change = _slot_change(sysfs, tmp_path, driver, 3)
    _set(d, "SLOT", "3\n")
    assert change.poll() == device.CHANGE_CONFIRMED
    other = device.TuningGuard()
    assert other.release(change) == device.REFUSED_CHANGE
    assert guard.busy and not other.busy
    assert guard.release(change) is None


# -- a switch held while the wheelbase is plugged in again (N1) ---------------
NEW = "0003:0EB7:0020.0006"


def _unplug(tmp_path, d):
    """The wheelbase unplugged: its tuning folder goes (moved out of the
    fake sysfs: nothing finds it there any more)."""
    away = tmp_path / "unplugged"
    away.mkdir(exist_ok=True)
    os.rename(d, away / d.name)


def _plug_new(sysfs, tmp_path, name=NEW, slot="1", mode="1"):
    """Plugged in again: a tuning folder under a new name, with a new HID
    folder, the interface of 0.3.0 and its settings."""
    return _tuning(sysfs, tmp_path, name=name, SLOT=slot, advanced_mode=mode,
                   RESET=0, **dict.fromkeys(VALUES, 0))


def _held(sysfs, tmp_path, driver, op):
    """A switch written and held: (folder, guard, expectation, switch)."""
    if op == "slot":
        d, _hid, guard, _clock, expected, change = _slot_change(
            sysfs, tmp_path, driver, 3)
    else:
        d, _hid, guard, _clock, change = _mode_change(sysfs, tmp_path, driver,
                                                      True)
        expected = change.permit.expectation
    assert guard.busy and len(driver.writes) == 1
    return d, guard, expected, change


@pytest.mark.parametrize("op", ["slot", "menu"])
def test_rumble_and_leds_stay_usable_while_a_switch_is_held(
        sysfs, tmp_path, no_center_opened, driver, op):
    """C18: rumble and LEDs aren't the guard's: written while it holds a
    switch, each once; the switch stays held, nothing of the tuning
    folder written for them."""
    d, guard, _expected, _change = _held(sysfs, tmp_path, driver, op)
    rumble = tmp_path / "hid" / "0003:0EB7:183B.0001" / "rumble"
    led = tmp_path / "leds" / "0003:0EB7:0020.0005::RPM1" / "brightness"
    for p in (rumble, led):
        p.parent.mkdir(parents=True)
        p.write_text("0")
    before = _contents(d)
    assert device.write_values({str(rumble): 0x10203, str(led): 1}) == []
    assert rumble.read_text() == str(0x10203) and led.read_text() == "1"
    assert guard.busy and len(driver.writes) == 1
    assert _contents(d) == before


@pytest.mark.parametrize("op", ["slot", "mode"])
def test_release_after_plugged_in_again_under_another_name(sysfs, tmp_path,
                                                           driver, op):
    """The folder of the switch gone, the one found now set up anew: let
    go, nothing written; nothing from before fits or is resumed."""
    d, guard, expected, change = _held(sysfs, tmp_path, driver, op)
    writes, opened = list(driver.writes), list(driver.opened)
    _unplug(tmp_path, d)
    assert change.poll() == device.CHANGE_ABORTED
    assert guard.release(change) == device.REFUSED_FOLDER      # none given
    new, _nhid = _plug_new(sysfs, tmp_path)
    assert device.find_device_path() == str(new)
    assert device.expect_tuning(guard, str(new), 5) == (None,
                                                        device.REFUSED_BUSY)
    assert guard.release(change, str(d)) == device.REFUSED_FOLDER
    assert guard.busy
    assert guard.release(change, str(new)) is None
    assert not guard.busy
    assert guard.release(change, str(new)) == device.REFUSED_CHANGE
    assert device.check_tuning(guard, expected, device.OP_VALUES, {"FF"}) == (
        None, device.REFUSED_BUSY)
    assert device.revalidate(change.permit) == device.REFUSED_SPENT
    fresh = _expect(guard, new)
    assert fresh.identity != expected.identity
    assert fresh.generation > expected.generation
    assert device.check_tuning(guard, fresh, device.OP_VALUES, {"FF"})[1] is None
    assert (driver.writes, driver.opened) == (writes, opened)


@pytest.mark.parametrize("which", ["not found now", "outside the sysfs",
                                   "not there", "nothing found",
                                   "the same folder moved"])
def test_no_release_for_a_folder_not_found_now(sysfs, tmp_path, driver, which):
    """Only the folder find_device_path() finds now counts, and only one
    made anew: another one, one elsewhere, none, or the old folder under
    another name keep the switch held."""
    d, guard, _expected, change = _held(sysfs, tmp_path, driver, "slot")
    writes = list(driver.writes)
    if which == "the same folder moved":
        os.rename(d, d.with_name(NEW))
        folder = d.with_name(NEW)
    else:
        _unplug(tmp_path, d)
    # The switch has ended before release() is asked: its folder is gone
    # (unplugged or moved), read back it is aborted. A switch still
    # waiting is held back by release() first (REFUSED_BUSY).
    assert change.poll() == device.CHANGE_ABORTED
    assert change.done
    if which == "not found now":
        _plug_new(sysfs, tmp_path)
        folder, _h = _plug_new(sysfs, tmp_path, name=NEW + "1")
        (folder / "FF").unlink()        # the other one is found first
    elif which in ("outside the sysfs", "nothing found"):
        if which == "outside the sysfs":
            _plug_new(sysfs, tmp_path)
        made, _h = _plug_new(sysfs, tmp_path, name=NEW + "2")
        folder = tmp_path / "elsewhere" / made.name
        folder.parent.mkdir()
        os.rename(made, folder)
    elif which == "not there":
        _plug_new(sysfs, tmp_path)
        folder = tmp_path / "ftec_tuning" / "nothing"
    if which == "the same folder moved":
        # The old folder under another name is found, and still refused
        assert device.find_device_path() == str(folder)
    else:
        assert device.find_device_path() != str(folder)
    expected = (device.REFUSED_IDENTITY if which == "the same folder moved"
                else device.REFUSED_FOLDER)
    assert guard.release(change, str(folder)) == expected
    assert guard.busy
    assert driver.writes == writes


@pytest.mark.parametrize("change_, reason", [
    ("no CENTER", device.REFUSED_INTERFACE),
    ("wheel_id", device.REFUSED_INTERFACE),
    ("no rim_id", device.REFUSED_INTERFACE),
    ("slot not ready", device.REFUSED_SLOT),
    ("slot invalid", device.REFUSED_SLOT),
    ("mode invalid", device.REFUSED_MODE),
    ("slot 3 in Standard", device.REFUSED_NOT_PERMITTED),
    ("slot 6 in Advanced", device.REFUSED_SLOT),
])
def test_no_release_for_an_unfit_new_folder(sysfs, tmp_path, driver, change_,
                                            reason):
    """A new folder with another interface, a slot or menu not ready, or
    a slot the menu doesn't have: held, nothing written."""
    d, guard, _expected, change = _held(sysfs, tmp_path, driver, "slot")
    writes = list(driver.writes)
    _unplug(tmp_path, d)
    # The switch has ended (its folder is gone) before release() is asked
    assert change.poll() == device.CHANGE_ABORTED
    assert change.done
    new, nhid = _plug_new(sysfs, tmp_path)
    _alter(tmp_path, new, nhid, change_)
    assert guard.release(change, str(new)) == reason
    assert guard.busy
    assert device.expect_tuning(guard, str(new), 5) == (None,
                                                        device.REFUSED_BUSY)
    assert driver.writes == writes


@pytest.mark.parametrize("failure", ["identity unreadable", "looking denied"])
def test_no_release_while_the_old_folder_cant_be_looked_at(sysfs, tmp_path,
                                                           driver, monkeypatch,
                                                           failure):
    """A folder that can't be looked at is no proof that it is gone: held,
    also with a fit new folder found; nothing written."""
    d, guard, expected, change = _held(sysfs, tmp_path, driver, "slot")
    writes = list(driver.writes)
    old = expected.folder
    if failure == "looking denied":
        _unplug(tmp_path, d)
        # Ended before looking is denied: its folder is gone, read back
        # it is aborted
        assert change.poll() == device.CHANGE_ABORTED
        assert change.done
    new, _nhid = _plug_new(sysfs, tmp_path)
    with monkeypatch.context() as m:
        m.setattr(device, "find_device_path", lambda: str(new))
        if failure == "identity unreadable":
            real_identity = device.tuning_identity
            m.setattr(device, "tuning_identity",
                      lambda f: None if f and os.path.realpath(f) == old
                      else real_identity(f))
            # Read back with the old folder unreadable the switch is
            # aborted: it has ended, the folder itself is still there
            assert change.poll() == device.CHANGE_ABORTED
            assert change.done
        else:
            real_lstat = os.lstat

            def lstat(path, *args, **kwargs):
                if os.fsdecode(path) == old:
                    raise PermissionError(errno.EACCES, "denied", path)
                return real_lstat(path, *args, **kwargs)
            m.setattr(os, "lstat", lstat)
        assert guard.release(change, str(new)) == device.REFUSED_FOLDER
        assert guard.busy
    assert driver.writes == writes
    # looked at again: the old folder unreadable and back proves nothing
    # (another generation), the old folder gone lets go for the new one
    after = (device.REFUSED_GENERATION if failure == "identity unreadable"
             else None)
    assert guard.release(change, str(new)) == after


def test_a_new_folder_counts_only_once_the_old_one_is_gone(sysfs, tmp_path,
                                                           driver):
    """While the folder of the switch is there it alone counts: another
    one found meanwhile lets nothing go."""
    d, guard, _expected, change = _held(sysfs, tmp_path, driver, "slot")
    change._clock = lambda: 200.0
    assert change.poll() == device.CHANGE_TIMED_OUT
    new, _nhid = _plug_new(sysfs, tmp_path)
    (d / "FF").unlink()                 # the new one is found
    assert device.find_device_path() == str(new)
    assert guard.release(change, str(new)) == device.REFUSED_UNCHANGED
    assert guard.busy
    assert len(driver.writes) == 1


def test_value_lock_stays_with_the_old_identity_after_reconnect(sysfs, tmp_path,
                                                                driver):
    """A value write failed, then a slot switch, then plugged in again:
    the switch is let go for the new folder, the lock stays with the old
    identity (a permit from before stays refused), the new identity has
    none; nothing written meanwhile."""
    d, _hid, guard, spare = _locked(sysfs, tmp_path, driver)
    old = _expect(guard, d)
    permit = _permit(guard, old, device.OP_SLOT, {"SLOT"}, 3)
    change = device.SlotChange.start(permit, _Clock())
    assert change.state == device.CHANGE_WAITING and guard.busy
    writes = list(driver.writes)
    _unplug(tmp_path, d)
    new, _nhid = _plug_new(sysfs, tmp_path, slot="2")
    assert change.poll() == device.CHANGE_ABORTED
    assert guard.release(change, str(new)) is None
    assert old.identity in guard._locks
    assert device.revalidate(spare) is not None
    fresh = _expect(guard, new)
    assert device.check_tuning(guard, fresh, device.OP_VALUES, {"FF"})[1] is None
    assert driver.writes == writes


# -- value writes held back after one failed ---------------------------------
def _locked(sysfs, tmp_path, driver, failure="EIO", slot="2"):
    """A value write that failed as failure tells, from write() on: FF
    written, SEN failed. Returns the folder, its HID folder, the guard and
    a permit for FF given before the failure."""
    d, hid = _base(sysfs, tmp_path, slot=slot)
    guard = device.TuningGuard()
    expected = _expect(guard, d)
    spare = _permit(guard, expected, attrs={"FF"})
    permit = _permit(guard, expected, attrs={"FF", "SEN"})
    if failure == "short write":
        driver.short.add("SEN")
    elif failure == "close":
        driver.close_fail.add("SEN")
    else:
        driver.fail["SEN"] = getattr(errno, failure)
    result = device.write_tuning(permit, {"FF": 11, "SEN": 900})
    assert result.written == ("FF",)
    assert [n for n, _e in result.failed] == ["SEN"]
    assert result.attempted == ("FF", "SEN")
    driver.fail.clear()
    driver.short.clear()
    driver.close_fail.clear()
    return d, hid, guard, spare


def _values_refused(guard, d, reason=device.REFUSED_LOCKED):
    expected = _expect(guard, d)
    assert device.check_tuning(guard, expected, device.OP_VALUES, {"FF"}) == (
        None, reason)
    return expected


@pytest.mark.parametrize("failure", ["EIO", "EINVAL", "ENODEV", "short write",
                                     "close"])
def test_a_failed_value_write_holds_values_back(sysfs, tmp_path, driver,
                                                 failure):
    """The driver may keep the failed value in its copy and send it with
    the next value write: no value write is allowed, nothing more is
    opened to write."""
    d, _hid, guard, spare = _locked(sysfs, tmp_path, driver, failure)
    opened = len(driver.opened)
    _values_refused(guard, d)
    assert device.revalidate(spare) == device.REFUSED_LOCKED
    result = device.write_tuning(spare, {"FF": 1})
    assert result.refused == (("FF", device.REFUSED_LOCKED),)
    assert len(driver.opened) == opened
    assert driver.open_fds == {}


@pytest.mark.parametrize("failure", ["open denied", "missing",
                                     "not a plain file"])
def test_a_write_refused_before_write_holds_nothing_back(
        sysfs, tmp_path, monkeypatch, driver, failure):
    """Nothing reached the driver: values may be written as before."""
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d), attrs={"FF"})
    with monkeypatch.context() as m:
        if failure == "open denied":
            driver.deny_open.add("FF")
        elif failure == "missing":
            (d / "FF").unlink()
        else:
            real_fstat = os.fstat

            def fstat(fd):
                if driver.open_fds.get(fd) == "FF":
                    return SimpleNamespace(st_mode=stat.S_IFCHR | 0o666)
                return real_fstat(fd)
            m.setattr(os, "fstat", fstat)
        result = device.write_tuning(permit, {"FF": 1})
    assert not result.written and result.attempted == ()
    assert driver.writes == []
    driver.deny_open.clear()
    again = _permit(guard, _expect(guard, d), attrs={"SEN"})
    assert device.write_tuning(again, {"SEN": 2}).written == ("SEN",)


def test_read_back_of_the_failed_value_lifts_nothing(sysfs, tmp_path, driver):
    """The value read back as written, the same slot and menu, a new
    expectation, permit or generation: still held back."""
    d, _hid, guard, _spare = _locked(sysfs, tmp_path, driver)
    assert (d / "SEN").read_bytes().startswith(b"900")
    _values_refused(guard, d)
    _values_refused(guard, d)
    away = d.with_name(d.name + ".away")
    os.rename(d, away)
    old = guard.generation(str(d))
    os.rename(away, d)
    assert guard.generation(str(d)) > old
    expected = _values_refused(guard, d)
    assert device.check_tuning(guard, expected, device.OP_SLOT, {"SLOT"},
                               3)[1] is None
    assert [n for n, _b in driver.writes] == ["FF", "SEN"]


def test_no_way_past_the_value_lock(sysfs, tmp_path, driver):
    """Neither a permit from before nor a copy of it nor one made by
    hand."""
    d, _hid, guard, spare = _locked(sysfs, tmp_path, driver)
    expected = _expect(guard, d)
    for permit in (spare, copy.copy(spare), copy.deepcopy(spare),
                   device.TuningPermit(guard, expected, device.OP_VALUES,
                                       frozenset({"FF"}))):
        result = device.write_tuning(permit, {"FF": 1})
        assert result.refused and not result.written
    assert [n for n, _b in driver.writes] == ["FF", "SEN"]


@pytest.mark.parametrize("how", ["slot", "menu", "plugged in again"])
def test_the_value_lock_lifted_by_a_new_state(sysfs, tmp_path, driver, how):
    """Another slot or menu can only come with a report of the wheelbase,
    which replaces the driver's copy; a wheelbase plugged in again starts
    with a new one."""
    d, hid, guard, _spare = _locked(sysfs, tmp_path, driver, slot="1")
    if how == "slot":
        _set(d, "SLOT", "3\n")
    elif how == "menu":
        _set(d, "advanced_mode", "0\n")
    else:
        _replug(tmp_path, d)
    permit = _permit(guard, _expect(guard, d), attrs={"FF"})
    assert device.write_tuning(permit, {"FF": 5}).written == ("FF",)
    assert [n for n, _b in driver.writes] == ["FF", "SEN", "FF"]


@pytest.mark.parametrize("op", ["slot", "menu"])
def test_switching_stays_allowed_under_the_value_lock(sysfs, tmp_path, driver,
                                                      op):
    """The driver sends a switch from a buffer of its own: allowed under
    the lock, written once; the switch read back lifts it."""
    d, _hid, guard, _spare = _locked(sysfs, tmp_path, driver, slot="1")
    expected = _values_refused(guard, d)
    if op == "slot":
        permit = _permit(guard, expected, device.OP_SLOT, {"SLOT"}, 4)
        change = device.SlotChange.start(permit, _Clock())
        _set(d, "SLOT", "4\n")
    else:
        permit = _permit(guard, expected, device.OP_MODE, {"advanced_mode"},
                         False)
        change = device.ModeChange.start(permit, _Clock())
        _set(d, "advanced_mode", "0\n")
    assert change.poll() == device.CHANGE_CONFIRMED
    assert guard.release(change) is None
    values = _permit(guard, _expect(guard, d), attrs={"FF"})
    assert device.write_tuning(values, {"FF": 5}).written == ("FF",)
    switch = "SLOT" if op == "slot" else "advanced_mode"
    assert [n for n, _b in driver.writes] == ["FF", "SEN", switch, "FF"]


def _write_with(monkeypatch, driver, permit, values, before):
    """write_tuning() with before() called right before the bytes for SEN
    reach the driver."""
    inner = os.write

    def write(fd, data):
        if driver.open_fds.get(fd) == "SEN":
            before()
        return inner(fd, data)
    with monkeypatch.context() as m:
        m.setattr(os, "write", write)
        return device.write_tuning(permit, values)


def test_the_value_lock_is_bound_to_the_state_after_the_failure(
        sysfs, tmp_path, monkeypatch, driver):
    """A report came in between checking and the failed write: the slot
    it brought lifts nothing, only a later one does."""
    d, _hid = _base(sysfs, tmp_path, slot="2")
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d), attrs={"FF", "SEN"})
    driver.fail["SEN"] = errno.EIO
    result = _write_with(monkeypatch, driver, permit, {"FF": 1, "SEN": 2},
                         lambda: _set(d, "SLOT", "3\n"))
    assert [n for n, _e in result.failed] == ["SEN"]
    _values_refused(guard, d)
    _set(d, "SLOT", "4\n")
    assert _permit(guard, _expect(guard, d), attrs={"FF"})


@pytest.mark.parametrize("kind", ["unreadable after", "raised"])
def test_the_value_lock_without_a_state_to_bind_to(sysfs, tmp_path,
                                                   monkeypatch, driver, kind):
    """Slot unreadable right after the failure, or write() raised and
    never returned: no state to tell a new one from; only a wheelbase
    plugged in again is free of it."""
    d, _hid = _base(sysfs, tmp_path, slot="2")
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d), attrs={"FF", "SEN"})
    if kind == "unreadable after":
        driver.fail["SEN"] = errno.EIO
        _write_with(monkeypatch, driver, permit, {"FF": 1, "SEN": 2},
                    lambda: _set(d, "SLOT", "-1\n"))
    else:
        def boom():
            raise RuntimeError("write() went wrong")
        with pytest.raises(RuntimeError):
            _write_with(monkeypatch, driver, permit, {"FF": 1, "SEN": 2},
                        boom)
    assert driver.open_fds == {}
    for slot in ("3\n", "2\n", "4\n"):
        _set(d, "SLOT", slot)
        _values_refused(guard, d)
    _replug(tmp_path, d)
    assert _permit(guard, _expect(guard, d), attrs={"FF"})


# -- writing only to the folder and file looked at ---------------------------
def test_write_tuning_refuses_a_file_swapped_after_looking(
        sysfs, tmp_path, monkeypatch, driver):
    """Another plain file put in its place after lstat(): opened, not
    written, the batch ends; nothing reached the driver, nothing held
    back."""
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d), attrs={"FF", "SEN"})
    real_lstat = os.lstat
    swapped = []

    def lstat(path, *args, **kwargs):
        st = real_lstat(path, *args, **kwargs)
        if os.fsdecode(path) == "FF" and not swapped:
            swapped.append(True)
            (d / "FF.new").write_text("0\n")
            os.replace(d / "FF.new", d / "FF")
        return st
    with monkeypatch.context() as m:
        m.setattr(os, "lstat", lstat)
        result = device.write_tuning(permit, {"FF": 7, "SEN": 8})
    assert swapped
    assert result.failed == (("FF", "not the file looked at"),)
    assert result.not_tried == ("SEN",) and result.attempted == ()
    assert driver.writes == [] and driver.open_fds == {}
    assert (d / "FF").read_text() == "0\n"
    again = _permit(guard, _expect(guard, d), attrs={"FF"})
    assert device.write_tuning(again, {"FF": 1}).written == ("FF",)


@pytest.mark.parametrize("kind, reason", [
    ("folder", device.REFUSED_IDENTITY),
    ("link", device.REFUSED_FOLDER),
])
def test_write_tuning_refuses_a_folder_swapped_before_opening(
        sysfs, tmp_path, monkeypatch, driver, kind, reason):
    """The folder replaced after the check, right before it is opened:
    another folder isn't the one looked at, a link isn't followed."""
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d), attrs={"FF", "SEN"})
    folder = os.path.realpath(d)
    old = d.with_name(d.name + ".old")
    inner = os.open
    swapped = []

    def opener(path, flags, *args, **kwargs):
        if (flags & os.O_DIRECTORY and not swapped
                and os.fsdecode(os.fspath(path)) == folder):
            swapped.append(True)
            if kind == "folder":
                _replug(tmp_path, d)
            else:
                os.rename(d, old)
                d.symlink_to(old)
        return inner(path, flags, *args, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(os, "open", opener)
        result = device.write_tuning(permit, {"FF": 7, "SEN": 8})
    assert swapped
    assert result.refused == (("FF", reason),)
    assert result.not_tried == ("SEN",)
    assert driver.opened == [] and driver.writes == []


def test_write_tuning_stays_in_the_folder_it_opened(sysfs, tmp_path,
                                                    monkeypatch, driver):
    """The folder replaced once opened: the write goes to the folder
    looked at, never to the new one; the next write is refused."""
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d), attrs={"FF", "SEN"})
    real_lstat = os.lstat
    swapped = []

    def lstat(path, *args, **kwargs):
        st = real_lstat(path, *args, **kwargs)
        if kwargs.get("dir_fd") is not None and not swapped:
            swapped.append(True)
            _replug(tmp_path, d)
        return st
    with monkeypatch.context() as m:
        m.setattr(os, "lstat", lstat)
        result = device.write_tuning(permit, {"FF": 7, "SEN": 8})
    gone = d.with_name(d.name + ".gone")
    assert result.written == ("FF",)
    assert result.refused == (("SEN", device.REFUSED_GENERATION),)
    assert driver.opened[0][0] == os.path.join(os.path.realpath(gone), "FF")
    assert (gone / "FF").read_bytes() == b"7\n"
    assert (d / "FF").read_bytes() == b"0\n"


# -- a change of state seen makes what was acted on before stale -------------
# What the app sees when it looks at the wheelbase (TuningGuard.observe())
# or reads for a new expectation: another state seen, everything given
# before stays refused, also once the wheelbase is back as it was. A state
# come and gone between two looks can't be told (not tested as solved).
_AWAY_AND_BACK = {
    "slot": ("SLOT", "2\n"),
    "menu": ("advanced_mode", "0\n"),
    "slot not ready": ("SLOT", "-1\n"),
    "slot invalid": ("SLOT", "0\n"),
    "menu invalid": ("advanced_mode", "x\n"),
}


@pytest.mark.parametrize("how", list(_AWAY_AND_BACK))
def test_a_change_seen_and_back_makes_the_expectation_stale(
        sysfs, tmp_path, no_center_opened, driver, how):
    """Slot 1 expected; another slot or menu (or none readable) seen,
    then slot 1 and the menu as before seen again: the expectation never
    fits again, for no operation; nothing opened to write."""
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    expected = _expect(guard, d)
    assert guard.observe(str(d)) == expected.observed == 0
    name, text = _AWAY_AND_BACK[how]
    before = (d / name).read_text()
    _set(d, name, text)
    assert guard.observe(str(d)) == 1
    _set(d, name, before)
    assert guard.observe(str(d)) == 2
    for op, attrs, target in ((device.OP_VALUES, {"FF"}, None),
                              (device.OP_SLOT, {"SLOT"}, 3),
                              (device.OP_MODE, {"advanced_mode"}, False)):
        assert device.check_tuning(guard, expected, op, attrs, target) == (
            None, device.REFUSED_GENERATION)
    assert driver.opened == [] and driver.writes == []


def test_a_permit_given_before_a_change_seen_stays_refused(
        sysfs, tmp_path, driver):
    """Permits for values and for a switch, given before slot 2 and slot 1
    again were seen: refused before each write, nothing opened, no switch
    held."""
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    expected = _expect(guard, d)
    values = _permit(guard, expected, attrs={"FF"})
    switch = _permit(guard, expected, device.OP_SLOT, {"SLOT"}, 3)
    for slot in ("2\n", "1\n"):
        _set(d, "SLOT", slot)
        guard.observe(str(d))
    assert device.revalidate(values) == device.REFUSED_GENERATION
    assert device.revalidate(switch) == device.REFUSED_GENERATION
    assert device.write_tuning(values, {"FF": 1}) == device.TuningWriteResult(
        refused=(("FF", device.REFUSED_GENERATION),))
    change = device.SlotChange.start(switch, _Clock())
    assert change.state == device.CHANGE_NOT_WRITTEN and not guard.busy
    assert change.result.refused == (("SLOT", device.REFUSED_GENERATION),)
    assert driver.opened == [] and driver.writes == []


def test_a_state_read_for_a_new_expectation_is_seen_too(sysfs, tmp_path,
                                                        driver):
    """Slot 2 read for a new expectation, then slot 1 again: the one from
    slot 1 before stays refused; the one of slot 2 is told by what is
    read now; a new one fits."""
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    old = _expect(guard, d)
    _set(d, "SLOT", "2\n")
    other = _expect(guard, d)
    assert (old.observed, other.observed) == (0, 1)
    _set(d, "SLOT", "1\n")
    assert device.check_tuning(guard, old, device.OP_VALUES, {"FF"}) == (
        None, device.REFUSED_GENERATION)
    assert device.check_tuning(guard, other, device.OP_VALUES, {"FF"}) == (
        None, device.REFUSED_SLOT)
    new = _expect(guard, d)
    assert new.observed == 2
    assert device.write_tuning(_permit(guard, new, attrs={"FF"}),
                               {"FF": 4}).written == ("FF",)
    assert driver.writes == [("FF", b"4")]


@pytest.mark.parametrize("how", ["gone and back", "none found, then back",
                                 "plugged in again"])
def test_disconnect_and_reconnect_seen_make_the_expectation_stale(
        sysfs, tmp_path, no_center_opened, driver, how):
    """Its folder seen gone (or no wheelbase found), then a wheelbase
    again, also the same folder with the same identity: what was expected
    before stays refused; a new expectation fits."""
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    expected = _expect(guard, d)
    guard.observe(str(d))
    folder = d
    if how == "gone and back":
        away = d.with_name(d.name + ".away")
        os.rename(d, away)
        assert guard.observe(str(d)) == 1
        os.rename(away, d)
    elif how == "none found, then back":
        assert guard.observe(None) == 1
    else:
        _unplug(tmp_path, d)
        assert guard.observe(str(d)) == 1
        folder, _nhid = _plug_new(sysfs, tmp_path)
    assert guard.observe(str(folder)) == 2
    assert device.check_tuning(guard, expected, device.OP_VALUES, {"FF"}) == (
        None, device.REFUSED_GENERATION)
    assert driver.opened == []
    fresh = _expect(guard, folder)
    assert device.write_tuning(_permit(guard, fresh, attrs={"FF"}),
                               {"FF": 4}).written == ("FF",)
    assert driver.writes == [("FF", b"4")]


def test_the_same_state_seen_again_makes_nothing_stale(
        sysfs, tmp_path, no_center_opened, driver):
    """The first state seen is no change; seen again and again (as every
    window of the app looks), also by another path to it, or with a value
    changed on the wheelbase: nothing gets stale, and looking writes
    nothing and changes nothing there."""
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    assert guard.observe(str(d)) == 0
    expected = _expect(guard, d)
    before = _contents(tmp_path)
    for _ in range(3):
        assert guard.observe(str(d)) == 0
        assert guard.observe(d) == 0
    assert _contents(tmp_path) == before
    _set(d, "FF", "55\n")
    assert guard.observe(str(d)) == 0
    assert _expect(guard, d).observed == 0
    assert driver.opened == []
    result = device.write_tuning(_permit(guard, expected, attrs={"FF"}),
                                 {"FF": 3})
    assert result.written == ("FF",)
    assert driver.writes == [("FF", b"3")]


@pytest.mark.parametrize("op", ["slot", "menu"])
def test_a_change_seen_lets_no_held_switch_go(sysfs, tmp_path, driver, op):
    """A switch held: looking before it is reported, and at the report,
    neither ends it nor lets it go; it is read back and let go as before
    (release()), nothing written again; the action from before stays
    refused, a new one fits."""
    d, guard, expected, change = _held(sysfs, tmp_path, driver, op)
    writes = list(driver.writes)
    for _ in range(3):
        guard.observe(str(d))
        assert guard.busy and guard.change is change
        assert change.state == device.CHANGE_WAITING
    if op == "slot":
        _set(d, "SLOT", "3\n")
    else:
        _set(d, "advanced_mode", "1\n")
    seen = guard.observe(str(d))
    assert guard.observe(str(d)) == seen
    assert guard.busy and change.state == device.CHANGE_WAITING
    assert change.poll() == device.CHANGE_CONFIRMED
    assert guard.busy
    assert guard.release(change) is None and not guard.busy
    assert device.check_tuning(guard, expected, device.OP_VALUES, {"FF"}) == (
        None, device.REFUSED_BUSY)
    assert driver.writes == writes
    fresh = _expect(guard, d)
    assert device.write_tuning(_permit(guard, fresh, attrs={"FF"}),
                               {"FF": 4}).written == ("FF",)


def test_asking_for_a_value_lock_lifts_nothing(sysfs, tmp_path, driver):
    """values_locked() only tells: held back on the slot and menu of the
    failure, not on another; asking changes nothing in the guard."""
    d, _hid, guard, _spare = _locked(sysfs, tmp_path, driver, slot="1")
    locks = dict(guard._locks)
    (identity, lock), = locks.items()
    slot, advanced = lock.baseline
    assert guard.values_locked(identity, slot, advanced)
    assert not guard.values_locked(identity, slot + 1, advanced)
    assert not guard.values_locked(None, slot, advanced)
    assert guard._locks == locks
    _values_refused(guard, d)
    assert [n for n, _b in driver.writes] == ["FF", "SEN"]


def test_a_change_seen_lifts_no_value_lock(sysfs, tmp_path, driver):
    """A value write failed on slot 1; slot 2 seen and slot 1 again: the
    lock stays as it was (only a check reading another slot than after
    the failure lifts it), values stay held back, the permit from before
    is refused; nothing written."""
    d, _hid, guard, spare = _locked(sysfs, tmp_path, driver, slot="1")
    locks = dict(guard._locks)
    guard.observe(str(d))
    for slot in ("2\n", "1\n"):
        _set(d, "SLOT", slot)
        guard.observe(str(d))
    assert guard._locks == locks
    _values_refused(guard, d)
    assert device.revalidate(spare) == device.REFUSED_GENERATION
    assert [n for n, _b in driver.writes] == ["FF", "SEN"]


# -- permits and expectations bound to their guard ---------------------------
def test_two_guards_dont_take_each_others(sysfs, tmp_path, driver):
    d, _hid = _base(sysfs, tmp_path)
    a, b = device.TuningGuard(), device.TuningGuard()
    ea, eb = _expect(a, d), _expect(b, d)
    assert device.check_tuning(b, ea, device.OP_VALUES, {"FF"}) == (
        None, device.REFUSED_PERMIT)
    for permit in (device.TuningPermit(b, ea, device.OP_VALUES,
                                       frozenset({"FF"})),
                   device.TuningPermit(a, eb, device.OP_VALUES,
                                       frozenset({"FF"}))):
        assert device.revalidate(permit) == device.REFUSED_PERMIT
        assert device.write_tuning(permit, {"FF": 1}).refused == (
            ("FF", device.REFUSED_PERMIT),)
    assert driver.opened == []
    switch = _permit(a, ea, device.OP_SLOT, {"SLOT"}, 2)
    change = device.SlotChange.start(switch, _Clock())
    _set(d, "SLOT", "2\n")
    assert change.poll() == device.CHANGE_CONFIRMED
    assert b.release(change) == device.REFUSED_CHANGE
    assert a.busy and not b.busy
    assert a.release(change) is None
    assert driver.writes == [("SLOT", b"2")]


@pytest.mark.parametrize("forge", ["copy", "deepcopy", "replace", "by hand",
                                   "changed"])
def test_a_copied_or_forged_permit_writes_nothing(sysfs, tmp_path, driver,
                                                  forge):
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    permit = _permit(guard, _expect(guard, d), attrs={"FF"})
    if forge == "copy":
        forged = copy.copy(permit)
    elif forge == "deepcopy":
        forged = copy.deepcopy(permit)
        assert forged.guard is guard
    elif forge == "replace":
        forged = dataclasses.replace(permit)
    elif forge == "by hand":
        forged = device.TuningPermit(guard, permit.expectation, permit.op,
                                     permit.attrs)
    else:
        forged = permit
        object.__setattr__(permit, "attrs", frozenset({"FF", "SEN"}))
    result = device.write_tuning(forged, dict.fromkeys(forged.attrs, 1))
    assert result.refused and not result.written
    assert {why for _n, why in result.refused} == {device.REFUSED_PERMIT}
    assert device.revalidate(forged) == device.REFUSED_PERMIT
    assert driver.opened == []
    if forge == "changed":
        object.__setattr__(permit, "attrs", frozenset({"FF"}))
        assert device.write_tuning(permit, {"FF": 1}).refused == (
            ("FF", device.REFUSED_SPENT),)
        assert driver.writes == []
    else:
        assert device.write_tuning(permit, {"FF": 1}).written == ("FF",)
        assert device.write_tuning(forged, {"FF": 1}).refused == (
            ("FF", device.REFUSED_PERMIT),)
        assert driver.writes == [("FF", b"1")]


@pytest.mark.parametrize("forge", ["copy", "deepcopy", "replace", "by hand",
                                   "changed"])
def test_a_copied_or_forged_expectation_gets_no_permit(sysfs, tmp_path, driver,
                                                       forge):
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    expected = _expect(guard, d)
    if forge == "copy":
        forged = copy.copy(expected)
    elif forge == "deepcopy":
        forged = copy.deepcopy(expected)
    elif forge == "replace":
        forged = dataclasses.replace(expected)
    elif forge == "by hand":
        forged = device.TuningExpectation(
            *(getattr(expected, f.name) for f in dataclasses.fields(expected)))
    else:
        forged = expected
        object.__setattr__(expected, "count", 3)
    for op, attrs, target in ((device.OP_VALUES, {"FF"}, None),
                              (device.OP_SLOT, {"SLOT"}, 2)):
        assert device.check_tuning(guard, forged, op, attrs, target) == (
            None, device.REFUSED_PERMIT)
    assert driver.opened == []


def test_the_guard_cant_be_copied():
    guard = device.TuningGuard()
    assert copy.copy(guard) is guard
    assert copy.deepcopy(guard) is guard
    with pytest.raises(TypeError):
        pickle.dumps(guard)


def test_permits_given_are_not_gathered_up(sysfs, tmp_path, driver):
    d, _hid = _base(sysfs, tmp_path)
    guard = device.TuningGuard()
    expected = _expect(guard, d)
    for _ in range(50):
        _permit(guard, expected, attrs={"FF"})
    gc.collect()
    assert len(guard._permits) == 0
    kept = _permit(guard, expected, attrs={"FF"})
    assert len(guard._permits) == 1
    assert device.write_tuning(kept, {"FF": 1}).written == ("FF",)
    assert len(guard._permits) == 1 and len(guard._expectations) == 1


# -- the driver stand-in itself: writes only inside the fake sysfs -----------
@pytest.fixture
def open_below(monkeypatch):
    """Asked for before driver: what driver passes on to os.open. Records
    every call; one to write fails the test before anything is opened."""
    real_open = os.open
    calls = []

    def below(path, flags, *args, dir_fd=None, **kwargs):
        calls.append((path, flags, dir_fd))
        if flags & (os.O_WRONLY | os.O_RDWR):
            raise AssertionError(f"an open to write got through: {path!r}")
        return real_open(path, flags, *args, dir_fd=dir_fd, **kwargs)
    monkeypatch.setattr(os, "open", below)
    return calls


@pytest.mark.parametrize("case", ["hardware path", "relative path",
                                  "dot-dot out", "folder outside",
                                  "name with a folder", "linked folder",
                                  "link without O_NOFOLLOW"])
def test_driver_refuses_write_opens_outside_the_fake_sysfs(
        sysfs, tmp_path, open_below, driver, case):
    """Whatever the code under test checked: the stand-in fails the test
    and opens nothing to write; for paths outside by their text it opens
    nothing at all."""
    d, _hid = _base(sysfs, tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "FF").write_text("0\n")
    root = tmp_path / "ftec_tuning"
    flags, dir_fd = os.O_WRONLY, None
    if case == "hardware path":
        path = "/sys/class/ftec_tuning/" + BASE + "/FF"
    elif case == "relative path":
        path = "FF"
    elif case == "dot-dot out":
        path = str(root / BASE / ".." / ".." / "outside" / "FF")
    elif case == "folder outside":
        path = "FF"
        dir_fd = os.open(outside, os.O_RDONLY | os.O_DIRECTORY)
    elif case == "name with a folder":
        path = os.path.join("..", "..", "outside", "FF")
        dir_fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
    elif case == "linked folder":
        (root / "elsewhere").symlink_to(outside)
        path = str(root / "elsewhere" / "FF")
    else:
        (d / "FF").unlink()
        (d / "FF").symlink_to(outside / "FF")
        path = str(d / "FF")
    calls = len(open_below)
    try:
        with pytest.raises(AssertionError):
            os.open(path, flags, dir_fd=dir_fd)
    finally:
        if dir_fd is not None:
            os.close(dir_fd)
    assert not [c for c in open_below if c[1] & (os.O_WRONLY | os.O_RDWR)]
    if case in ("hardware path", "relative path", "dot-dot out"):
        assert len(open_below) == calls
    assert driver.forwarded == []
    assert (outside / "FF").read_text() == "0\n"


def test_driver_fails_a_link_opened_without_following(sysfs, tmp_path,
                                                      open_below, driver):
    """O_NOFOLLOW on a link: ELOOP, as the kernel would, without passing
    it on."""
    d, _hid = _base(sysfs, tmp_path)
    target = tmp_path / "elsewhere"
    target.write_text("0\n")
    (d / "FF").unlink()
    (d / "FF").symlink_to(target)
    with pytest.raises(OSError) as e:
        os.open(str(d / "FF"), os.O_WRONLY | os.O_NOFOLLOW)
    assert e.value.errno == errno.ELOOP
    assert not [c for c in open_below if c[1] & (os.O_WRONLY | os.O_RDWR)]
    assert driver.forwarded == []
    assert target.read_text() == "0\n"
