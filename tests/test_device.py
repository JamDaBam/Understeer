import grp
import os
import pwd
import re
import shlex
import stat
import subprocess
import sys
from unittest import mock

import pytest

from understeer import device

_SHELL_POPEN = subprocess.Popen          # only run_shell() starts it
_REAL_RUN_WRITE_BATCH = device._run_write_batch
OK, FAILED = device._Write.SUCCESS, device._Write.FAILED
NOT_RUN, UNKNOWN = device._Write.NOT_EXECUTED, device._Write.UNKNOWN


@pytest.fixture(autouse=True)
def no_programs(monkeypatch):
    """No test here starts a program, whatever program it is: subprocess.run
    and friends all go through Popen. The shell tests run /bin/sh through
    run_shell() only."""
    def refuse(args, *a, **kw):
        pytest.fail(f"a test started a program: {args!r}")
    monkeypatch.setattr(subprocess, "Popen", refuse)


@pytest.fixture(autouse=True)
def no_privileged_batch(monkeypatch):
    """A privileged batch fails the test unless the test replaces it with
    the batch or shell_batch fixture."""
    def refuse(script):
        pytest.fail(f"a privileged batch was run: {script!r}")
    monkeypatch.setattr(device, "_run_write_batch", refuse)


def protocol(n, marks, end=True):
    """stdout of a batch of n writes that reported marks ("ok"/"fail")."""
    lines = [f"understeer-batch begin {n}"]
    lines += [f"understeer-write {i} {m}" for i, m in enumerate(marks)]
    if end:
        lines.append("understeer-batch end")
    return ("\n".join(lines) + "\n").encode()


@pytest.fixture
def batch(monkeypatch):
    """Stands in for the privileged batch: records the scripts and answers
    as pkexec would for a batch whose writes all succeeded. Set its
    side_effect for other answers."""
    def all_written(script):
        n = int(re.search(r"understeer-batch begin (\d+)", script)[1])
        return "pkexec", 0, protocol(n, ["ok"] * n), b""
    fake = mock.Mock(side_effect=all_written)
    monkeypatch.setattr(device, "_run_write_batch", fake)
    return fake


class Refused(Exception):
    """run_shell() refuses a script, a path or its folder: nothing started."""


def _require(condition, what):
    if not condition:
        raise Refused(what)


# The syntax a batch script must have, written down here on its own: also
# a _batch_script() gone wrong must not get other commands run. Numbers
# are compared as text, values have at most ten digits.
_BEGIN_LINE = re.compile(r"echo 'understeer-batch begin ([1-9][0-9]{0,5})'")
_WRITE_LINE = re.compile(
    r"if echo (0|-?[1-9][0-9]{0,9}|auto) > ([^\n]+); "
    r"then echo 'understeer-write (0|[1-9][0-9]{0,5}) ok'; "
    r"else rc=1; echo 'understeer-write (0|[1-9][0-9]{0,5}) fail'; fi")
_END_LINES = ["echo 'understeer-batch end'", 'exit "$rc"']


def check_batch_script(script):
    """The writes {path: value} of a batch script. Every line is checked
    against the syntax above, every target must be exactly what
    shlex.quote() makes of its path, and the script must be byte for byte
    what _batch_script() makes of the writes. Raises Refused otherwise."""
    _require(isinstance(script, str), "not text")
    _require("\r" not in script and "\0" not in script, "odd characters")
    lines = script.split("\n")
    _require(len(lines) >= 5, "too short")
    _require(lines[0] == "rc=0", f"first line {lines[0]!r}")
    begin = _BEGIN_LINE.fullmatch(lines[1])
    _require(begin is not None, f"begin {lines[1]!r}")
    _require(lines[-2:] == _END_LINES, f"end {lines[-2:]!r}")
    body = lines[2:-2]
    _require(begin[1] == str(len(body)), "count in the begin line")
    writes = {}
    for i, line in enumerate(body):
        write = _WRITE_LINE.fullmatch(line)
        _require(write is not None, f"line {i}: {line!r}")
        _require(write[3] == str(i) and write[4] == str(i), f"number in line {i}")
        try:
            tokens = shlex.split(write[2])
        except ValueError:
            tokens = []
        _require(len(tokens) == 1 and write[2] == shlex.quote(tokens[0]),
                 f"target in line {i}: {write[2]!r}")
        _require(tokens[0] not in writes, f"written twice: {tokens[0]!r}")
        writes[tokens[0]] = write[1] if write[1] == "auto" else int(write[1])
    _require(device._batch_script(writes) == script, "not what _batch_script() makes")
    return writes


def _normal_absolute(path):
    return (os.path.isabs(path) and os.path.normpath(path) == path
            and not path.startswith("//"))


def check_root(root):
    """root: an existing plain folder, absolute, normalised and without a
    link anywhere along it."""
    _require(isinstance(root, str) and _normal_absolute(root), f"root {root!r}")
    _require(os.path.realpath(root) == root, f"link along the root {root!r}")
    try:
        st = os.lstat(root)
    except OSError as e:
        raise Refused(f"root {root!r}: {e}") from None
    _require(stat.S_ISDIR(st.st_mode), f"root not a folder {root!r}")


def check_target(path, root):
    """What path is below the checked root: "file" (a regular file with
    one link), "folder" (the write fails, on purpose) or "missing" (the
    first missing part; all parts before it are checked folders). A
    missing last name in an existing folder is made a regular file by the
    shell's ">", as it would be anywhere. Links, special files (devices,
    FIFOs, sockets) and hard links are refused, as is every path that is
    relative, not normalised, outside root or root itself."""
    _require(isinstance(path, str) and os.path.isabs(path), f"relative {path!r}")
    _require(_normal_absolute(path), f"not normalised {path!r}")
    _require(path != root and os.path.commonpath([path, root]) == root,
             f"outside the root {path!r}")
    names = os.path.relpath(path, root).split(os.sep)
    _require(".." not in names and os.path.join(root, *names) == path,
             f"outside the root {path!r}")
    part = root
    for k, name in enumerate(names):
        part = os.path.join(part, name)
        try:
            st = os.lstat(part)
        except FileNotFoundError:
            return "missing"
        except OSError as e:
            raise Refused(f"{part!r}: {e}") from None
        _require(not stat.S_ISLNK(st.st_mode), f"link {part!r}")
        if k < len(names) - 1:
            _require(stat.S_ISDIR(st.st_mode), f"not a folder {part!r}")
    if stat.S_ISDIR(st.st_mode):
        return "folder"
    _require(stat.S_ISREG(st.st_mode), f"special file {path!r}")
    _require(st.st_nlink == 1, f"hard link {path!r}")
    return "file"


def run_shell(script, folder):
    """Run a batch script with the ordinary, unprivileged /bin/sh, after
    checking the folder, the script and every path it writes; anything
    refused raises Refused before anything is started. No environment of
    the session, stdin closed, at most 10 seconds, then only this shell is
    killed.

    A safety net for these tests, no sandbox: between the checks and the
    run the folder could change (the tests make it themselves), and only
    Popen is guarded, not os.system, os.exec*, os.posix_spawn or os.fork
    (the code tested here uses none of them)."""
    root = str(folder)
    check_root(root)
    writes = check_batch_script(script)
    for path in writes:
        check_target(path, root)
    with _SHELL_POPEN(["/bin/sh", "-c", script], stdin=subprocess.DEVNULL,
                      stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                      cwd=root, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}) as p:
        try:
            out, err = p.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            raise
    return p.returncode, out, err


@pytest.fixture
def shell_batch(monkeypatch, tmp_path):
    """The privileged batch run by an unprivileged /bin/sh in tmp_path;
    records the scripts."""
    scripts = []

    def run(script):
        scripts.append(script)
        return ("sh", *run_shell(script, tmp_path))
    monkeypatch.setattr(device, "_run_write_batch", run)
    return scripts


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


def test_denied_writes_need_one_password(sysfs, batch, privileged, no_write_access):
    d = sysfs("w", FF=70, SEN=900)
    assert device.write_values({str(d / "FF"): 55, str(d / "SEN"): 900}) == []
    batch.assert_called_once()
    privileged.assert_not_called()
    script = batch.call_args.args[0]
    assert f"echo 55 > {d / 'FF'}" in script
    assert f"echo 900 > {d / 'SEN'}" in script


def test_password_refused(sysfs, batch, no_write_access):
    d = sysfs("w", FF=70)
    batch.side_effect = None
    batch.return_value = ("pkexec", 126, b"", b"")
    assert device.write_values({str(d / "FF"): 55}) == [str(d / "FF")]


def test_paths_with_spaces_are_quoted(tmp_path, batch, no_write_access):
    path = str(tmp_path / "odd dir" / "FF")
    device.write_values({path: 1})
    assert f"echo 1 > '{path}'" in batch.call_args.args[0]


# -- privileged batches: the script ----------------------------------------
def test_batch_script_keeps_the_writes_as_they_were(tmp_path):
    a, b, c = (str(tmp_path / n) for n in ("FF", "odd dir/SEN", "it's/SLOT"))
    script = device._batch_script({a: 55, b: 1080.0, c: "auto"})
    writes = [f"echo {v} > {shlex.quote(p)}"
              for p, v in ((a, "55"), (b, "1080"), (c, "auto"))]
    assert script.split("\n") == [
        "rc=0",
        "echo 'understeer-batch begin 3'",
        f"if {writes[0]}; then echo 'understeer-write 0 ok'; "
        "else rc=1; echo 'understeer-write 0 fail'; fi",
        f"if {writes[1]}; then echo 'understeer-write 1 ok'; "
        "else rc=1; echo 'understeer-write 1 fail'; fi",
        f"if {writes[2]}; then echo 'understeer-write 2 ok'; "
        "else rc=1; echo 'understeer-write 2 fail'; fi",
        "echo 'understeer-batch end'",
        'exit "$rc"',
    ]


def test_batch_script_has_no_other_commands(tmp_path):
    script = device._batch_script({str(tmp_path / "FF"): 1, str(tmp_path / "SEN"): -5})
    for word in ("set -e", "&&", "eval", "||", "$(", "`"):
        assert word not in script
    assert script.count(" > ") == 2         # one write per path, no other


# -- privileged batches: run by an unprivileged /bin/sh ---------------------
def folder(tmp_path, name):
    """A path in tmp_path whose write works ("file"), fails because it is
    a folder ("dir") or because its folder is missing ("missing")."""
    path = tmp_path / f"{name}-{len(list(tmp_path.iterdir()))}"
    if name == "file":
        path.write_text("old")
    elif name == "dir":
        path.mkdir()
    else:
        path = path / "FF"
    return str(path)


@pytest.mark.parametrize("kinds", [
    ["file"],
    ["dir"],
    ["missing"],
    ["file", "file", "file"],
    ["dir", "file", "file"],
    ["file", "dir", "file"],
    ["file", "file", "missing"],
    ["dir", "file", "missing"],
    ["dir", "missing", "dir"],
])
def test_shell_batch_reports_each_write(tmp_path, kinds):
    paths = [folder(tmp_path, k) for k in kinds]
    values = dict(zip(paths, range(51, 51 + len(paths))))
    code, out, _err = run_shell(device._batch_script(values), tmp_path)
    states, cause = device._parse_batch(len(paths), "sh", code, out)
    assert states == [OK if k == "file" else FAILED for k in kinds]
    assert cause == "completed"
    assert code == (0 if all(k == "file" for k in kinds) else 1)
    for path, kind in zip(paths, kinds):      # the later ones written anyway
        if kind == "file":
            with open(path) as f:
                assert f.read() == f"{values[path]}\n"


def test_shell_batch_writes_what_it_always_wrote(tmp_path, shell_batch, no_write_access):
    (tmp_path / "it's").mkdir()
    (tmp_path / "odd dir").mkdir()
    paths = [str(tmp_path / "it's" / "SLOT"), str(tmp_path / "odd dir" / "SEN"),
             str(tmp_path / "DRI")]
    assert device.write_values(dict(zip(paths, ("auto", 1080.0, -5)))) == []
    assert len(shell_batch) == 1
    contents = []
    for path in paths:
        with open(path) as f:               # reading is not denied
            contents.append(f.read())
    assert contents == ["auto\n", "1080\n", "-5\n"]   # echo, so a newline


def test_shell_batch_failures_in_the_list(tmp_path, shell_batch, no_write_access):
    good, bad, gone = (folder(tmp_path, k) for k in ("file", "dir", "missing"))
    assert device.write_values({bad: 1, good: 2, gone: 3}) == [bad, gone]
    assert len(shell_batch) == 1


# -- privileged batches: reading the result --------------------------------
@pytest.mark.parametrize("code, out, states, cause", [
    # complete and as the script ends
    (0, protocol(3, ["ok", "ok", "ok"]), [OK, OK, OK], "completed"),
    (1, protocol(3, ["fail", "ok", "ok"]), [FAILED, OK, OK], "completed"),
    (1, protocol(3, ["ok", "fail", "ok"]), [OK, FAILED, OK], "completed"),
    (1, protocol(3, ["ok", "ok", "fail"]), [OK, OK, FAILED], "completed"),
    (1, protocol(3, ["fail"] * 3), [FAILED] * 3, "completed"),
    # a mark missing
    (0, protocol(3, ["ok", "ok"]), [UNKNOWN] * 3, "results missing"),
    (1, protocol(3, ["fail", "ok"]), [FAILED, UNKNOWN, UNKNOWN], "results missing"),
    # doubled, contradicting, out of order, out of range, not a number
    (0, b"understeer-batch begin 2\nundersteer-write 0 ok\nundersteer-write 0 ok\n"
        b"understeer-write 1 ok\nundersteer-batch end\n",
     [UNKNOWN] * 2, "unexpected write number"),
    (1, b"understeer-batch begin 2\nundersteer-write 0 ok\nundersteer-write 0 fail\n"
        b"understeer-write 1 ok\nundersteer-batch end\n",
     [UNKNOWN] * 2, "unexpected write number"),
    (1, b"understeer-batch begin 2\nundersteer-write 0 fail\nundersteer-write 0 ok\n"
        b"understeer-write 1 ok\nundersteer-batch end\n",
     [FAILED, UNKNOWN], "unexpected write number"),
    (0, b"understeer-batch begin 2\nundersteer-write 1 ok\nundersteer-write 0 ok\n"
        b"understeer-batch end\n", [UNKNOWN] * 2, "unexpected write number"),
    (0, b"understeer-batch begin 1\nundersteer-write 0 ok\nundersteer-write 1 ok\n"
        b"understeer-batch end\n", [UNKNOWN], "unexpected write number"),
    (0, b"understeer-batch begin 1\nundersteer-write -1 ok\nundersteer-batch end\n",
     [UNKNOWN], "unexpected output"),
    (0, b"understeer-batch begin 1\nundersteer-write 00 ok\nundersteer-batch end\n",
     [UNKNOWN], "unexpected output"),
    (0, b"understeer-batch begin 1\nundersteer-write 0 OK\nundersteer-batch end\n",
     [UNKNOWN], "unexpected output"),
    (0, b"understeer-batch begin 1\nundersteer-write 0 ok \nundersteer-batch end\n",
     [UNKNOWN], "unexpected output"),
    (0, b"understeer-batch begin 1\r\nundersteer-write 0 ok\nundersteer-batch end\n",
     [UNKNOWN], "unexpected start"),
    # other output
    (0, b"hello\n" + protocol(1, ["ok"]), [UNKNOWN], "unexpected start"),
    (0, b"understeer-batch begin 1\nhello\nundersteer-write 0 ok\n"
        b"understeer-batch end\n", [UNKNOWN], "unexpected output"),
    (0, protocol(1, ["ok"]) + b"hello\n", [UNKNOWN], "output after the end"),
    (1, protocol(2, ["fail", "ok"]) + b"understeer-batch end\n",
     [FAILED, UNKNOWN], "output after the end"),
    # wrong count
    (0, protocol(2, ["ok", "ok"]).replace(b"begin 2", b"begin 3"),
     [UNKNOWN] * 2, "unexpected start"),
    (0, protocol(2, ["ok", "ok"]).replace(b"begin 2", b"begin 02"),
     [UNKNOWN] * 2, "unexpected start"),
    # cut off although the process ended as usual
    (0, protocol(1, ["ok"]) + b"under", [UNKNOWN], "incomplete last line"),
    (0, protocol(1, ["ok"])[:-1], [UNKNOWN], "incomplete last line"),
    (0, protocol(2, ["ok"], end=False) + b"understeer-write 1 o",
     [UNKNOWN] * 2, "incomplete last line"),
    # no end
    (0, protocol(1, ["ok"], end=False), [UNKNOWN], "no end of the result"),
    (1, protocol(2, ["fail", "ok"], end=False), [FAILED, UNKNOWN],
     "no end of the result"),
    # nothing at all
    (0, b"", [UNKNOWN] * 2, "no result"),
    (1, b"", [UNKNOWN] * 2, "no result"),
    # exit code and protocol disagree
    (0, protocol(2, ["ok", "fail"]), [UNKNOWN, FAILED],
     "exit code does not match the result"),
    (1, protocol(2, ["ok", "ok"]), [UNKNOWN] * 2,
     "exit code does not match the result"),
    (2, protocol(1, ["ok"]), [UNKNOWN], "exit code does not match the result"),
    (2, protocol(1, ["fail"]), [FAILED], "exit code does not match the result"),
    # not readable
    (0, protocol(1, ["ok"]) + b"\xff\n", [UNKNOWN], "unreadable result"),
    (0, "understeer-batch begin 1\nundersteer-write ٠ ok\nundersteer-batch end\n"
        .encode(), [UNKNOWN], "unreadable result"),
])
def test_parse_batch(code, out, states, cause):
    n = len(states)
    assert device._parse_batch(n, "pkexec", code, out) == (states, cause)


def test_parse_batch_never_more_or_fewer_states_than_writes():
    out = protocol(3, ["ok"] * 3)
    for n in range(5):
        for code in (0, 1, 126, -9):
            states, _cause = device._parse_batch(n, "pkexec", code, out)
            assert len(states) == n
            assert n == 3 or OK not in states


@pytest.mark.parametrize("out, states", [
    # what reported before the signal stays valid; the rest is unknown
    (protocol(3, ["ok", "fail"], end=False), [OK, FAILED, UNKNOWN]),
    (protocol(3, ["ok", "ok", "ok"]), [OK, OK, OK]),
    # a mark cut off confirms nothing
    (protocol(2, ["ok"], end=False) + b"understeer-write 1 o", [OK, UNKNOWN]),
    (protocol(2, [], end=False) + b"understeer-write 0 ok", [UNKNOWN, UNKNOWN]),
    # the end mark itself cut off: the writes all reported before it
    (protocol(2, ["ok", "ok"], end=False) + b"understeer-batch en", [OK, OK]),
    (protocol(2, ["ok", "fail"], end=False) + b"understeer-batch end", [OK, FAILED]),
])
def test_parse_batch_after_a_signal(out, states):
    n = len(states)
    assert device._parse_batch(n, "pkexec", -15, out) == (
        states, "interrupted by signal 15")


def test_parse_batch_after_a_signal_trusts_no_broken_protocol():
    out = b"understeer-batch begin 2\nundersteer-write 0 ok\nhello\n"
    assert device._parse_batch(2, "pkexec", -9, out) == (
        [UNKNOWN, UNKNOWN], "unexpected output")
    assert device._parse_batch(2, "pkexec", -9, b"") == ([UNKNOWN] * 2, "no result")
    assert device._parse_batch(2, "pkexec", -15, b"understeer-batch beg") == (
        [UNKNOWN] * 2, "no result")


@pytest.mark.parametrize("after, states", [
    # nothing may follow the end, also not after a signal, also not cut off
    (b"hello\n", [UNKNOWN, UNKNOWN]),
    (b"understeer-batch end\n", [UNKNOWN, UNKNOWN]),
    (b"understeer-write 2 ok\n", [UNKNOWN, UNKNOWN]),
    (b"h", [UNKNOWN, UNKNOWN]),
    (b"understeer-write 2 o", [UNKNOWN, UNKNOWN]),
    (b"\n", [UNKNOWN, UNKNOWN]),
])
def test_parse_batch_after_a_signal_nothing_after_the_end(after, states):
    out = protocol(2, ["ok", "ok"]) + after
    assert device._parse_batch(2, "pkexec", -15, out) == (states, "output after the end")
    assert device._parse_batch(2, "pkexec", 0, out)[0] == states     # nor as usual


def test_parse_batch_after_a_signal_keeps_a_confirmed_failure_only():
    for after in (b"hello\n", b"x"):
        out = protocol(2, ["fail", "ok"]) + after
        assert device._parse_batch(2, "pkexec", -9, out) == (
            [FAILED, UNKNOWN], "output after the end")


@pytest.mark.parametrize("index", ["9" * 5000, "1" + "0" * 4999])
def test_parse_batch_with_a_huge_write_number(index):
    # no conversion to int (Python limits it to 4300 digits): just wrong
    out = (f"understeer-batch begin 2\nundersteer-write {index} ok\n"
           "understeer-write 1 ok\nundersteer-batch end\n").encode()
    for code in (0, -9):
        assert device._parse_batch(2, "pkexec", code, out) == (
            [UNKNOWN, UNKNOWN], "unexpected write number")
    out = (f"understeer-batch begin 2\nundersteer-write 0 fail\n"
           f"understeer-write {index} ok\nundersteer-batch end\n").encode()
    assert device._parse_batch(2, "pkexec", 1, out) == (
        [FAILED, UNKNOWN], "unexpected write number")


@pytest.mark.parametrize("code, cause", [
    (126, "authentication dismissed"),
    (127, "not authorised or pkexec failed"),
])
def test_pkexec_refused_runs_nothing(code, cause):
    assert device._parse_batch(2, "pkexec", code, b"") == ([NOT_RUN] * 2, cause)


@pytest.mark.parametrize("code", [126, 127])
def test_pkexec_refused_with_output_is_unknown(code):
    states, cause = device._parse_batch(2, "pkexec", code, protocol(2, ["ok"], end=False))
    assert states == [UNKNOWN, UNKNOWN] and cause == "no end of the result"
    states, _cause = device._parse_batch(2, "pkexec", code, protocol(2, ["fail", "ok"]))
    assert states == [FAILED, UNKNOWN]


@pytest.mark.parametrize("code", [1, 126, 127])
def test_sudo_codes_are_not_read_as_pkexec(code):
    # sudo exits with 1 also when the password was wrong: nothing is known
    states, _cause = device._parse_batch(2, "sudo", code, b"")
    assert states == [UNKNOWN, UNKNOWN]


def test_sudo_with_a_complete_result():
    assert device._parse_batch(2, "sudo", 1, protocol(2, ["ok", "fail"])) == (
        [OK, FAILED], "completed")


# -- privileged batches: running them --------------------------------------
@pytest.fixture
def runner(monkeypatch):
    """The real _run_write_batch() with subprocess.run and shutil.which
    mocked: nothing is started."""
    monkeypatch.setattr(device, "_run_write_batch", _REAL_RUN_WRITE_BATCH)
    run = mock.Mock(return_value=subprocess.CompletedProcess([], 0, b"out", b"err"))
    monkeypatch.setattr(device.subprocess, "run", run)
    tools = {"pkexec": "/usr/bin/pkexec", "sudo": "/usr/bin/sudo"}
    monkeypatch.setattr(device.shutil, "which", lambda name: tools.get(name))
    return run, tools


def test_run_write_batch_with_pkexec(runner):
    run, _tools = runner
    assert device._run_write_batch("script") == ("pkexec", 0, b"out", b"err")
    run.assert_called_once_with(["pkexec", "/bin/sh", "-c", "script"],
                                capture_output=True)


def test_run_write_batch_with_sudo(runner):
    run, tools = runner
    del tools["pkexec"]
    assert device._run_write_batch("script")[0] == "sudo"
    assert run.call_args.args[0] == ["sudo", "/bin/sh", "-c", "script"]


def test_run_write_batch_without_a_tool(runner):
    run, tools = runner
    tools.clear()
    with pytest.raises(device._NotStarted):
        device._run_write_batch("script")
    run.assert_not_called()


def test_no_sudo_after_pkexec_failed(runner, tmp_path):
    run, _tools = runner
    run.return_value = subprocess.CompletedProcess([], 127, b"", b"")
    assert device._write_privileged({str(tmp_path / "FF"): 1}) == {
        str(tmp_path / "FF"): NOT_RUN}
    run.assert_called_once()
    assert run.call_args.args[0][0] == "pkexec"


def test_write_privileged_not_started(batch, tmp_path):
    batch.side_effect = device._NotStarted("neither pkexec nor sudo found")
    paths = [str(tmp_path / "FF"), str(tmp_path / "SEN")]
    assert device._write_privileged(dict.fromkeys(paths, 1)) == dict.fromkeys(paths, NOT_RUN)


def test_write_privileged_error_while_running_is_unknown(batch, tmp_path):
    # Raised by subprocess.run: it may have started already
    batch.side_effect = OSError("broken pipe")
    paths = [str(tmp_path / "FF"), str(tmp_path / "SEN")]
    assert device._write_privileged(dict.fromkeys(paths, 1)) == dict.fromkeys(paths, UNKNOWN)


def test_write_privileged_parser_bug_is_unknown(batch, tmp_path, monkeypatch):
    monkeypatch.setattr(device, "_parse_batch", mock.Mock(side_effect=ValueError))
    path = str(tmp_path / "FF")
    assert device._write_privileged({path: 1}) == {path: UNKNOWN}
    batch.assert_called_once()


@pytest.mark.parametrize("answer", [
    ("pkexec", 0, b"", b""),                              # no result
    ("pkexec", -9, protocol(2, ["ok"], end=False), b""),  # interrupted
    ("pkexec", 0, b"garbage\n", b""),
    ("sudo", 1, b"", b"Sorry, try again."),
])
def test_unknown_results_are_not_tried_again(sysfs, batch, no_write_access, answer):
    d = sysfs("w", FF=70, SEN=900)
    batch.side_effect = None
    batch.return_value = answer
    paths = [str(d / "FF"), str(d / "SEN")]
    failed = device.write_values(dict.fromkeys(paths, 50))
    assert failed[-1] == paths[1]
    batch.assert_called_once()


# -- privileged batches: in write_values() ---------------------------------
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


def test_mixed_writes(tmp_path, batch, denied_paths):
    denied, attempts = denied_paths
    direct_ok, direct_bad = str(tmp_path / "FF"), str(tmp_path / "gone" / "SPR")
    priv_ok, priv_bad = str(tmp_path / "SEN"), str(tmp_path / "DPR")
    (tmp_path / "FF").write_text("1")
    denied.update({priv_ok, priv_bad})
    batch.side_effect = None
    batch.return_value = ("pkexec", 1, protocol(2, ["fail", "ok"]), b"")
    writes = {priv_bad: 3, direct_ok: 1, priv_ok: 4, direct_bad: 2}
    assert device.write_values(writes) == [direct_bad, priv_bad]
    assert attempts == list(writes)             # each tried directly once
    batch.assert_called_once()
    script = batch.call_args.args[0]
    assert script.count(" > ") == 2
    assert script.index(f"echo 3 > {priv_bad}") < script.index(f"echo 4 > {priv_ok}")
    assert (tmp_path / "FF").read_text() == "1"


def test_failed_list_keeps_the_order(tmp_path, batch, denied_paths):
    denied, _attempts = denied_paths
    paths = [str(tmp_path / n) for n in ("A", "B", "C", "D")]
    denied.update(paths)
    batch.side_effect = None
    batch.return_value = ("pkexec", 1, protocol(4, ["fail", "ok", "fail"], end=False), b"")
    # no end, as usual exit: only the confirmed failure stays, the rest unknown
    assert device.write_values(dict.fromkeys(paths, 1)) == paths
    batch.return_value = ("pkexec", -15, protocol(4, ["fail", "ok", "fail"], end=False), b"")
    assert device.write_values(dict.fromkeys(paths, 1)) == [paths[0], paths[2], paths[3]]


def test_no_batch_for_nothing_to_write(batch):
    assert device.write_values({}) == []
    batch.assert_not_called()


def test_no_batch_when_written_directly(sysfs, batch):
    d = sysfs("w", FF=70, SEN=900)
    assert device.write_values({str(d / "FF"): 55, str(d / "SEN"): 1080}) == []
    batch.assert_not_called()
    assert (d / "FF").read_text() == "55"          # no newline, as ever


def test_no_batch_when_writes_fail_directly(tmp_path, batch):
    path = str(tmp_path / "gone" / "FF")
    assert device.write_values({path: 1}) == [path]
    batch.assert_not_called()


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


def test_no_privileged_batch_unless_replaced():
    with pytest.raises(pytest.fail.Exception, match="privileged batch"):
        device._run_write_batch("echo 1 > /x")


def test_the_safety_net_is_not_caught_by_the_code(tmp_path, no_write_access):
    # write_values() catches OSError and more, never the failing test
    with pytest.raises(pytest.fail.Exception, match="privileged batch"):
        device.write_values({str(tmp_path / "FF"): 1})


# -- the safety net of the shell tests --------------------------------------
class ShellStarted(Exception):
    """The stand-in for Popen in the tests of run_shell() was reached."""


@pytest.fixture
def no_shell(monkeypatch):
    """run_shell() with Popen a stand-in: a refusal that went wrong cannot
    start a real shell."""
    fake = mock.Mock(side_effect=ShellStarted)
    monkeypatch.setattr(sys.modules[__name__], "_SHELL_POPEN", fake)
    return fake


@pytest.fixture
def areas(tmp_path):
    """allowed: the folder run_shell() may write in; control: a folder
    beside it, with a file, that it must never write."""
    allowed, control = tmp_path / "allowed", tmp_path / "control"
    allowed.mkdir()
    control.mkdir()
    (control / "file").write_text("control")
    return allowed, control


def refused(no_shell, script, folder):
    with pytest.raises(Refused):
        run_shell(script, folder)
    no_shell.assert_not_called()


def one_write(path, value=1):
    return device._batch_script({str(path): value})


def changed(script, old, new):
    assert old in script
    return script.replace(old, new, 1)


@pytest.mark.parametrize("edit", [
    # 1. shell syntax in the target, 2. targets not quoted as shlex.quote() does
    lambda s, p: changed(s, f"> {p};", f"> {p}$(touch x);"),
    lambda s, p: changed(s, f"> {p};", f"> {p}`touch x`;"),
    lambda s, p: changed(s, f"> {p};", f'> "{p}";'),
    lambda s, p: changed(s, f"> {p};", f"> '{p}';"),
    lambda s, p: changed(s, f"> {p};", f"> {p} x;"),
    lambda s, p: changed(s, f"> {p};", f"> '{p};"),
    # 3. other commands
    lambda s, p: changed(s, "rc=0\n", "rc=0\ntouch x\n"),
    lambda s, p: changed(s, "fail'; fi", "fail'; fi; touch x"),
    lambda s, p: changed(s, "then echo 'understeer-write 0 ok'", "then touch x"),
    lambda s, p: changed(s, "rc=1;", "rc=1; touch x;"),
    lambda s, p: s + "\ntouch x",
    lambda s, p: changed(s, 'exit "$rc"', "exit 0"),
    lambda s, p: changed(s, "rc=0", "rc=0; set -e"),
    # 4. count in the begin line
    lambda s, p: changed(s, "begin 1'", "begin 2'"),
    lambda s, p: changed(s, "begin 1'", "begin 01'"),
    lambda s, p: changed(s, "begin 1'", "begin 0'"),
    lambda s, p: changed(s, "begin 1'", "begin " + "9" * 5000 + "'"),
    # 5. wrong numbers of a write
    lambda s, p: changed(s, "write 0 ok", "write 1 ok"),
    lambda s, p: changed(s, "write 0 fail", "write 1 fail"),
    lambda s, p: changed(s, "write 0 ok", "write 00 ok"),
    lambda s, p: changed(s, "write 0 ok", "write -0 ok"),
    # values other than an int or "auto"
    lambda s, p: changed(s, "echo 1 >", "echo 1.5 >"),
    lambda s, p: changed(s, "echo 1 >", "echo -0 >"),
    lambda s, p: changed(s, "echo 1 >", "echo +1 >"),
    lambda s, p: changed(s, "echo 1 >", "echo AUTO >"),
    lambda s, p: changed(s, "echo 1 >", "echo 12345678901 >"),
    lambda s, p: changed(s, "echo 1 >", "echo -n 1 >"),
    lambda s, p: changed(s, "echo 1 >", "echo 1 >>"),
    # 18. broken or cut off lines
    lambda s, p: s[:-3],
    lambda s, p: s + "\n",
    lambda s, p: s.replace("\n", "\r\n"),
    lambda s, p: s.replace("\n", "\n\n", 1),
    lambda s, p: s.split("\n", 1)[1],
    lambda s, p: s.rsplit("\n", 1)[0],
    lambda s, p: changed(s, "; fi", ""),
    lambda s, p: changed(s, "if echo", "if  echo"),
    lambda s, p: s + "\0",
    lambda s, p: "",
    lambda s, p: "rc=0",
])
def test_run_shell_refuses_other_scripts(no_shell, areas, edit):
    allowed, _control = areas
    path = allowed / "FF"
    refused(no_shell, edit(one_write(path), path), allowed)


def test_run_shell_refuses_wrong_numbers_in_longer_batches(no_shell, areas):
    allowed, _control = areas
    a, b = allowed / "A", allowed / "B"
    script = device._batch_script({str(a): 1, str(b): 2})
    for edit in (
            lambda s: changed(s, "write 1 ok", "write 0 ok"),       # doubled
            lambda s: changed(s, "write 1 ok", "write 2 ok"),       # wrong
            lambda s: changed(s, "write 0 fail", "write 1 fail"),   # mixed up
            lambda s: "\n".join(line for line in s.split("\n")      # missing
                                if "write 1 ok" not in line),
            lambda s: changed(s, "begin 2'", "begin 3'")):
        refused(no_shell, edit(script), allowed)


def test_run_shell_refuses_a_target_written_twice(no_shell, areas):
    allowed, _control = areas
    a, b = allowed / "A", allowed / "B"
    script = device._batch_script({str(a): 1, str(b): 2})
    refused(no_shell, changed(script, f"echo 2 > {b}", f"echo 2 > {a}"), allowed)


@pytest.mark.parametrize("target", [
    lambda allowed, control: "FF",                              # 7. relative
    lambda allowed, control: "allowed/FF",
    lambda allowed, control: f"{allowed}/../control/file",      # 8. ".." and others
    lambda allowed, control: f"{allowed}/./FF",
    lambda allowed, control: f"{allowed}//FF",
    lambda allowed, control: f"{allowed}/FF/",
    lambda allowed, control: f"/{allowed}/FF",
    lambda allowed, control: f"{control}/file",                 # 9. outside
    lambda allowed, control: f"{control}/new",
    lambda allowed, control: f"{allowed}-x/FF",                 # 10. like the root
    lambda allowed, control: f"{allowed}x",
    lambda allowed, control: str(allowed),                      # 17. the root itself
])
def test_run_shell_refuses_paths_outside(no_shell, areas, target):
    allowed, control = areas
    refused(no_shell, one_write(target(allowed, control)), allowed)
    assert (control / "file").read_text() == "control"


def test_run_shell_refuses_links_and_special_files(no_shell, areas):
    allowed, control = areas
    (allowed / "real").mkdir()
    (allowed / "plain").write_text("")
    os.symlink(control / "file", allowed / "to-file")       # 11. to a file outside
    os.symlink(control, allowed / "to-folder")              # 12. to a folder outside
    os.symlink(allowed / "real", allowed / "inside")        # 13. in a parent
    os.symlink(control / "nothing", allowed / "dangling")   # 14. leading nowhere
    os.link(control / "file", allowed / "hard")             # 15. hard link
    os.mkfifo(allowed / "fifo")                             # 16. never opened
    for target in ("to-file", "to-folder", "to-folder/FF", "inside/FF", "dangling",
                   "hard", "fifo", "plain/FF"):
        refused(no_shell, one_write(allowed / target), allowed)
    assert (control / "file").read_text() == "control"
    assert not (control / "nothing").exists()


def test_run_shell_refuses_the_whole_batch_for_one_bad_path(no_shell, areas):
    allowed, control = areas
    script = device._batch_script({str(allowed / "A"): 1, str(control / "file"): 2,
                                   str(allowed / "B"): 3})
    refused(no_shell, script, allowed)
    assert not (allowed / "A").exists()


def test_run_shell_refuses_a_wrong_root(no_shell, areas, tmp_path):
    allowed, _control = areas
    os.symlink(allowed, tmp_path / "root-link")
    (tmp_path / "root-file").write_text("")
    for root, target in ((tmp_path / "root-link", tmp_path / "root-link" / "FF"),
                         (tmp_path / "root-file", tmp_path / "root-file" / "FF"),
                         (tmp_path / "no-root", tmp_path / "no-root" / "FF"),
                         ("allowed", allowed / "FF"),
                         (f"{allowed}/", allowed / "FF")):
        refused(no_shell, one_write(target), root)
    assert not (allowed / "FF").exists()


def test_run_shell_checks_what_may_be_written(areas):
    # Only checked here, nothing is run
    allowed, _control = areas
    (allowed / "file").write_text("old")
    (allowed / "folder").mkdir()
    (allowed / "it's dir").mkdir()
    (allowed / "it's dir" / "odd name").write_text("old")
    root = str(allowed)
    check_root(root)
    kinds = {"file": "file", "folder": "folder", "it's dir/odd name": "file",
             "it's dir/new": "missing", "gone/FF": "missing", "gone/deeper/FF": "missing"}
    for name, kind in kinds.items():
        assert check_target(f"{root}/{name}", root) == kind, name
    writes = {f"{root}/{name}": v for name, v in zip(kinds, (1, "auto", -5, 0, 1080, 7))}
    assert check_batch_script(device._batch_script(writes)) == writes


# -- permissions ------------------------------------------------------------
GROUP_WRITABLE = stat.S_IFREG | 0o664


@pytest.mark.parametrize("mode, gid, members, user_gid, expected", [
    (GROUP_WRITABLE, 60, [], 1000, ("join", "games")),
    (GROUP_WRITABLE, 60, ["racer"], 1000, ("relogin", "games")),
    (GROUP_WRITABLE, 60, [], 60, ("relogin", "games")),       # primary group
    (stat.S_IFREG | 0o644, 60, [], 1000, ("udev", None)),     # group can't write
    (GROUP_WRITABLE, 0, [], 1000, ("udev", None)),            # root group
])
def test_permission_hint(monkeypatch, mode, gid, members, user_gid, expected):
    real_stat = os.stat

    def fake_stat(path, *args, **kwargs):     # only fake our device file
        if str(path).startswith("/sys/fake/"):
            return mock.Mock(st_mode=mode, st_gid=gid)
        return real_stat(path, *args, **kwargs)
    monkeypatch.setattr(device.os, "stat", fake_stat)
    monkeypatch.setattr(device.grp, "getgrgid",
                        lambda g: grp.struct_group(("games", "x", gid, members)))
    monkeypatch.setattr(device.pwd, "getpwuid", lambda u: pwd.struct_passwd(
        ("racer", "x", 1000, user_gid, "", "/", "/bin/sh")))
    assert device.permission_hint("/sys/fake") == expected


def test_permission_hint_missing_file(tmp_path):
    assert device.permission_hint(str(tmp_path)) == ("udev", None)


def test_install_udev_rule(privileged):
    assert device.install_udev_rule()
    script = privileged.call_args.args[0]
    assert device.UDEV_RULE_PATH in script
    assert 'SUBSYSTEM=="ftec_tuning"' in script
    assert "udevadm control --reload-rules" in script
    # only the devices of the rule, not all devices of the system
    assert "--subsystem-match=ftec_tuning" in script


def test_join_group(privileged):
    user = pwd.getpwuid(os.getuid()).pw_name
    assert device.join_group("games")
    privileged.assert_called_once_with(f"usermod -aG games {user}")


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


def test_mode_file_read_only(mode_file, batch, no_write_access):
    """Without write access and with the password refused nothing is
    switched, and nothing is waited for."""
    batch.side_effect = None
    batch.return_value = ("pkexec", 126, b"", b"")     # dialog dismissed
    mode = device.TuningMode()
    mode.attach(str(mode_file))
    assert not mode.switch(False)
    assert not mode.switching and mode.advanced is True
    assert mode_file.read_text() == "1\n"
    assert mode.poll() is None
    batch.assert_called_once()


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


def test_write_auto_with_password(sysfs, batch, no_write_access):
    d = sysfs("0003:0EB7:0020.0005", SLOT=2)
    assert device.write_values({str(d / "SLOT"): "auto"}) == []
    batch.assert_called_once()
    script = batch.call_args[0][0]
    assert "echo auto > " in script
    assert f"echo auto > {shlex.quote(str(d / 'SLOT'))};" in script
    assert script.count(" > ") == 1
