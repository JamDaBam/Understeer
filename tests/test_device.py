import _posixsubprocess
import ast
import grp
import inspect
import os
import pathlib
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


def test_write_values(sysfs, privileged):
    d = sysfs("w", FF=70, SEN=900)
    assert device.write_values({str(d / "FF"): 55, str(d / "SEN"): 1080.0}) == []
    assert (d / "FF").read_text() == "55"
    assert (d / "SEN").read_text() == "1080"
    privileged.assert_not_called()


def test_missing_attribute_fails(tmp_path, privileged):
    path = str(tmp_path / "nowhere" / "FF")
    assert device.write_values({path: 1}) == [path]
    privileged.assert_not_called()


def test_denied_writes_fail_without_a_password(sysfs, no_write_access):
    """Without write access nothing is written another way: no password is
    asked for, nothing is run as root (no_privileged) and no program is
    started (no_programs)."""
    d = sysfs("w", FF=70, SEN=900)
    paths = [str(d / "FF"), str(d / "SEN")]
    assert device.write_values({paths[0]: 55, paths[1]: 1080}) == paths
    assert (d / "FF").read_text() == "70\n"
    assert (d / "SEN").read_text() == "900\n"


def test_denied_writes_are_logged(sysfs, no_write_access, caplog):
    d = sysfs("w", FF=70)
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


def test_direct_writes_are_unchanged(sysfs, denied_paths, privileged):
    """With write access everything is written as before: directly, once,
    without a newline."""
    _denied, attempts = denied_paths
    d = sysfs("w", FF=70, SEN=900)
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


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


@pytest.fixture
def mode_file(sysfs):
    """advanced_mode of a wheelbase in Advanced mode, next to its settings."""
    return sysfs("0003:0EB7:0020.0005", advanced_mode=1, FF=70, SEN=900, SLOT=2
                 ) / "advanced_mode"


def test_mode_is_read_when_attached(mode_file):
    mode = device.TuningMode()
    assert mode.path is None and mode.advanced is None and mode.poll() is None
    mode.attach(str(mode_file))
    assert mode.advanced is True and not mode.switching
    assert mode.poll() is None          # nothing happened since


@pytest.mark.parametrize("start, wanted", [(0, True), (1, False)])
def test_switch_mode(mode_file, privileged, start, wanted):
    """Standard to Advanced and back: the number is written, and the switch
    counts once the file shows the new mode."""
    mode_file.write_text(f"{start}\n")
    mode = device.TuningMode()
    mode.attach(str(mode_file))
    assert mode.switch(wanted) and mode.switching
    assert mode.advanced is (not wanted)        # not before it is read back
    assert mode_file.read_text() == str(int(wanted))
    assert mode.poll() == mode.SWITCHED
    assert mode.advanced is wanted and not mode.switching
    assert mode.poll() is None                  # told once
    privileged.assert_not_called()


def test_switch_leaves_other_settings_alone(mode_file, privileged):
    folder = mode_file.parent
    before = {p.name: p.read_text() for p in folder.iterdir()
              if p.name != "advanced_mode"}
    mode = device.TuningMode()
    mode.attach(str(mode_file))
    assert mode.switch(False) and mode.poll() == mode.SWITCHED
    assert {p.name: p.read_text() for p in folder.iterdir()
            if p.name != "advanced_mode"} == before
    assert sorted(before) == ["FF", "SEN", "SLOT"]


def test_wheelbase_does_not_switch(mode_file, monkeypatch):
    """The driver accepts every write; a wheelbase that keeps its mode is
    noticed when the time is up, not before."""
    monkeypatch.setattr(device, "write_values", lambda writes: [])
    clock = Clock()
    mode = device.TuningMode(clock)
    mode.attach(str(mode_file))
    assert mode.switch(False)
    clock.now += device.MODE_SWITCH_SECONDS - 0.1
    assert mode.poll() is None and mode.switching
    clock.now += 0.2
    assert mode.poll() == mode.FAILED
    assert mode.advanced is True and not mode.switching
    assert mode.poll() is None


def test_asks_again_while_waiting(mode_file, monkeypatch):
    """A wheelbase that has just switched ignores the request, so it is
    repeated every MODE_RETRY_SECONDS until the switch is read back."""
    asked = []
    monkeypatch.setattr(device, "write_values",
                        lambda writes: asked.append(dict(writes)) or [])
    clock = Clock()
    mode = device.TuningMode(clock)
    mode.attach(str(mode_file))
    assert mode.switch(False) and asked == [{str(mode_file): 0}]
    clock.now += device.MODE_RETRY_SECONDS - 0.1
    assert mode.poll() is None and len(asked) == 1      # not yet
    clock.now += 0.2
    assert mode.poll() is None and asked[1:] == [{str(mode_file): 0}]
    assert mode.poll() is None and len(asked) == 2      # once per second
    clock.now += device.MODE_RETRY_SECONDS
    assert mode.poll() is None and len(asked) == 3
    mode_file.write_text("0\n")         # now the wheelbase switched
    clock.now += device.MODE_RETRY_SECONDS
    assert mode.poll() == mode.SWITCHED and len(asked) == 3
    clock.now += device.MODE_RETRY_SECONDS
    assert mode.poll() is None and len(asked) == 3      # nothing more to ask


def test_busy_after_switching(mode_file):
    """The wheelbase ignores a request right after it has switched, also
    after a switch made on the wheelbase itself."""
    clock = Clock()
    mode = device.TuningMode(clock)
    mode.attach(str(mode_file))
    assert not mode.busy
    assert mode.switch(False) and mode.busy             # switching
    assert mode.poll() == mode.SWITCHED and mode.busy   # ... and just after
    clock.now += device.MODE_SETTLE_SECONDS - 0.1
    assert mode.busy
    clock.now += 0.2
    assert not mode.busy
    mode_file.write_text("1\n")                         # on the wheelbase
    assert mode.poll() == mode.CHANGED and mode.busy
    clock.now += device.MODE_SETTLE_SECONDS
    assert not mode.busy


def test_not_busy_after_a_failed_switch(mode_file, monkeypatch):
    monkeypatch.setattr(device, "write_values", lambda writes: [])
    clock = Clock()
    mode = device.TuningMode(clock)
    mode.attach(str(mode_file))
    assert mode.switch(False)
    clock.now += device.MODE_SWITCH_SECONDS
    assert mode.poll() == mode.FAILED and not mode.busy


def test_does_not_ask_a_file_that_is_gone(mode_file, monkeypatch):
    asked = []
    monkeypatch.setattr(device, "write_values",
                        lambda writes: asked.append(dict(writes)) or [])
    clock = Clock()
    mode = device.TuningMode(clock)
    mode.attach(str(mode_file))
    assert mode.switch(False)
    mode_file.unlink()                  # the wheelbase was switched off
    clock.now += device.MODE_RETRY_SECONDS
    assert mode.poll() is None and len(asked) == 1
    clock.now += device.MODE_SWITCH_SECONDS
    assert mode.poll() == mode.FAILED and mode.advanced is True


def test_wheelbase_switches_late(mode_file, monkeypatch):
    monkeypatch.setattr(device, "write_values", lambda writes: [])
    clock = Clock()
    mode = device.TuningMode(clock)
    mode.attach(str(mode_file))
    assert mode.switch(False)
    clock.now += 1
    assert mode.poll() is None
    mode_file.write_text("0\n")         # the wheelbase reports its settings
    assert mode.poll() == mode.SWITCHED and mode.advanced is False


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
    """An older driver, or the wheelbase unplugged meanwhile."""
    mode = device.TuningMode()
    mode.attach(str(tmp_path / "advanced_mode"))
    assert mode.advanced is None and mode.poll() is None
    assert not mode.switch(True) and not mode.switching
    mode.attach(None)
    assert not mode.switch(True) and mode.poll() is None
    privileged.assert_not_called()


def test_mode_file_gone_keeps_last_mode(mode_file):
    mode = device.TuningMode()
    mode.attach(str(mode_file))
    mode_file.unlink()
    assert mode.poll() is None and mode.advanced is True


def test_mode_file_read_only(mode_file, no_write_access):
    """Without write access nothing is switched, no password is asked for
    (no_privileged), and nothing is waited for."""
    mode = device.TuningMode()
    mode.attach(str(mode_file))
    assert not mode.switch(False)
    assert not mode.switching and mode.advanced is True
    assert mode_file.read_text() == "1\n"
    assert mode.poll() is None


def test_attach_again_forgets_a_switch(mode_file, tmp_path, monkeypatch):
    """A wheelbase plugged in again gets a new folder; a switch asked of
    the old one is over."""
    monkeypatch.setattr(device, "write_values", lambda writes: [])
    mode = device.TuningMode()
    mode.attach(str(mode_file))
    assert mode.switch(False)
    other = tmp_path / "advanced_mode"
    other.write_text("0\n")
    mode.attach(str(other))
    assert not mode.switching and mode.advanced is False
    assert mode.poll() is None


def test_slots_in_menu():
    """Standard has Auto and Custom (auto and 1), Advanced the slots."""
    assert device.slots_in_menu(False, 5) == [0, 1]
    assert device.slots_in_menu(True, 5) == [1, 2, 3, 4, 5]
    assert device.slots_in_menu(None, 6) == [1, 2, 3, 4, 5, 6]   # no mode file


def test_write_auto(sysfs, privileged):
    d = sysfs("0003:0EB7:0020.0005", SLOT=2)
    assert device.write_values({str(d / "SLOT"): "auto"}) == []
    assert (d / "SLOT").read_text() == "auto"


def test_write_auto_without_write_access(sysfs, no_write_access):
    d = sysfs("0003:0EB7:0020.0005", SLOT=2)
    path = str(d / "SLOT")
    assert device.write_values({path: "auto"}) == [path]
    assert (d / "SLOT").read_text() == "2\n"
