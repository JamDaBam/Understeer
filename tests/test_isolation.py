"""The guard of isolation.py, which keeps the UI smoke test away from real
hardware, the real home, the network and privileged programs.

An audit hook can't be removed once installed, so every test that
installs it does so in a child process of its own. Nothing protected is
ever used for real here: what the guard does with real hardware, other
processes or the network is asked of its rules only (Guard._check, which
needs no hook and touches nothing it refuses), and ui_smoke.py itself is
only read, never run here; operations that really
run do so on files below tmp_path, a stand-in for the real home among
them, or are harmless if the guard failed (starting "true", connecting
to a closed port on 127.0.0.1).
"""
import errno
import json
import os
import pathlib
import subprocess
import sys
import textwrap
import threading
import types

import pytest

import isolation
import test_ui

TESTS = pathlib.Path(__file__).resolve().parent
SMOKE = TESTS / "ui_smoke.py"


@pytest.fixture
def place(tmp_path):
    """Folders as the smoke test has them: scratch (writable), a stand-in
    for the real home (denied) with a repository in it (read only)."""
    scratch, home = tmp_path / "scratch", tmp_path / "home"
    repo = home / "repo"
    for folder in (scratch, repo):
        folder.mkdir(parents=True)
    (repo / "code.py").write_text("print('hi')\n")
    (home / "secret").write_text("private\n")
    return {"scratch": scratch, "home": home, "repo": repo}


def rules(place, **kwargs):
    return isolation.Guard(writable=[place["scratch"]], readable=[place["repo"]],
                           denied=[place["home"]], **kwargs)


def run_guarded(place, code, cwd=None, commands=(), loopback=False, before="",
                install=True):
    """Run code with the guard installed, in a child process. attempt(name,
    fn) runs fn and notes "done", "refused" or the error. before runs
    ahead of the guard; with install=False the guard is only made, for
    code to install. Returns (results, violations, no_bytecode)."""
    script = textwrap.dedent("""
        import json, os, sys
        sys.path.insert(0, {tests!r})
        import isolation
        results = {{}}
        def attempt(name, fn):
            try:
                fn()
                results[name] = "done"
            except PermissionError as e:
                results[name] = "refused" if "isolation guard" in str(e) else repr(e)
            except Exception as e:
                results[name] = repr(e)
        SCRATCH, HOME, REPO = {scratch!r}, {home!r}, {repo!r}
    """).format(tests=str(TESTS), scratch=str(place["scratch"]),
                home=str(place["home"]), repo=str(place["repo"]))
    script += textwrap.dedent(before) + textwrap.dedent("""
        guard = isolation.Guard(writable=[{scratch!r}], readable=[{repo!r}],
                                denied=[{home!r}], commands={commands!r},
                                loopback={loopback!r})
        {install}
    """).format(scratch=str(place["scratch"]), home=str(place["home"]),
                repo=str(place["repo"]),
                commands=[(list(a), str(c)) for a, c in commands],
                loopback=loopback, install="guard.install()" if install else "")
    script += textwrap.dedent(code) + textwrap.dedent("""
        print(json.dumps({"results": results, "violations": guard.violations,
                          "no_bytecode": sys.dont_write_bytecode}))
    """)
    out = subprocess.run([sys.executable, "-I", "-B", "-c", script], cwd=cwd or place["scratch"],
                         capture_output=True, text=True, timeout=60,
                         env={"PATH": os.environ.get("PATH", "")})
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout.strip().splitlines()[-1])
    return data["results"], data["violations"], data["no_bytecode"]


# -- in a child process, with the hook installed --------------------------------
def test_allowed_work_goes_on(place):
    results, violations, no_bytecode = run_guarded(place, """
        attempt("write scratch", lambda: open(SCRATCH + "/a", "w").write("x"))
        attempt("read scratch", lambda: open(SCRATCH + "/a").read())
        attempt("read repo", lambda: open(REPO + "/code.py").read())
        attempt("list repo", lambda: os.listdir(REPO))
        attempt("read python", lambda: open(os.__file__).read())
        attempt("write /dev/null", lambda: open("/dev/null", "w").write("x"))
        attempt("own pid", lambda: os.kill(os.getpid(), 0))
    """)
    assert set(results.values()) == {"done"}, results
    assert violations == []
    assert no_bytecode                      # nothing written next to the code


def test_a_refusal_counts_also_when_caught(place):
    results, violations, _ = run_guarded(place, """
        try:
            open(HOME + "/secret").read()
        except OSError:
            pass                            # as code that goes on would
        attempt("read home", lambda: open(HOME + "/secret").read())
    """)
    assert results == {"read home": "refused"}
    assert len(violations) == 2 and all("secret" in v for v in violations)


def test_the_repository_is_read_only(place):
    results, violations, _ = run_guarded(place, """
        attempt("write", lambda: open(REPO + "/code.py", "a").write("x"))
        attempt("new file", lambda: open(REPO + "/new.py", "x"))
        attempt("os.open", lambda: os.open(REPO + "/n", os.O_WRONLY | os.O_CREAT))
        attempt("remove", lambda: os.remove(REPO + "/code.py"))
        attempt("bytecode", lambda: os.mkdir(REPO + "/__pycache__"))
    """)
    assert set(results.values()) == {"refused"}, results
    assert len(violations) == 5
    assert os.listdir(place["repo"]) == ["code.py"]
    assert (place["repo"] / "code.py").read_text() == "print('hi')\n"


def test_every_way_of_writing_a_path_is_checked(place):
    (place["scratch"] / "real").mkdir()
    results, violations, _ = run_guarded(place, """
        import pathlib
        target = HOME + "/x"
        os.symlink(HOME, SCRATCH + "/link")         # a link may be made ...
        attempt("absolute", lambda: open(target, "w"))
        attempt("bytes", lambda: open(os.fsencode(target), "w"))
        attempt("pathlib", lambda: pathlib.Path(target).write_text("x"))
        attempt("dot dot", lambda: open(SCRATCH + "/../home/x", "w"))
        attempt("two slashes", lambda: open("/" + target, "w"))
        attempt("through a link", lambda: open(SCRATCH + "/link/x", "w"))  # ... not used
        attempt("relative", lambda: open("../home/x", "w"))
        os.chdir(SCRATCH + "/real")
        attempt("relative below", lambda: open("../../home/x", "w"))
        attempt("relative inside", lambda: open("y", "w"))
    """)
    assert results.pop("relative inside") == "done"
    assert set(results.values()) == {"refused"}, results
    assert len(violations) == 8
    assert not (place["home"] / "x").exists()


def test_changing_files_outside_is_refused(place):
    home, scratch = place["home"], place["scratch"]
    (home / "dir").mkdir()
    (scratch / "mine").write_text("x")
    results, violations, _ = run_guarded(place, """
        import shutil, tempfile
        S, H = SCRATCH + "/mine", HOME + "/secret"
        attempt("remove", lambda: os.remove(H))
        attempt("unlink", lambda: os.unlink(H))
        attempt("rename out", lambda: os.rename(S, HOME + "/moved"))
        attempt("rename in", lambda: os.rename(H, SCRATCH + "/got"))
        attempt("replace", lambda: os.replace(S, H))
        attempt("mkdir", lambda: os.mkdir(HOME + "/new"))
        attempt("rmdir", lambda: os.rmdir(HOME + "/dir"))
        attempt("chmod", lambda: os.chmod(H, 0o777))
        attempt("chown", lambda: os.chown(H, os.getuid(), -1))
        attempt("link", lambda: os.link(H, SCRATCH + "/hard"))
        attempt("symlink", lambda: os.symlink(S, HOME + "/sym"))
        attempt("truncate", lambda: os.truncate(H, 0))
        attempt("utime", lambda: os.utime(H))
        attempt("copy to", lambda: shutil.copyfile(S, HOME + "/copy"))
        attempt("move", lambda: shutil.move(H, SCRATCH + "/moved"))
        attempt("mkstemp", lambda: tempfile.mkstemp(dir=HOME))
        attempt("mkdtemp", lambda: tempfile.mkdtemp(dir=HOME))
    """)
    assert set(results.values()) == {"refused"}, results
    assert len(violations) == len(results)
    assert sorted(os.listdir(home)) == ["dir", "repo", "secret"]
    assert (home / "secret").read_text() == "private\n"
    assert sorted(os.listdir(scratch)) == ["mine"]


def test_descriptors_are_handled_conservatively(place):
    """In the test folder a dir_fd and fchmod are checked and let through
    (10.5d); other writes through a descriptor stay refused. Refusals of
    dir_fd and fchmod outside: the tests further down."""
    (place["scratch"] / "f").write_text("x")
    (place["scratch"] / "gone").write_text("x")
    results, violations, _ = run_guarded(place, """
        fd = os.open(SCRATCH, os.O_RDONLY)
        attempt("remove with dir_fd", lambda: os.remove("gone", dir_fd=fd))
        f = os.open(SCRATCH + "/f", os.O_RDONLY)
        attempt("fchmod", lambda: os.chmod(f, 0o600))
        attempt("ftruncate path", lambda: os.truncate(f, 0))
        attempt("fchown", lambda: os.fchown(f, os.getuid(), -1))
        attempt("fdopen", lambda: open(f).read())
    """)
    assert results == {"remove with dir_fd": "done", "fchmod": "done",
                       "ftruncate path": "refused", "fchown": "refused",
                       "fdopen": "done"}
    assert len(violations) == 2
    assert (place["scratch"] / "f").read_text() == "x"
    assert (place["scratch"] / "f").stat().st_mode & 0o777 == 0o600
    assert not (place["scratch"] / "gone").exists()


def test_no_folder_descriptor_outside(place):
    """A descriptor of a folder outside the writable ones is never handed
    out, with or without O_DIRECTORY, so a dir_fd from this process can
    only point into them (the guard's os.open checks it as well)."""
    results, violations, _ = run_guarded(place, """
        attempt("repo folder", lambda: os.open(REPO, os.O_RDONLY))
        attempt("repo folder, O_DIRECTORY",
                lambda: os.open(REPO, os.O_RDONLY | os.O_DIRECTORY))
        os.chdir(REPO)
        attempt("current folder", lambda: os.open(".", os.O_RDONLY))
        os.chdir(SCRATCH)
        attempt("scratch folder", lambda: os.close(os.open(SCRATCH, os.O_RDONLY)))
        attempt("file in repo", lambda: os.close(os.open(REPO + "/code.py", os.O_RDONLY)))
    """)
    assert results == {"repo folder": "refused", "repo folder, O_DIRECTORY": "refused",
                       "current folder": "refused", "scratch folder": "done",
                       "file in repo": "done"}
    assert len(violations) == 3
    assert os.listdir(place["repo"]) == ["code.py"]


def test_programs(place):
    scratch = place["scratch"]
    results, violations, _ = run_guarded(place, """
        import subprocess
        attempt("allowed", lambda: subprocess.run(["true"], cwd=SCRATCH, check=True))
        attempt("other args", lambda: subprocess.run(["true", "x"], cwd=SCRATCH))
        attempt("other folder", lambda: subprocess.run(["true"], cwd=REPO))
        attempt("executable", lambda: subprocess.run(["x"], executable="true", cwd=SCRATCH))
        attempt("shell", lambda: subprocess.run("true", shell=True, cwd=SCRATCH))
        attempt("os.system", lambda: os.system("true"))
        attempt("posix_spawn", lambda: os.posix_spawn("/bin/true", ["true"], {}))
        attempt("exec", lambda: os.execv("/bin/true", ["true"]))
    """, commands=[(["true"], scratch)])
    assert results.pop("allowed") == "done"
    assert set(results.values()) == {"refused"}, results
    assert len(violations) == len(results)


def test_sockets_in_a_child(place):
    results, violations, _ = run_guarded(place, """
        import socket
        def connect(ex=False):
            with socket.socket() as s:
                (s.connect_ex if ex else s.connect)(("127.0.0.1", 9))
        attempt("connect", connect)
        attempt("connect_ex", lambda: connect(True))
        attempt("lookup", lambda: socket.getaddrinfo("localhost", 80))
    """)
    assert set(results.values()) == {"refused"}, results
    assert len(violations) == 3


# -- R1: a link followed by ".." resolves as the kernel does ------------------------
@pytest.fixture
def linked(place):
    """scratch/out links out of the test folder (to home/dir), scratch/in
    stays inside it (to scratch/sub/deep)."""
    scratch, home = place["scratch"], place["home"]
    (home / "dir").mkdir()
    (scratch / "sub" / "deep").mkdir(parents=True)
    (scratch / "sub" / "file").write_text("mine\n")
    os.symlink(home / "dir", scratch / "out")
    os.symlink(scratch / "sub" / "deep", scratch / "in")
    return place


def test_a_link_then_dot_dot_out_of_the_test_folder_is_refused(linked):
    """scratch/out/../x is home/x: the link first, then "..". Checked as
    written alone it would look like scratch/x."""
    results, violations, _ = run_guarded(linked, """
        attempt("read", lambda: open(SCRATCH + "/out/../secret").read())
        attempt("write", lambda: open(SCRATCH + "/out/../planted", "w").write("x"))
        attempt("write below a missing folder",
                lambda: open(SCRATCH + "/out/../missing/x", "w"))
        attempt("mkdir", lambda: os.mkdir(SCRATCH + "/out/../made"))
        attempt("relative", lambda: open("out/../secret").read())
        attempt("folder descriptor", lambda: os.open(SCRATCH + "/out/..", os.O_RDONLY))
    """)
    assert set(results.values()) == {"refused"}, results
    assert len(violations) == 6
    assert sorted(os.listdir(linked["home"])) == ["dir", "repo", "secret"]


def test_a_link_then_dot_dot_inside_the_test_folder_is_allowed(linked):
    results, violations, _ = run_guarded(linked, """
        attempt("read", lambda: open(SCRATCH + "/in/../file").read())
        attempt("write", lambda: open(SCRATCH + "/in/../new", "w").write("x"))
        attempt("folder descriptor",
                lambda: os.close(os.open(SCRATCH + "/in/..", os.O_RDONLY)))
    """)
    assert set(results.values()) == {"done"}, results
    assert violations == []
    assert (linked["scratch"] / "sub" / "new").read_text() == "x"


def test_a_folder_given_with_dot_dot_is_refused(linked):
    """What such a folder means depends on the links in it: refused rather
    than guessed."""
    out = linked["scratch"] / "out" / ".."
    for kwargs in ({"writable": [out]},
                   {"writable": [linked["scratch"]], "readable": [out]},
                   {"writable": [linked["scratch"]], "denied": [out]}):
        with pytest.raises(ValueError):
            isolation.Guard(**kwargs)


def test_a_test_folder_through_a_link_and_dot_dot_is_seen(linked, tmp_path):
    """check_environment resolves the folders the same way."""
    (tmp_path / "t").mkdir()
    env = test_ui.isolated_env(tmp_path / "t", "99")
    env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={env['XDG_RUNTIME_DIR']}/dbus-abc"
    env["XDG_CACHE_HOME"] = str(tmp_path / "t" / "out" / ".." / "cache")
    os.symlink(linked["home"] / "dir", tmp_path / "t" / "out")
    assert any("XDG_CACHE_HOME is not below" in p
               for p in isolation.check_environment(tmp_path / "t", env))


# -- 10.5d: folder descriptors, the guard's os.open and fchmod ---------------------
# What is refused here only ever aims at the stand-ins below tmp_path. Where
# a broken guard could change something, the test either asks the rules
# alone (Guard._check, the hook not installed) or hands the wrapper a spy
# for the real os.open that opens nothing; the stand-ins are also made read
# only (sealed) and are compared afterwards, in every case.
FLAGS = os.O_RDONLY | os.O_CLOEXEC          # as an os.open event tells O_RDONLY


def snapshot(folder):
    """Every entry below folder: path, mode and, for files, contents."""
    found = {}
    for root, dirs, files in os.walk(folder):
        for name in dirs + files:
            p = pathlib.Path(root, name)
            st = p.lstat()
            found[str(p.relative_to(folder))] = (
                st.st_mode, p.read_bytes() if p.is_file() and not p.is_symlink() else None)
    return found


@pytest.fixture
def sealed(place):
    """place with the stand-ins of the home and the repository read only
    (0500 folders, 0400 files) as a second barrier, and as they were
    again afterwards. Not the only barrier: tests compare them as well."""
    items = [place["home"] / "secret", place["repo"] / "code.py", place["repo"],
             place["home"]]
    modes = {p: p.stat().st_mode & 0o777 for p in items}
    for p in items:
        p.chmod(0o400 if p.is_file() else 0o500)
    yield place
    for p in items:
        p.chmod(modes[p])


@pytest.fixture
def fds(place):
    """Folder descriptors of scratch, home and repo, opened here, where no
    guard is installed."""
    opened = {name: os.open(place[name], os.O_RDONLY | os.O_DIRECTORY)
              for name in ("scratch", "home", "repo")}
    yield opened
    for fd in opened.values():
        os.close(fd)


class Spy:
    """Stands in for the real os.open of a guard: notes each call. It
    opens nothing unless real (then the real posix.open, for reading
    folders only) or given fd (then hands out a duplicate of it); event
    is called first, as CPython raises the event before opening."""

    def __init__(self, fd=None, real=False, raises=None, event=None):
        self.fd, self.real, self.raises, self.event = fd, real, raises, event
        self.calls, self.handed = [], []

    def __call__(self, path, flags, mode=0o777, *, dir_fd=None):
        self.calls.append((path, flags, mode, dir_fd))
        if self.event:
            self.event(path, flags)
        if self.raises:
            raise self.raises
        if self.real:
            assert flags & os.O_DIRECTORY and not flags & isolation._WRITE_FLAGS
            fd = isolation.posix.open(path, flags, mode, dir_fd=dir_fd)
        elif self.fd is not None:
            fd = os.dup(self.fd)
        else:
            raise AssertionError(f"the spy opens nothing: {path!r}")
        self.handed.append(fd)
        return fd


def as_cpython(guard, tell=lambda path, flags: (path, None, flags | os.O_CLOEXEC)):
    """An event for a Spy: the guard's hook called with what CPython's
    os.open tells (or what tell makes of it)."""
    return lambda path, flags: guard._hook("open", tell(path, flags))


def test_changes_below_a_folder_descriptor_in_the_test_folder(place):
    """The current folder is the read only repository: a dir_fd that was
    taken for it would refuse all of this."""
    scratch = place["scratch"]
    (scratch / "sub").mkdir()
    (scratch / "old").write_text("x")
    results, violations, _ = run_guarded(place, """
        sfd = os.open(SCRATCH, os.O_RDONLY | os.O_DIRECTORY)
        sub = os.open(SCRATCH + "/sub", os.O_RDONLY | os.O_DIRECTORY)
        attempt("create", lambda: os.close(os.open(
            "new", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=sfd)))
        attempt("read", lambda: os.close(os.open("old", os.O_RDONLY, dir_fd=sfd)))
        attempt("folder without O_DIRECTORY",
                lambda: os.close(os.open("sub", os.O_RDONLY, dir_fd=sfd)))
        attempt("mkdir", lambda: os.mkdir("made", 0o700, dir_fd=sfd))
        attempt("rename", lambda: os.rename("old", "moved", src_dir_fd=sfd, dst_dir_fd=sub))
        attempt("link", lambda: os.link("new", "linked", src_dir_fd=sfd, dst_dir_fd=sub))
        attempt("replace", lambda: os.replace("linked", "new2", src_dir_fd=sub,
                                              dst_dir_fd=sfd))
        attempt("unlink", lambda: os.unlink("moved", dir_fd=sub))
    """, cwd=place["repo"])
    assert set(results.values()) == {"done"}, results
    assert violations == []
    assert sorted(os.listdir(scratch)) == ["made", "new", "new2", "sub"]
    assert os.listdir(scratch / "sub") == []
    assert os.listdir(place["repo"]) == ["code.py"]


def test_a_folder_descriptor_from_outside_is_refused(sealed):
    """Descriptors of the home and repository stand-ins, opened before the
    guard: nothing below them, not even reading (D4)."""
    place = sealed
    (place["scratch"] / "x").write_text("x")
    home = snapshot(place["home"])
    results, violations, _ = run_guarded(place, """
        attempt("create", lambda: os.open("planted", os.O_WRONLY | os.O_CREAT, 0o600,
                                          dir_fd=hfd))
        attempt("truncate", lambda: os.open("secret", os.O_WRONLY | os.O_TRUNC, dir_fd=hfd))
        attempt("read home", lambda: os.open("secret", os.O_RDONLY, dir_fd=hfd))
        attempt("read repo", lambda: os.open("code.py", os.O_RDONLY, dir_fd=rfd))
        attempt("folder", lambda: os.open("repo", os.O_RDONLY, dir_fd=hfd))
        attempt("mkdir", lambda: os.mkdir("made", dir_fd=hfd))
        attempt("remove", lambda: os.remove("secret", dir_fd=hfd))
        attempt("rename out", lambda: os.rename("secret", "got", src_dir_fd=hfd,
                                                dst_dir_fd=sfd))
        attempt("rename in", lambda: os.rename("x", "planted", src_dir_fd=sfd,
                                               dst_dir_fd=hfd))
        attempt("link out", lambda: os.link("secret", "hard", src_dir_fd=hfd,
                                            dst_dir_fd=sfd))
    """, before="""
        hfd = os.open(HOME, os.O_RDONLY | os.O_DIRECTORY)
        rfd = os.open(REPO, os.O_RDONLY | os.O_DIRECTORY)
        sfd = os.open(SCRATCH, os.O_RDONLY | os.O_DIRECTORY)
    """)
    assert set(results.values()) == {"refused"}, results
    assert len(violations) == len(results) == 10
    assert snapshot(place["home"]) == home
    assert os.listdir(place["scratch"]) == ["x"]


def test_relative_os_open_without_the_wrapper_is_refused(place):
    """posix.open and an os.open kept from before the guard: a relative
    path is refused before anything is opened (nothing made); an absolute
    one is checked as before."""
    (place["scratch"] / "there").write_text("x")
    results, violations, _ = run_guarded(place, """
        attempt("posix read", lambda: posix.open("there", os.O_RDONLY))
        attempt("posix create", lambda: posix.open("made", os.O_WRONLY | os.O_CREAT, 0o600))
        attempt("kept read", lambda: kept("there", os.O_RDONLY))
        attempt("kept create", lambda: kept("made2", os.O_WRONLY | os.O_CREAT, 0o600))
        attempt("posix with dir_fd", lambda: posix.open("there", os.O_RDONLY, dir_fd=sfd))
        attempt("absolute in", lambda: os.close(posix.open(SCRATCH + "/there", os.O_RDONLY)))
        attempt("absolute out", lambda: posix.open(REPO + "/made", os.O_WRONLY | os.O_CREAT,
                                                   0o600))
        attempt("the guard's os.open", lambda: os.close(os.open("there", os.O_RDONLY)))
        results["replaced"] = os.open is not posix.open and kept is posix.open
    """, before="""
        import posix
        kept = os.open
        sfd = os.open(SCRATCH, os.O_RDONLY | os.O_DIRECTORY)
    """)
    assert results == {"posix read": "refused", "posix create": "refused",
                       "kept read": "refused", "kept create": "refused",
                       "posix with dir_fd": "refused", "absolute in": "done",
                       "absolute out": "refused", "the guard's os.open": "done",
                       "replaced": True}
    assert len(violations) == 6
    assert os.listdir(place["scratch"]) == ["there"]
    assert os.listdir(place["repo"]) == ["code.py"]


def test_two_paths_each_with_their_own_descriptor(sealed):
    """A dir_fd stands for its own path only: the other one, without a
    dir_fd, is relative to the current folder (the read only repository)."""
    place = sealed
    (place["scratch"] / "a").write_text("a")
    (place["scratch"] / "b").write_text("b")
    home, repo = snapshot(place["home"]), snapshot(place["repo"])
    results, violations, _ = run_guarded(place, """
        sfd = os.open(SCRATCH, os.O_RDONLY | os.O_DIRECTORY)
        attempt("rename into the current folder",
                lambda: os.rename("a", "a2", src_dir_fd=sfd))
        attempt("rename from the current folder",
                lambda: os.rename("code.py", "c", dst_dir_fd=sfd))
        attempt("link into the current folder", lambda: os.link("a", "a3", src_dir_fd=sfd))
        attempt("replace from outside",
                lambda: os.replace("secret", "s", src_dir_fd=hfd, dst_dir_fd=sfd))
        attempt("replace to outside",
                lambda: os.replace("b", "secret", src_dir_fd=sfd, dst_dir_fd=hfd))
        attempt("rename inside", lambda: os.rename("a", "a4", src_dir_fd=sfd, dst_dir_fd=sfd))
    """, cwd=place["repo"], before="""
        hfd = os.open(HOME, os.O_RDONLY | os.O_DIRECTORY)
    """)
    assert results.pop("rename inside") == "done"
    assert set(results.values()) == {"refused"}, results
    assert len(violations) == 5
    assert sorted(os.listdir(place["scratch"])) == ["a4", "b"]
    assert snapshot(place["home"]) == home and snapshot(place["repo"]) == repo


def test_leaving_a_folder_descriptor_is_refused(linked):
    """By "..", or by a link (scratch/out leads to home/dir)."""
    home = snapshot(linked["home"])
    results, violations, _ = run_guarded(linked, """
        sfd = os.open(SCRATCH, os.O_RDONLY | os.O_DIRECTORY)
        attempt("dot dot", lambda: os.open("../home/secret", os.O_RDONLY, dir_fd=sfd))
        attempt("link then dot dot",
                lambda: os.open("out/../secret", os.O_RDONLY, dir_fd=sfd))
        attempt("through a link", lambda: os.open("out/x", os.O_WRONLY | os.O_CREAT, 0o600,
                                                  dir_fd=sfd))
        attempt("folder through a link", lambda: os.open("out", os.O_RDONLY, dir_fd=sfd))
        attempt("mkdir through a link", lambda: os.mkdir("out/made", dir_fd=sfd))
        attempt("a link inside", lambda: os.close(os.open("in/../file", os.O_RDONLY,
                                                          dir_fd=sfd)))
    """)
    assert results.pop("a link inside") == "done"
    assert set(results.values()) == {"refused"}, results
    assert len(violations) == 5
    assert snapshot(linked["home"]) == home


def test_fchmod_of_an_own_file_and_folder(place):
    (place["scratch"] / "f").write_text("x")
    (place["scratch"] / "d").mkdir()
    results, violations, _ = run_guarded(place, """
        f = os.open(SCRATCH + "/f", os.O_RDONLY)
        d = os.open(SCRATCH + "/d", os.O_RDONLY | os.O_DIRECTORY)
        attempt("file", lambda: os.fchmod(f, 0o640))
        attempt("folder", lambda: os.fchmod(d, 0o750))
        attempt("chmod of a descriptor", lambda: os.chmod(f, 0o600))
    """)
    assert set(results.values()) == {"done"}, results
    assert violations == []
    assert (place["scratch"] / "f").stat().st_mode & 0o777 == 0o600
    assert (place["scratch"] / "d").stat().st_mode & 0o777 == 0o750


def test_builtin_open_and_io_open_are_as_before(place):
    (place["scratch"] / "a").write_text("x")
    results, violations, _ = run_guarded(place, """
        import io, posix
        sfd = os.open(SCRATCH, os.O_RDONLY | os.O_DIRECTORY)
        attempt("open to write", lambda: open("b", "w").close())
        attempt("open to read", lambda: open("a").read())
        attempt("io.open", lambda: io.open("a", "rb").close())
        attempt("opener with the guard's os.open", lambda: open(
            "c", "w", opener=lambda p, f: os.open(p, f, 0o600, dir_fd=sfd)).close())
        attempt("opener with posix.open", lambda: open(
            "d", "w", opener=lambda p, f: posix.open(p, f, 0o600)).close())
        attempt("open of a descriptor", lambda: open(os.open("a", os.O_RDONLY)).read())
        attempt("relative out", lambda: open("../home/x", "w"))
    """)
    assert results == {"open to write": "done", "open to read": "done", "io.open": "done",
                       "opener with the guard's os.open": "done",
                       "opener with posix.open": "refused", "open of a descriptor": "done",
                       "relative out": "refused"}
    assert len(violations) == 2
    assert sorted(os.listdir(place["scratch"])) == ["a", "b", "c"]
    assert not (place["home"] / "x").exists()


def test_install_refuses_a_replaced_os_open(place):
    results, violations, _ = run_guarded(place, """
        os.open = lambda *args, **kwargs: -1
        try:
            guard.install()
            results["install"] = "done"
        except RuntimeError as e:
            results["install"] = "stopped" if "replaced" in str(e) else repr(e)
    """, install=False)
    assert results == {"install": "stopped"}
    assert violations == []


def test_cpython_audit_events_are_as_the_guard_takes_them(tmp_path):
    """What the guard relies on, seen by a hook that only notes events
    (no guard), all in tmp_path: os.open's event has no dir_fd, no mode
    and the flags with O_CLOEXEC; the os module tells -1 for no dir_fd
    and for AT_FDCWD (-100 on Linux); an explicit -1 with a relative path
    fails (EBADF) and makes nothing; fchmod and unlink, replace and link
    raise the events of chmod, remove, rename and link."""
    script = textwrap.dedent("""
        import json, os, sys
        seen, out = [], {}
        def hook(event, args):
            if event in ("open", "os.mkdir", "os.chmod", "os.remove", "os.rename",
                         "os.link"):
                seen.append([event, [a if isinstance(a, (int, str, type(None)))
                                     else repr(a) for a in args]])
        sys.addaudithook(hook)
        fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
        def step(name, fn):
            seen.clear()
            try:
                fn()
                out[name] = [list(seen), None]
            except OSError as e:
                out[name] = [list(seen), e.errno]
        f = []
        step("os.open", lambda: f.append(os.open("f", os.O_WRONLY | os.O_CREAT, 0o600,
                                                 dir_fd=fd)))
        step("builtin open", lambda: open("b", "w").close())
        step("mkdir", lambda: os.mkdir("m"))
        step("mkdir AT_FDCWD", lambda: os.mkdir("m2", dir_fd=-100))
        step("mkdir dir_fd", lambda: os.mkdir("m3", dir_fd=fd))
        step("mkdir -1", lambda: os.mkdir("m4", dir_fd=-1))
        step("fchmod", lambda: os.fchmod(f[0], 0o640))
        step("link", lambda: os.link("f", "h", src_dir_fd=fd, dst_dir_fd=fd))
        step("unlink", lambda: os.unlink("h", dir_fd=fd))
        step("replace", lambda: os.replace("m", "n", src_dir_fd=fd, dst_dir_fd=fd))
        print(json.dumps({"out": out, "fd": fd, "f": f[0]}))
    """)
    run = subprocess.run([sys.executable, "-I", "-B", "-c", script], cwd=tmp_path,
                         capture_output=True, text=True, timeout=60,
                         env={"PATH": os.environ.get("PATH", "")})
    assert run.returncode == 0, run.stderr
    data = json.loads(run.stdout.strip().splitlines()[-1])
    fd, f, out = data["fd"], data["f"], data["out"]
    # builtins.open: one "open" event, with its mode as a str (never None)
    [[[event, [path, mode, _flags]]], error] = out.pop("builtin open")
    assert (event, path, isinstance(mode, str), error) == ("open", "b", True, None)
    assert out == {
        "os.open": [[["open", ["f", None, os.O_WRONLY | os.O_CREAT | os.O_CLOEXEC]]], None],
        "mkdir": [[["os.mkdir", ["m", 0o777, -1]]], None],
        "mkdir AT_FDCWD": [[["os.mkdir", ["m2", 0o777, -1]]], None],
        "mkdir dir_fd": [[["os.mkdir", ["m3", 0o777, fd]]], None],
        "mkdir -1": [[["os.mkdir", ["m4", 0o777, -1]]], errno.EBADF],
        "fchmod": [[["os.chmod", [f, 0o640, -1]]], None],
        "link": [[["os.link", ["f", "h", fd, fd]]], None],
        "unlink": [[["os.remove", ["h", fd]]], None],
        "replace": [[["os.rename", ["m", "n", fd, fd]]], None],
    }
    assert sorted(os.listdir(tmp_path)) == ["b", "f", "m2", "m3", "n"]


# -- 10.5d: the os.open calls of the wrapper, by the rules alone -------------------
class Text(str):
    """A str of another type: never taken for a plain str."""


@pytest.mark.parametrize("calls, path", [
    ([], "f"),
    ([(b"f", FLAGS, False)], "f"),
    ([("g", FLAGS, False)], "f"),
    ([("f", os.O_WRONLY | os.O_CLOEXEC, False)], "f"),
    ([("f", FLAGS, True)], "f"),
    ([("f", FLAGS, False), ("g", FLAGS, False)], "f"),
    ([("f", FLAGS, False)], Text("f")),
], ids=["no-call", "bytes-for-str", "other-path", "other-flags", "used-up",
        "not-innermost", "str-subclass"])
def test_a_relative_os_open_event_needs_its_own_call(place, fds, calls, path):
    guard = rules(place)
    for p, flags, seen in calls:
        call = isolation._Call(p, flags, fds["scratch"])
        call.seen = seen
        guard._calls().append(call)
    why = guard._check("open", (path, None, FLAGS))
    assert why and "relative os.open()" in why
    assert [c.seen for c in guard._calls()] == [seen for *_, seen in calls]


def test_a_call_is_used_once(place, fds):
    guard = rules(place)
    call = isolation._Call("f", FLAGS, fds["scratch"])
    guard._calls().append(call)
    assert guard._check("open", ("f", None, FLAGS)) is None
    assert call.seen
    assert "relative os.open()" in guard._check("open", ("f", None, FLAGS))


def test_calls_of_another_thread_dont_count(place, fds):
    guard = rules(place)
    found, ready, go = {}, threading.Event(), threading.Event()

    def other():
        guard._calls().append(isolation._Call("f", FLAGS, fds["scratch"]))
        ready.set()
        go.wait(10)
        found["own thread"] = guard._check("open", ("f", None, FLAGS))
    thread = threading.Thread(target=other)
    thread.start()
    assert ready.wait(10)
    found["this thread"] = guard._check("open", ("f", None, FLAGS))
    go.set()
    thread.join(10)
    assert "relative os.open()" in found["this thread"]
    assert found["own thread"] is None


def test_builtin_open_is_never_taken_for_os_open(place, fds):
    guard = rules(place)
    call = isolation._Call("f", FLAGS, fds["scratch"])
    guard._calls().append(call)
    guard._check("open", ("f", "r", FLAGS))         # relative to the current folder
    assert not call.seen
    assert guard._check("open", ("f", None, FLAGS)) is None and call.seen


@pytest.mark.parametrize("where, flags, allowed", [
    ("scratch/f", os.O_RDONLY, True),
    ("scratch/f", os.O_WRONLY | os.O_CREAT, True),
    ("scratch", os.O_RDONLY, True),
    ("home/secret", os.O_RDONLY, False),
    ("repo/code.py", os.O_WRONLY | os.O_TRUNC, False),
    ("repo", os.O_RDONLY, False),
])
def test_an_absolute_os_open_event_is_checked_as_before(place, where, flags, allowed):
    base, _, rest = where.partition("/")
    path = str(place[base] / rest) if rest else str(place[base])
    why = rules(place)._check("open", (path, None, flags | os.O_CLOEXEC))
    assert (why is None) == allowed, why


def wrapper_target(place, name, opened):
    """(path, flags, dir_fd) for test_the_wrapper_refuses_before_the_real_open;
    descriptors it opens go to opened."""
    scratch, home, repo = place["scratch"], place["home"], place["repo"]

    def keep(path, flags=os.O_RDONLY | os.O_DIRECTORY):
        opened.append(os.open(path, flags))
        return opened[-1]
    if name == "absolute-outside":
        return str(home / "planted"), os.O_WRONLY | os.O_CREAT, None
    if name == "dir_fd-outside":
        return "planted", os.O_WRONLY | os.O_CREAT, keep(home)
    if name == "reading-below-repo":
        return "code.py", os.O_RDONLY, keep(repo)
    if name == "dot-dot":
        return "../home/secret", os.O_RDONLY, keep(scratch)
    if name == "file-as-dir_fd":
        (scratch / "f").write_text("x")
        return "f", os.O_RDONLY, keep(scratch / "f", os.O_RDONLY)
    if name == "repo-folder":
        return str(repo), os.O_RDONLY, None
    if name == "repo-file-truncated":
        return str(repo / "code.py"), os.O_WRONLY | os.O_TRUNC, None
    return "f", os.O_RDONLY, {"dir_fd-minus-one": -1, "AT_FDCWD": -100,
                              "never-opened": 10 ** 6}[name]


@pytest.mark.parametrize("name", [
    "absolute-outside", "dir_fd-outside", "reading-below-repo", "dot-dot",
    "dir_fd-minus-one", "AT_FDCWD", "never-opened", "file-as-dir_fd",
    "repo-folder", "repo-file-truncated"])
def test_the_wrapper_refuses_before_the_real_open(sealed, name):
    """Checked by the wrapper itself, before the real os.open (a spy that
    opens nothing) and with no hook installed: refused once, nothing
    called, no call left."""
    place, opened = sealed, []
    try:
        path, flags, dir_fd = wrapper_target(place, name, opened)
        guard = rules(place)
        guard._real_open = spy = Spy()
        with pytest.raises(PermissionError, match="isolation guard"):
            guard._open(path, flags, dir_fd=dir_fd)
    finally:
        for fd in opened:
            os.close(fd)
    assert spy.calls == []
    assert len(guard.violations) == 1 and guard._calls() == []


def test_a_missing_event_closes_and_refuses(place):
    """No event for an os.open the wrapper let through (no hook here): an
    error of the guard, the descriptor closed again. The real os.open is
    a spy handing out a duplicate of a file in the test folder."""
    (place["scratch"] / "f").write_text("x")
    f = os.open(place["scratch"] / "f", os.O_RDONLY)
    try:
        guard = rules(place)
        guard._real_open = spy = Spy(fd=f)
        with pytest.raises(PermissionError, match="no event"):
            guard._open(str(place["scratch"] / "f"), os.O_RDONLY)
    finally:
        os.close(f)
    assert len(spy.calls) == 1 and len(guard.violations) == 1
    with pytest.raises(OSError) as e:
        os.fstat(spy.handed[0])
    assert e.value.errno == errno.EBADF


def test_the_wrapper_takes_the_arguments_once(place, fds):
    """__fspath__ and __index__ once, before the call is noted; the real
    os.open and the matching get a plain str and int, so nothing of the
    caller runs in between and no object is compared by identity."""
    class Strange(str):
        def __eq__(self, other):
            raise AssertionError("compared")
        __hash__ = str.__hash__

        def __str__(self):
            raise AssertionError("made a str")

    class Where:
        count = 0

        def __fspath__(self):
            Where.count += 1
            return Strange("f")

    class Flags:
        count = 0

        def __index__(self):
            Flags.count += 1
            return os.O_RDONLY

    (place["scratch"] / "f").write_text("x")
    guard = rules(place)
    guard._real_open = spy = Spy(fd=fds["scratch"], event=as_cpython(guard))
    fd = guard._open(Where(), Flags(), dir_fd=fds["scratch"])
    os.close(fd)
    path, flags, mode, dir_fd = spy.calls[0]
    assert (type(path), path, type(flags), flags) == (str, "f", int, os.O_RDONLY)
    assert (mode, dir_fd) == (0o777, fds["scratch"])
    assert Where.count == Flags.count == 1
    assert guard.violations == [] and guard._calls() == []


class Broken:
    def __fspath__(self):
        raise ValueError("no path")


@pytest.mark.parametrize("case", ["real-open-fails", "refused", "path-fails",
                                  "flags-fail"])
def test_no_call_is_left_behind(place, fds, case):
    guard = rules(place)
    guard._real_open = Spy(raises=FileNotFoundError(errno.ENOENT, "gone"))
    path, flags = {"real-open-fails": ("f", os.O_RDONLY),
                   "refused": ("../home/secret", os.O_RDONLY),
                   "path-fails": (Broken(), os.O_RDONLY),
                   "flags-fail": ("f", "x")}[case]
    with pytest.raises((OSError, ValueError, TypeError)):
        guard._open(path, flags, dir_fd=fds["scratch"])
    assert guard._calls() == []
    assert "relative os.open()" in guard._check("open", ("f", None, FLAGS))


def test_the_self_test_passes_on_the_events_expected(place):
    """With events as CPython raises them; the real os.open only reads the
    test folder (the spy refuses anything else)."""
    guard = rules(place)
    guard._real_open = spy = Spy(real=True, event=as_cpython(guard))
    guard._self_test()
    assert guard.violations == [] and guard._calls() == []
    assert [(c[0], c[3] is None) for c in spy.calls] == \
        [(str(place["scratch"]), True), (".", False)]


@pytest.mark.parametrize("tell", [
    None,
    lambda path, flags: (path, "r", flags | os.O_CLOEXEC),
    lambda path, flags: (path, None, flags ^ os.O_DIRECTORY),
    lambda path, flags: (os.fsencode(path), None, flags | os.O_CLOEXEC),
    "twice",
], ids=["no-event", "with-a-mode", "other-flags", "as-bytes", "twice"])
def test_the_self_test_stops_on_other_events(place, tell):
    guard = rules(place)
    if tell is None:
        event = None
    elif tell == "twice":
        once = as_cpython(guard)

        def event(path, flags):
            once(path, flags)
            once(path, flags)
    else:
        event = as_cpython(guard, tell)
    guard._real_open = Spy(real=True, event=event)
    with pytest.raises(RuntimeError, match="self test"):
        guard._self_test()
    assert guard._calls() == []


def test_the_self_test_needs_a_writable_folder(tmp_path):
    guard = isolation.Guard(writable=[tmp_path / "missing"])
    guard._real_open = spy = Spy()
    with pytest.raises(RuntimeError, match="no writable folder"):
        guard._self_test()
    assert spy.calls == []


def test_the_self_test_stops_if_relative_events_get_through(place, monkeypatch):
    guard = rules(place)
    guard._real_open = spy = Spy()
    monkeypatch.setattr(guard, "_os_open_event", lambda path, flags: None)
    with pytest.raises(RuntimeError, match="without a call"):
        guard._self_test()
    assert spy.calls == []


# -- 10.5d: dir_fd and fchmod, by the rules alone ----------------------------------
@pytest.mark.parametrize("event, args", [
    ("os.rmdir", ("d", "FD")),
    ("os.chmod", ("f", 0o600, "FD")),
    ("os.chown", ("f", 0, 0, "FD")),
    ("os.utime", ("f", None, None, "FD")),
    ("os.symlink", ("x", "l", "FD")),
    ("os.fwalk", ("d", True, None, False, "FD")),
    ("glob.glob/2", ("*", False, None, "FD")),
    ("shutil.rmtree", ("d", "FD")),
])
def test_other_calls_below_a_folder_descriptor_stay_refused(place, fds, event, args):
    args = tuple(fds["scratch"] if a == "FD" else a for a in args)
    assert "relative to a folder descriptor" in rules(place)._check(event, args)


@pytest.mark.parametrize("event, args", [
    ("os.fwalk", ("d", True, None, False, -1)),
    ("glob.glob/2", ("*", False, None, -1)),
    ("shutil.rmtree", ("d", -1)),
])
def test_events_of_python_code_take_only_none_for_no_dir_fd(place, event, args):
    assert "relative to a folder descriptor" in rules(place)._check(event, args)


@pytest.mark.parametrize("kind", ["never-opened", "file", "pipe", "negative", "outside"])
def test_a_dir_fd_that_is_no_test_folder_is_refused(place, fds, kind):
    (place["scratch"] / "f").write_text("x")
    opened = []
    try:
        if kind == "file":
            opened.append(os.open(place["scratch"] / "f", os.O_RDONLY))
        elif kind == "pipe":
            opened.extend(os.pipe())
        dir_fd = {"never-opened": 10 ** 6, "negative": -5,
                  "outside": fds["home"]}.get(kind, opened[0] if opened else None)
        why = rules(place)._check("os.mkdir", ("x", 0o700, dir_fd))
    finally:
        for fd in opened:
            os.close(fd)
    assert why and "folder descriptor" in why


@pytest.mark.parametrize("flags", [
    os.O_RDONLY, os.O_WRONLY, os.O_RDWR, os.O_WRONLY | os.O_CREAT,
    os.O_WRONLY | os.O_TRUNC, os.O_WRONLY | os.O_APPEND, os.O_RDONLY | os.O_DIRECTORY,
], ids=["read", "write", "read-write", "create", "truncate", "append", "folder"])
def test_flags_below_a_folder_descriptor(place, fds, flags):
    """Only below a test folder, whatever the flags (D4: reading too)."""
    for where, allowed in (("scratch", True), ("home", False), ("repo", False)):
        guard = rules(place)
        guard._calls().append(isolation._Call("f", flags | os.O_CLOEXEC, fds[where]))
        why = guard._check("open", ("f", None, flags | os.O_CLOEXEC))
        assert (why is None) == allowed, (where, why)


def fchmod_target(place, kind, monkeypatch, opened):
    """A descriptor fchmod must be refused for, opened here (no guard)."""
    scratch, home = place["scratch"], place["home"]

    def keep(fd):
        opened.append(fd)
        return fd
    if kind == "hard-link":
        os.link(home / "secret", scratch / "hard")
        return keep(os.open(scratch / "hard", os.O_RDONLY))
    if kind == "deleted":
        (scratch / "gone").write_text("x")
        fd = keep(os.open(scratch / "gone", os.O_RDONLY))
        os.remove(scratch / "gone")
        return fd
    if kind == "outside-file":
        return keep(os.open(home / "secret", os.O_RDONLY))
    if kind == "outside-folder":
        return keep(os.open(home, os.O_RDONLY | os.O_DIRECTORY))
    if kind == "pipe":
        read, write = os.pipe()
        keep(write)
        return keep(read)
    if kind == "device":
        return keep(os.open("/dev/null", os.O_RDONLY))
    # /proc tells a path in the test folder, but of another file
    (scratch / "f").write_text("x")
    (scratch / "other").write_text("x")
    monkeypatch.setattr(isolation, "_fd_path", lambda fd: str(scratch / "f"))
    return keep(os.open(scratch / "other", os.O_RDONLY))


@pytest.mark.parametrize("kind", ["hard-link", "deleted", "outside-file", "outside-folder",
                                  "pipe", "device", "proc-tells-another-file"])
def test_fchmod_only_of_checked_files_and_folders(place, monkeypatch, kind):
    """The rules asked with the event of os.fchmod: nothing is changed."""
    opened = []
    try:
        fd = fchmod_target(place, kind, monkeypatch, opened)
        why = rules(place)._check("os.chmod", (fd, 0o600, -1))
    finally:
        for f in opened:
            os.close(f)
    assert why and "mode change" in why
    assert (place["home"] / "secret").read_text() == "private\n"


def test_a_folder_descriptor_is_taken_by_what_it_is(place, fds, monkeypatch):
    """A /proc path in the test folder is not enough: it must be that very
    folder."""
    guard = rules(place)
    assert guard._check("os.mkdir", ("x", 0o700, fds["scratch"])) is None
    monkeypatch.setattr(isolation, "_fd_path", lambda fd: str(place["scratch"]))
    assert "folder descriptor" in guard._check("os.mkdir", ("x", 0o700, fds["home"]))
    assert not (place["scratch"] / "x").exists()


# -- R2: the real home is the user's, whatever HOME says ----------------------------
def user(home):
    """A stand-in for pwd.getpwuid that tells home as the user's home."""
    return lambda _uid: types.SimpleNamespace(pw_dir=str(home))


def test_one_home_when_both_agree(place):
    env = {"UNDERSTEER_TEST_REAL_HOME": str(place["home"])}
    assert isolation.protected_homes(env, getpwuid=user(place["home"])) == \
        [str(place["home"])]


def test_both_homes_when_home_was_changed(place, tmp_path):
    other = tmp_path / "other-home"
    other.mkdir()
    env = {"UNDERSTEER_TEST_REAL_HOME": str(other)}
    assert isolation.protected_homes(env, getpwuid=user(place["home"])) == \
        [str(other), str(place["home"])]


def test_both_homes_are_protected_the_repository_stays_readable(place, tmp_path):
    other = tmp_path / "other-home"
    other.mkdir()
    (other / "f").write_text("x")
    homes = isolation.protected_homes({"UNDERSTEER_TEST_REAL_HOME": str(other)},
                                      getpwuid=user(place["home"]))
    guard = isolation.Guard(writable=[place["scratch"]], readable=[place["repo"]],
                            denied=homes)
    assert guard._check("open", (str(other / "f"), "r", os.O_RDONLY))
    assert guard._check("open", (str(place["home"] / "secret"), "r", os.O_RDONLY))
    assert guard._check("open", (str(place["repo"] / "code.py"), "r", os.O_RDONLY)) is None
    assert guard._check("open", (str(place["repo"] / "code.py"), "a", os.O_APPEND))


def broken_user(_uid):
    raise KeyError("no such user")


@pytest.mark.parametrize("environ, getpwuid", [
    ({}, None),                                          # not told
    ({"UNDERSTEER_TEST_REAL_HOME": ""}, None),
    ({"UNDERSTEER_TEST_REAL_HOME": "relative/home"}, None),
    ({"UNDERSTEER_TEST_REAL_HOME": "/h"}, broken_user),  # user unknown
    ({"UNDERSTEER_TEST_REAL_HOME": "/h"}, user("")),
    ({"UNDERSTEER_TEST_REAL_HOME": "/h"}, user("relative")),
], ids=["missing", "empty", "relative", "no-user", "user-empty", "user-relative"])
def test_an_unknown_home_is_refused(place, environ, getpwuid):
    with pytest.raises(ValueError):
        isolation.protected_homes(environ, getpwuid=getpwuid or user(place["home"]))


def env_with_bus(tmp_path):
    env = test_ui.isolated_env(tmp_path, "99")
    env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={env['XDG_RUNTIME_DIR']}/dbus-abc"
    return env


@pytest.mark.parametrize("home, problem", [
    ("{tmp}", "inside a protected home"),                # the test folder in it
    ("{tmp}/home/.config", "inside a protected home"),   # one test folder
    ("{tmp}/realhome", "a protected home inside the test folder"),
    (None, "the real home is not known"),
])
def test_test_folders_and_protected_homes_dont_overlap(tmp_path, home, problem):
    env = env_with_bus(tmp_path)
    getpwuid = broken_user if home is None else user(home.format(tmp=tmp_path))
    problems = isolation.check_environment(tmp_path, env, getpwuid=getpwuid)
    assert any(problem in p for p in problems), problems


def test_separate_folders_pass(tmp_path):
    elsewhere = tmp_path.parent / (tmp_path.name + "-home")
    elsewhere.mkdir()
    (tmp_path / "t").mkdir()
    env = env_with_bus(tmp_path / "t")
    assert isolation.check_environment(tmp_path / "t", env,
                                       getpwuid=user(elsewhere)) == []


def test_the_smoke_test_protects_both_homes():
    text = smoke_source()
    homes = text.index("isolation.protected_homes(")
    assert homes < text.index(".install()", homes)
    assert "denied=_homes" in text


# -- the rules alone: nothing protected is touched --------------------------------
REAL_THINGS = [
    ("open", ("/dev/input/event0", "rb", os.O_RDONLY)),
    ("open", ("/dev/hidraw0", "rb", os.O_RDONLY)),
    ("open", ("/dev/uinput", None, os.O_WRONLY)),
    ("open", ("/dev/bus/usb/001/002", "rb", os.O_RDONLY)),
    ("open", ("/sys/class/ftec_tuning/0003:0EB7:0020.0005/FF", "r", os.O_RDONLY)),
    ("open", ("/sys/class/ftec_tuning/0003:0EB7:0020.0005/FF", "w", os.O_WRONLY)),
    ("open", ("/sys/bus/hid/devices/0003:0EB7:183B.0001/rumble", "w", os.O_WRONLY)),
    ("open", ("/sys/module/hid_fanatec/version", "r", os.O_RDONLY)),
    ("glob.glob", ("/sys/class/input/event*", False)),
    ("glob.glob", ("/sys/bus/hid/devices/*/rumble", False)),
    ("os.scandir", ("/sys/class/leds",)),
    ("os.listdir", ("/proc",)),
    ("os.scandir", ("/proc",)),
    ("open", ("/proc/1/cmdline", "rb", os.O_RDONLY)),
    ("open", ("/run/user/1000/bus", "r", os.O_RDONLY)),
    ("open", ("/run/udev/data/c13:64", "r", os.O_RDONLY)),
    ("open", ("/etc/udev/rules.d/99-fanatec-tuner.rules", "w", os.O_WRONLY)),
    ("open", ("/etc/passwd", "a", os.O_WRONLY | os.O_APPEND)),
    ("os.chmod", ("/sys/class/ftec_tuning/x/FF", 0o666, -1)),
]


@pytest.mark.parametrize("event, args", REAL_THINGS)
def test_real_hardware_and_system_are_refused(place, event, args):
    assert rules(place)._check(event, args)


@pytest.mark.parametrize("event, args", [
    ("open", ("/dev/null", "w", os.O_WRONLY)),
    ("open", ("/dev/urandom", "rb", os.O_RDONLY)),
    ("open", ("/proc/self/status", "r", os.O_RDONLY)),
    ("open", (sys.executable, "rb", os.O_RDONLY)),
    ("open", (os.__file__, "r", os.O_RDONLY)),
])
def test_harmless_system_reads_are_allowed(place, event, args):
    assert rules(place)._check(event, args) is None


@pytest.mark.parametrize("argv", [
    ["pkexec", "/bin/sh", "-c", "echo 1 > /sys/x"], ["sudo", "/bin/sh", "-c", "x"],
    ["su", "-c", "x"], ["udevadm", "control", "--reload-rules"],
    ["usermod", "-aG", "games", "me"], ["git", "describe", "--tags"],
    ["/bin/sh", "-c", "true"],
])
def test_no_program_without_permission(place, argv):
    assert "program not allowed" in rules(place)._check(
        "subprocess.Popen", (None, argv, str(place["scratch"]), None))


def test_an_allowed_command_is_exact(place):
    guard = rules(place, commands=[(["git", "describe"], place["repo"])])
    assert guard._check("subprocess.Popen",
                        (None, ["git", "describe"], str(place["repo"]), None)) is None
    for argv, cwd in ((["git", "describe", "--dirty"], place["repo"]),
                      (["git", "describe"], place["scratch"]),
                      (["git", "pull"], place["repo"])):
        assert guard._check("subprocess.Popen", (None, argv, str(cwd), None))
    assert guard._check("subprocess.Popen",
                        ("git", ["git", "describe"], str(place["repo"]), None)) is None
    assert guard._check("subprocess.Popen",
                        ("/usr/bin/pkexec", ["git", "describe"], str(place["repo"]), None))


@pytest.mark.parametrize("event", sorted(isolation._ALWAYS_REFUSED))
def test_other_ways_of_starting_programs(place, event):
    assert rules(place)._check(event, ("x",))


@pytest.mark.parametrize("event, args", [
    ("socket.connect", (None, ("192.0.2.1", 443))),
    ("socket.connect", (None, ("2001:db8::1", 443, 0, 0))),
    ("socket.sendto", (None, ("192.0.2.1", 53))),
    ("socket.sendmsg", (None, ("192.0.2.1", 53))),
    ("socket.bind", (None, ("0.0.0.0", 8080))),
    ("socket.getaddrinfo", ("example.org", 443, 0, 0, 0)),
    ("socket.gethostbyname", ("example.org",)),
    ("socket.gethostbyaddr", ("192.0.2.1",)),
    ("http.client.connect", (None, "api.github.com", 443)),
    ("urllib.Request", ("https://api.github.com/repos/x", None, {}, "GET")),
    ("urllib.Request", ("ftp://example.org/x", None, {}, None)),
    ("socket.connect", (None, "\0/tmp/dbus-abstract")),
    ("socket.connect", (None, "/run/user/1000/bus")),
    ("socket.connect", (None, "/run/dbus/system_bus_socket")),
    ("socket.connect", (None, "/tmp/.X11-unix/X0")),
])
def test_network_is_refused(place, event, args):
    assert rules(place, loopback=True)._check(event, args)


def test_loopback_only_where_allowed(place):
    for loopback in (False, True):
        guard = rules(place, loopback=loopback)
        for address in (("127.0.0.1", 80), ("::1", 80, 0, 0)):
            assert (guard._check("socket.connect", (None, address)) is None) == loopback
        assert (guard._check("socket.getaddrinfo", ("localhost", 80)) is None) == loopback


def test_unix_sockets_only_in_the_test_folder(place):
    guard = rules(place)
    assert guard._check("socket.connect", (None, str(place["scratch"] / "bus"))) is None
    assert guard._check("socket.connect", (None, str(place["home"] / "bus")))


def test_signals_only_to_itself(place):
    guard = rules(place)
    assert guard._check("os.kill", (os.getpid(), 0)) is None
    assert guard._check("os.kill", (1, 15))
    assert guard._check("os.killpg", (1, 15))


def test_a_path_that_cant_be_checked_is_refused(place):
    guard = rules(place)
    assert "can't be checked" in guard._check("os.remove", (object(), -1))
    assert guard._check("socket.connect", (None, object()))


def test_a_broken_check_refuses(place, monkeypatch):
    guard = rules(place)

    def broken(*_args):
        raise ValueError("bug")
    monkeypatch.setattr(guard, "_check", broken)
    with pytest.raises(PermissionError):
        guard._hook("open", ("/x", "r", 0))
    assert guard.violations == ["open: could not check (ValueError: bug)"]


def test_refuse_records_and_raises(place):
    guard = rules(place)
    with pytest.raises(PermissionError, match="isolation guard"):
        guard.refuse("something")
    assert guard.violations == ["something"]


# -- the environment of the smoke test ---------------------------------------------
def test_the_smoke_test_environment_is_isolated(tmp_path, monkeypatch):
    for name, value in {"LD_PRELOAD": "/x.so", "http_proxy": "http://p:3128",
                        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
                        "APPIMAGE": "/x.AppImage", "WAYLAND_DISPLAY": "wayland-0",
                        "PYTHONSTARTUP": "/x.py", "SSH_AUTH_SOCK": "/run/x",
                        "XDG_CURRENT_DESKTOP": "KDE", "GTK_MODULES": "x"}.items():
        monkeypatch.setenv(name, value)
    env = test_ui.isolated_env(tmp_path, "99")
    assert set(env) - {"PATH", "XDG_DATA_DIRS", "XDG_CONFIG_DIRS", "CI", "SMOKE_TRACE"} \
        == {"DISPLAY", "GDK_BACKEND", "GSK_RENDERER", "NO_AT_BRIDGE", "LANG",
            "ADW_DISABLE_PORTAL", "GDK_DEBUG", "GSETTINGS_BACKEND", "HOME",
            "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME",
            "XDG_RUNTIME_DIR", "TMPDIR", "DBUS_SYSTEM_BUS_ADDRESS", "PYTHONPATH",
            "PYTHONNOUSERSITE", "PYTHONDONTWRITEBYTECODE",
            "UNDERSTEER_TEST_REAL_HOME"}
    assert os.stat(env["XDG_RUNTIME_DIR"]).st_mode & 0o777 == 0o700
    # As dbus-run-session adds it, with the bus configuration of test_ui.py
    env["DBUS_SESSION_BUS_ADDRESS"] = \
        f"unix:path={env['XDG_RUNTIME_DIR']}/dbus-abc,guid=0"
    assert isolation.check_environment(tmp_path, env) == []
    assert "<servicedir>" not in test_ui.BUS_CONFIG
    assert "standard_session_servicedirs" not in test_ui.BUS_CONFIG
    assert "unix:dir={folder}" in test_ui.BUS_CONFIG


@pytest.mark.parametrize("change, problem", [
    ({"UNDERSTEER_TEST_REAL_HOME": None}, "UNDERSTEER_TEST_REAL_HOME"),
    ({"HOME": "/elsewhere/home"}, "HOME is not below"),
    ({"XDG_RUNTIME_DIR": "/elsewhere/run"}, "XDG_RUNTIME_DIR is not below"),
    ({"DBUS_SESSION_BUS_ADDRESS": "unix:path=/elsewhere/bus"}, "no isolated session bus"),
    ({"DBUS_SESSION_BUS_ADDRESS": None}, "no isolated session bus"),
    ({"DBUS_SYSTEM_BUS_ADDRESS": None}, "system bus"),
    ({"GSETTINGS_BACKEND": "dconf"}, "GSETTINGS_BACKEND"),
    ({"APPIMAGE": "/x.AppImage"}, "APPIMAGE is set"),
    ({"https_proxy": "http://p"}, "https_proxy is set"),
    ({"LD_PRELOAD": "x.so"}, "LD_PRELOAD is set"),
])
def test_a_wrong_environment_is_refused(tmp_path, change, problem):
    env = test_ui.isolated_env(tmp_path, "99")
    env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={env['XDG_RUNTIME_DIR']}/dbus-abc"
    for name, value in change.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    assert any(problem in p for p in isolation.check_environment(tmp_path, env))


def test_a_runtime_folder_others_can_enter_is_refused(tmp_path):
    env = test_ui.isolated_env(tmp_path, "99")
    env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={env['XDG_RUNTIME_DIR']}/dbus-abc"
    os.chmod(env["XDG_RUNTIME_DIR"], 0o755)
    assert "XDG_RUNTIME_DIR is not private (0700)" in \
        isolation.check_environment(tmp_path, env)


# -- ui_smoke.py sets it all up in the right order ----------------------------------
def smoke_source():
    return SMOKE.read_text()


def test_the_guard_comes_before_understeer():
    text = smoke_source()
    guard = text.index("isolation.Guard(")
    install = text.index(".install()", guard)
    first = min(text.index(s) for s in ("from understeer", "import understeer")
                if s in text)
    check = text.index("isolation.check_environment(scratch)")
    # Not isolated: it stops before the guard, the fake sysfs and Understeer
    assert check < text.index("sys.exit(100)", check) < install < first
    assert install < text.index("dev.mkdir(")       # before the fake sysfs


@pytest.mark.parametrize("line", [
    "device.SYSFS_GLOB = str(scratch",
    "device.RUMBLE_GLOB = str(scratch",
    "capabilities.HID_GLOB = str(scratch",
    "capabilities.LEDS_GLOB = str(scratch",
    "capabilities.WHEEL_GLOB = str(scratch",
    "_inputs.find_input_devices = lambda: []",
    'games.PROC = scratch / "proc"',
    "device_info.collect = lambda device_path, module_dir=str(FAKE_MODULE)",
    "_session_log._driver = lambda module=str(FAKE_MODULE)",
    "_session_log.version = lambda:",
    "device.run_privileged = _privileged",
    "window_module.old_udev_rule = lambda path=str(OLD_RULE)",
    'guard.violations.append(f"privileged call: {script}")',
    "_updates.fetch_latest = _refused(",
    "_updates.fetch_beta = _refused(",
    "_updates.download = _refused(",
    "_updates.restart = _refused(",
    "games.download_cover = _refused(",
    "steamgriddb.search = fake_search",
    "community.download = library_offline",
    "Gtk.UriLauncher.launch = _launch_refused(",
    "Gtk.FileLauncher.launch = _launch_refused(",
    "Gtk.FileLauncher.open_containing_folder = _launch_refused(",
    'print(f"guard violations: {len(violations)}")',
])
def test_the_smoke_test_replaces(line):
    text = smoke_source()
    assert line in text
    # Set up front, before the first step, not only inside one
    assert text.index(line) < text.index("def steps(") or "violations" in line


def test_the_ui_test_needs_its_own_bus():
    text = (TESTS / "test_ui.py").read_text()
    assert '_missing("dbus-run-session not installed")' in text
    assert '"--config-file=' in text or "--config-file=" in text
    assert "guard violations: 0" in text
