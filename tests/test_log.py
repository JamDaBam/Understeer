import logging
import subprocess
import sys
import threading
from unittest import mock

import pytest

from understeer import device, log

_ORIGINAL_POPEN = subprocess.Popen      # never called here: only watched
_REAL_RUN_PRIVILEGED = device.run_privileged
_VERSION_ARGV = ["git", "describe", "--tags", "--always", "--dirty"]
TEST_VERSION = "0000000-test"


@pytest.fixture(autouse=True)
def no_programs(monkeypatch):
    """No test here starts any program, not even git: the version that
    log.setup() names is fixed instead (the tests look for "Understeer"
    and "started", not for the version, as the UI smoke test does).
    subprocess.run and friends go through Popen. Not a sandbox:
    os.system, os.exec*, os.posix_spawn and os.fork are not guarded, the
    code tested here uses none of them."""
    def refuse(args, *a, **kw):
        pytest.fail(f"a test started a program: {args!r}")
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(log, "version", lambda: TEST_VERSION)


@pytest.fixture(autouse=True)
def no_privileged(monkeypatch):
    """Nothing is run as root unless a test puts the real run_privileged()
    back, with subprocess.run replaced."""
    def refuse(script):
        pytest.fail(f"something was run as root: {script!r}")
    monkeypatch.setattr(device, "run_privileged", refuse)


@pytest.fixture(autouse=True)
def no_real_sysfs(monkeypatch, tmp_path_factory):
    """write_values() looks for the tuning folders (is_tuning_path()): here
    never in the real sysfs. The globs point to a folder that isn't
    there, below the base temp folder of the run; nothing is made."""
    nowhere = tmp_path_factory.getbasetemp() / "no-sysfs-here"
    monkeypatch.setattr(device, "SYSFS_GLOB", str(nowhere / "ftec_tuning" / "*"))
    monkeypatch.setattr(device, "RUMBLE_GLOB", str(nowhere / "hid" / "*" / "rumble"))


_REAL_DRIVER = log._driver
DRIVER_VERSION, DRIVER_BUILD = "0.2.3-test", "TESTBUILD0123456789ABCDE"


@pytest.fixture(autouse=True)
def driver_module(tmp_path_factory, monkeypatch):
    """The module folder of the driver, an ordinary folder of its own
    instead of /sys/module/hid_fanatec: log._driver() without a folder
    (as log.setup() and log.debug_info() call it) reads this one; given
    a folder, as test_driver_version_and_build does, it reads that one,
    as ever."""
    module = tmp_path_factory.mktemp("hid_fanatec")
    (module / "version").write_text(f"{DRIVER_VERSION}\n")
    (module / "srcversion").write_text(f"{DRIVER_BUILD}\n")
    monkeypatch.setattr(log, "_driver",
                        lambda module=str(module): _REAL_DRIVER(module))
    return module


@pytest.fixture
def session(tmp_path):
    """Session log in a temporary folder; restored afterwards."""
    hooks = sys.excepthook, threading.excepthook
    path = log.setup(tmp_path / "state" / "understeer.log")
    yield path
    for handler in list(log.log.handlers):
        log.log.removeHandler(handler)
        handler.close()
    log.log.propagate = True
    sys.excepthook, threading.excepthook = hooks


def text(path):
    for handler in log.log.handlers:
        handler.flush()
    return path.read_text()


def test_session_start_is_logged(session):
    assert session.exists()
    content = text(session)
    assert "Understeer" in content and "started" in content
    assert "kernel" in content


def test_previous_session_is_kept(tmp_path):
    path = tmp_path / "understeer.log"
    path.write_text("old session\n")
    (tmp_path / "understeer.previous.log").write_text("older session\n")
    try:
        log.setup(path)
        assert (tmp_path / "understeer.previous.log").read_text() == "old session\n"
        assert "old session" not in path.read_text()
    finally:
        for handler in list(log.log.handlers):
            log.log.removeHandler(handler)
            handler.close()
        log.log.propagate = True


def test_unwritable_folder(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    assert log.setup(blocker / "understeer.log") is None


def test_write_failure_reason_is_logged(session, tmp_path):
    # Writing into a folder fails like the driver rejecting a value would
    target = tmp_path / "FF"
    target.mkdir()
    assert device.write_values({str(target): 200}) == [str(target)]
    content = text(session)
    assert "Could not write FF=200" in content
    assert "WARNING" in content


def test_successful_writes_are_logged(session, tmp_path):
    (tmp_path / "SEN").write_text("900")
    assert device.write_values({str(tmp_path / "SEN"): 540}) == []
    assert "Wrote SEN=540" in text(session)


def test_denied_write_is_logged(session, tmp_path, monkeypatch):
    # No write access: logged as not written, nothing else is tried
    target = tmp_path / "FF"
    target.write_text("70")
    real_open = open

    def deny(path, mode="r", *args, **kwargs):
        if "w" in mode:
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, mode, *args, **kwargs)
    with monkeypatch.context() as m:
        m.setattr("builtins.open", deny)
        assert device.write_values({str(target): 55}) == [str(target)]
    (line,) = [line for line in text(session).splitlines()
               if "No write access" in line]
    assert "WARNING" in line and line.endswith("not written: FF=55")
    assert "password" not in line


def test_failed_password_prompt_is_logged(session, monkeypatch):
    # Only joining the group asks for a password (device.join_group())
    def run(*args, **kwargs):
        raise subprocess.CalledProcessError(126, args[0], stderr="cancelled")
    monkeypatch.setattr(device, "run_privileged", _REAL_RUN_PRIVILEGED)
    monkeypatch.setattr(device.subprocess, "run", run)
    assert device.run_privileged("echo 1 > /x") is False
    content = text(session)
    assert "exit code 126" in content and "cancelled" in content


def logged(session):
    for handler in log.log.handlers:
        handler.flush()
    return session.read_bytes().decode("utf-8")


# -- the safety net of these tests -----------------------------------------
@pytest.fixture
def child(monkeypatch):
    """Watches where the real Popen would start a program."""
    spy = mock.Mock(side_effect=AssertionError("a program was started"))
    monkeypatch.setattr(_ORIGINAL_POPEN, "_execute_child", spy)
    return spy


AS_VERSION = {"cwd": log.DATA_DIR, "stdout": subprocess.PIPE,
              "stderr": subprocess.PIPE, "text": True}


@pytest.mark.parametrize("argv, kwargs", [
    (_VERSION_ARGV, AS_VERSION),                    # also what version() runs
    (_VERSION_ARGV + ["--long"], AS_VERSION),       # one more argument
    (_VERSION_ARGV[:-1], AS_VERSION),
    (_VERSION_ARGV, {**AS_VERSION, "cwd": "/"}),    # elsewhere
    (_VERSION_ARGV, {**AS_VERSION, "executable": "/usr/bin/pkexec"}),
    (_VERSION_ARGV, {**AS_VERSION, "shell": True}),
    (_VERSION_ARGV, {**AS_VERSION, "preexec_fn": print}),
    (_VERSION_ARGV, {**AS_VERSION, "env": {"PATH": "/tmp"}}),
    (_VERSION_ARGV, {**AS_VERSION, "start_new_session": True}),  # unexpected
    (_VERSION_ARGV, {**AS_VERSION, "text": False}),                # wrong values
    (_VERSION_ARGV, {**AS_VERSION, "stdout": None}),
    (["pkexec", "/bin/sh", "-c", "true"], {}), (["sudo", "true"], {}),
    (["su", "-c", "true"], {}), (["doas", "true"], {}), (["true"], {}),
    (["/bin/sh", "-c", "true"], {}), ("git describe", {"shell": True}),
])
def test_no_program_can_be_started(child, argv, kwargs):
    with pytest.raises(pytest.fail.Exception, match="started a program"):
        subprocess.Popen(argv, **kwargs)
    with pytest.raises(pytest.fail.Exception, match="started a program"):
        subprocess.run(argv, **kwargs)
    child.assert_not_called()


def test_no_program_with_more_positional_arguments(child):
    with pytest.raises(pytest.fail.Exception, match="started a program"):
        subprocess.Popen(_VERSION_ARGV, -1, "/usr/bin/pkexec")   # bufsize, executable
    child.assert_not_called()


def test_the_session_log_names_the_fixed_version(child, session):
    # log.setup() ran (in session) with Popen refused and watched
    assert log.version() == TEST_VERSION
    assert f"Understeer {TEST_VERSION} started" in logged(session)
    child.assert_not_called()


def test_nothing_runs_as_root_in_log_tests():
    with pytest.raises(pytest.fail.Exception, match="run as root"):
        device.run_privileged("true")
    with pytest.raises(pytest.fail.Exception, match="run as root"):
        device.join_group()


def test_crash_is_logged(session):
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        sys.excepthook(*sys.exc_info())
    assert "RuntimeError: boom" in text(session)


def test_log_is_capped(tmp_path):
    handler = log._CappedFileHandler(tmp_path / "x.log", max_bytes=200)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger = logging.getLogger("understeer-test-cap")
    logger.addHandler(handler)
    try:
        for i in range(100):
            logger.warning("line %d", i)
    finally:
        logger.removeHandler(handler)
        handler.close()
    content = (tmp_path / "x.log").read_text()
    assert len(content) < 400
    assert content.endswith("log full, further messages are dropped\n")


@pytest.mark.parametrize("mode, how", [
    (0o666, "writable for everyone (udev rule)"),    # an older Understeer rule
    (0o664, " group "),                              # hid-fanatecff rule
    (0o644, " may write"),
])
def test_describe_access(tmp_path, mode, how):
    (tmp_path / "FF").write_text("70")
    (tmp_path / "FF").chmod(mode)
    text = device.describe_access(str(tmp_path))
    assert how in text and text.endswith(": writable")   # we own the file
    assert "groups" not in text             # not all of the user's groups


def test_describe_access_without_settings(tmp_path):
    assert "not readable" in device.describe_access(str(tmp_path / "missing"))


def test_debug_info():
    info = log.debug_info()
    assert info.startswith("Understeer ") and "Log file:" in info


@pytest.fixture
def reads(monkeypatch):
    """The files log.py reads, in order."""
    seen, real = [], log._read

    def record(path):
        seen.append(str(path))
        return real(path)
    monkeypatch.setattr(log, "_read", record)
    return seen


def test_setup_names_the_simulated_driver(reads, session, driver_module):
    assert (f"hid-fanatecff driver: {DRIVER_VERSION} (build {DRIVER_BUILD})"
            in logged(session))
    assert reads.count(f"{driver_module}/version") == 1
    assert reads.count(f"{driver_module}/srcversion") == 1
    assert not [path for path in reads if path.startswith("/sys")]


def test_debug_info_names_the_simulated_driver(reads):
    assert (f"hid-fanatecff driver: {DRIVER_VERSION} (build {DRIVER_BUILD})"
            in log.debug_info())
    assert not [path for path in reads if path.startswith("/sys")]


def test_driver_version_and_build(tmp_path):
    module = tmp_path / "hid_fanatec"
    assert log._driver(module) == "version unknown"          # not loaded
    module.mkdir()
    (module / "srcversion").write_text("B4DFCE6022652E2ABDAE624\n")
    assert log._driver(module) == "version unknown (build B4DFCE6022652E2ABDAE624)"
    (module / "version").write_text("0.2.3\n")
    assert log._driver(module) == "0.2.3 (build B4DFCE6022652E2ABDAE624)"
