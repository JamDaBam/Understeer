"""A fail-closed guard for the UI smoke test: a Python audit hook that
refuses, and counts, what a test must never touch.

It is an extra safety net on top of the isolation itself (fake sysfs,
stubs, an isolated HOME and D-Bus): the test redirects everything it
needs, and the guard catches what slipped through. It is no sandbox of
the operating system.

What it refuses, as far as Python's audit events tell about it:
- reading or writing real hardware and system state: all of /sys, /proc
  except the own process, /dev except a few harmless nodes, /run/user,
  /run/udev, /run/dbus, /etc/udev, and the folders given as denied
  (the real home and runtime folder);
- writing anywhere but the given writable folders (the repository is
  read only);
- starting any program but the exact commands allowed, os.system,
  os.exec*, os.posix_spawn, os.spawn*, os.fork;
- signals to other processes;
- network: every IPv4/IPv6 connection, DNS lookup and urllib/http.client
  request (loopback only where allowed), and Unix sockets outside the
  writable folders (also abstract ones).

Each refusal raises PermissionError and is recorded in violations, also
when the code that got the error catches it.

Limits (no audit event, so not seen at all):
- os.stat, os.lstat, os.access, os.path.exists/isdir/isfile, os.readlink,
  os.mkfifo, os.mknod: existence checks and a few rare calls;
- everything done in C: GTK, GIO, GLib, cairo, D-Bus, file and URI
  launchers, and ctypes;
- child processes, e.g. dbus-daemon and the programs it starts: the hook
  lives in this process only;
- calls on a file descriptor (ftruncate, fchown, ...): writing calls are
  refused, an open() of a descriptor is let through (it was opened
  through a checked open() before). Only fchmod is checked: of a folder,
  or of a file with no other name (no hard link), in the writable
  folders, and only if the path /proc tells for the descriptor is that
  very file or folder.

Folder descriptors (dir_fd): os.mkdir, os.remove/os.unlink, os.rename/
os.replace and os.link take a relative path below a dir_fd, each path
with its own dir_fd. The folder is found through /proc/self/fd and must
be that very folder (device and inode), in the writable folders; the
path below it must stay there too, for reading as well. Other calls with
a dir_fd and a relative path stay refused, as do relative ones with a
dir_fd that is no such folder (-1 and AT_FDCWD given to os.open among
them). The os module's events tell -1 for "no dir_fd", which for a
relative path means the current folder (an explicit -1 fails in the
kernel).

os.open(): its event leaves dir_fd out. So install() puts a wrapper in
place of os.open that turns the path, flags, mode and dir_fd into plain
str/bytes and int, checks the whole target itself before the real
os.open is called, and notes the call for its thread. The hook takes an
os.open event (the one "open" event with no mode) as that call only if
it matches it exactly, once. A relative path without such a call
(posix.open, or os.open kept from before install()) is refused, before
anything is opened; an absolute one is checked as before. install()
tests this on the first writable folder and fails if it doesn't hold.
A folder is opened only in the writable folders, whatever the flags,
so a dir_fd from elsewhere can only come from before install() or from C.
Paths are checked as written (made absolute and normalised), then as the
kernel resolves them: from the path as given, relative to the current
folder, each link in turn before a ".." after it; both must pass. A path
refused as written is not resolved, so checking never looks at a refused
place; a path that can't be resolved (other than not existing yet, e.g.
a loop of links or no permission) is refused. Folders handed to the
guard must not contain "..", as what they mean depends on links. A glob
pattern is checked by the folder before its first wildcard.
"""
import errno
import ipaddress
import operator
import os
import posix
import pwd
import stat
import sys
import threading

# Device nodes that tell nothing about the machine and change nothing
HARMLESS_DEVICES = ("/dev/null", "/dev/zero", "/dev/random", "/dev/urandom",
                    "/dev/full")
SYSTEM_DENIED = ("/sys", "/run/user", "/run/udev", "/run/dbus", "/etc/udev",
                 "/var/run/dbus", "/var/run/udev")

_WRITE_FLAGS = (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
# os.open adds it (no descriptor is inherited) before it raises its event
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)

# event: ((index of a path, whether it is written, index of its own dir_fd
# or None), ...), the paths written first
_PATH_EVENTS = {
    "os.remove": ((0, True, 1),),           # also os.unlink
    "os.rmdir": ((0, True, 1),),
    "os.mkdir": ((0, True, 2),),
    "os.chmod": ((0, True, 2),),            # also os.fchmod
    "os.chown": ((0, True, 3),),
    "os.rename": ((0, True, 2), (1, True, 3)),     # also os.replace
    "os.link": ((0, True, 2), (1, True, 3)),
    "os.symlink": ((1, True, 2),),
    "os.truncate": ((0, True, None),),
    "os.utime": ((0, True, 3),),
    "os.setxattr": ((0, True, None),),
    "os.removexattr": ((0, True, None),),
    "os.chflags": ((0, True, None),),
    "os.lchflags": ((0, True, None),),
    "os.lchmod": ((0, True, None),),
    "os.getxattr": ((0, False, None),),
    "os.listxattr": ((0, False, None),),
    "os.listdir": ((0, False, None),),
    "os.scandir": ((0, False, None),),
    "os.walk": ((0, False, None),),
    "os.fwalk": ((0, False, 4),),
    "os.chdir": ((0, False, None),),
    "glob.glob": ((0, False, None),),
    "glob.glob/2": ((0, False, 3), (2, False, 3)),
    "shutil.copyfile": ((1, True, None), (0, False, None)),
    "shutil.copymode": ((1, True, None), (0, False, None)),
    "shutil.copystat": ((1, True, None), (0, False, None)),
    "shutil.copytree": ((1, True, None), (0, False, None)),
    "shutil.move": ((0, True, None), (1, True, None)),
    "shutil.rmtree": ((0, True, 1),),
    "shutil.chown": ((0, True, None),),
    "shutil.make_archive": ((0, True, None), (2, False, None)),
    "shutil.unpack_archive": ((1, True, None), (0, False, None)),
    "tempfile.mkstemp": ((0, True, None),),
    "tempfile.mkdtemp": ((0, True, None),),
}
# Relative paths below a dir_fd are checked for these; refused for the rest
_AT_EVENTS = {"os.mkdir", "os.remove", "os.rename", "os.link"}
# Raised in Python code, with dir_fd as given: None for none. The os
# module's own events (in C) tell -1 for none, and for AT_FDCWD.
_PYTHON_EVENTS = {"os.fwalk", "glob.glob/2", "shutil.rmtree"}
_ALWAYS_REFUSED = {"os.system", "os.exec", "os.posix_spawn", "os.spawn",
                   "os.fork", "os.forkpty", "pty.spawn", "webbrowser.open"}
_NAME_LOOKUPS = {"socket.getaddrinfo": 0, "socket.gethostbyname": 0,
                 "socket.gethostbyname_ex": 0, "socket.gethostbyaddr": 0}
_SOCKET_ADDRESSES = ("socket.connect", "socket.sendto", "socket.sendmsg",
                     "socket.bind")


def _inside(path, root):
    """Whether path is root or below it, by whole folder names."""
    if root == "/":
        return True
    return path == root or path.startswith(root + "/")


def _normal(path):
    """path made absolute and normalised, without looking at the disk.
    normpath() keeps two leading slashes, which still mean /."""
    path = os.path.normpath(os.path.join(os.getcwd(), path))
    return "/" + path.lstrip("/") if path.startswith("//") else path


def _resolved(path):
    """path as the kernel finds it: relative to the current folder, links
    resolved in the order written (a link before the ".." after it), not
    normalised beforehand. Only a part that doesn't exist yet is let be;
    any other trouble raises OSError (and so refuses, in the hook)."""
    strict = getattr(os.path, "ALLOW_MISSING", None)
    if strict is None:
        raise RuntimeError("The test isolation guard requires os.path.ALLOW_MISSING. "
                           "Please use a Python version that provides it.")
    return os.path.realpath(os.path.join(os.getcwd(), path), strict=strict)


def _clean_root(root):
    return _resolved(os.fsdecode(os.fspath(root)))


def _roots(paths):
    """Each folder as written and with links resolved."""
    found = []
    for p in paths:
        text = os.fsdecode(os.fspath(p))
        if ".." in text.split("/"):
            raise ValueError(f"a folder for the guard with '..' in it: {text}")
        for form in (_normal(text), _clean_root(text)):
            if form not in found:
                found.append(form)
    return found


def _no_dir_fd(event, dir_fd):
    """Whether dir_fd, as the event tells it, means none: the path is then
    relative to the current folder (an explicit -1 fails in the kernel)."""
    return dir_fd is None or (type(dir_fd) is int and dir_fd == -1
                              and event not in _PYTHON_EVENTS)


def _fd_path(fd):
    """The path /proc tells for the open file descriptor fd."""
    return os.readlink(f"/proc/self/fd/{fd}")


def _same(a, b):
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def _folder_of(fd):
    """The folder the descriptor fd is open on, as an absolute canonical
    path that is that very folder (device and inode); None if fd is no
    such descriptor or that can't be told."""
    if type(fd) is not int or fd < 0:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode):
            return None
        where = _fd_path(fd)
        if not where.startswith("/") or where.endswith(" (deleted)") or \
                _resolved(where) != where:
            return None
        return where if _same(os.stat(where, follow_symlinks=False), st) else None
    except (OSError, ValueError):
        return None


def _plain_path(path):
    """path as plain str or bytes, as os.open would take it: __fspath__
    called once, here; a subclass of str or bytes copied to the plain
    type without calling any of its methods."""
    path = os.fspath(path)
    path = str.__str__(path) if isinstance(path, str) else \
        bytes.__getitem__(path, slice(None))
    if ("\0" if isinstance(path, str) else b"\0") in path:
        raise ValueError("embedded null byte")
    return path


def _plain_int(value):
    """value as a plain int, its __index__ called once at most."""
    return int.__index__(operator.index(value))


class _Call:
    """One os.open() through the guard's wrapper, as it hands it on (flags
    as its event will tell them)."""
    __slots__ = ("path", "flags", "dir_fd", "seen")

    def __init__(self, path, flags, dir_fd):
        self.path, self.flags, self.dir_fd = path, flags, dir_fd
        self.seen = False               # its event came and was checked

    def matches(self, path, flags):
        return not self.seen and type(path) is type(self.path) and \
            path == self.path and type(flags) is int and flags == self.flags


class Guard:
    """The audit hook. writable: folders that may be written (and read);
    readable: folders inside denied ones that may still be read, e.g. the
    repository inside the real home; denied: more folders not to touch;
    commands: allowed programs as exact (argv, cwd) pairs; loopback:
    whether connections to 127.0.0.1 and ::1 are allowed."""

    def __init__(self, writable, readable=(), denied=(), commands=(),
                 loopback=False):
        self.writable = _roots(writable)
        self.readable = _roots(readable)
        # The system's own as written, so that setting up never looks at them
        self.denied = [*SYSTEM_DENIED, *_roots(denied)]
        self.commands = [(tuple(map(str, argv)), _clean_root(cwd))
                         for argv, cwd in commands]
        self.loopback = loopback
        self.pid = os.getpid()
        self.violations = []
        self._busy = threading.local()
        self._local = threading.local()     # the os.open() calls under way
        self._real_open = posix.open

    def install(self):
        """Start guarding this process, for good: an audit hook can't be
        removed again, nor the wrapper of os.open. Also stops Python from
        writing bytecode files. Raises RuntimeError if os.open was already
        replaced or the self test fails; the guard then stays as it is."""
        sys.dont_write_bytecode = True
        if os.open is not posix.open:
            raise RuntimeError("isolation guard: os.open was replaced before "
                               "the guard, so it can't see every os.open()")
        self._real_open = posix.open
        sys.addaudithook(self._hook)
        os.open = self._open
        self._self_test()
        return self

    def _self_test(self):
        """That os.open events are told apart as the wrapper expects: an
        absolute and a relative os.open() of the first writable folder
        (read only, nothing made), each event seen and its call used up,
        and a relative os.open event without a call refused (by the rules
        alone, nothing opened). Raises RuntimeError otherwise."""
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
        if not self._check("open", (".", None, flags)):
            raise RuntimeError("isolation guard self test: a relative os.open "
                               "event without a call of the wrapper is let through")
        folder = next((w for w in self.writable if os.path.isdir(w)), None)
        if folder is None:
            raise RuntimeError("isolation guard self test: no writable folder there")
        fds = []
        try:
            for path in (folder, "."):          # the second below the first
                fd, call = self._open_call(path, flags, 0o777,
                                           fds[0] if fds else None)
                fds.append(fd)
                if not call.seen:
                    raise RuntimeError("isolation guard self test: os.open of "
                                       f"{path!r} raised no event the guard knew")
            if not _same(os.fstat(fds[0]), os.fstat(fds[1])) or self._calls():
                raise RuntimeError("isolation guard self test: os.open relative "
                                   "to a folder descriptor went elsewhere")
        except PermissionError as e:
            raise RuntimeError(f"isolation guard self test: {e}") from e
        finally:
            for fd in fds:
                os.close(fd)

    # -- os.open ---------------------------------------------------------------
    def _calls(self):
        """The os.open() calls under way in this thread, innermost last."""
        calls = getattr(self._local, "calls", None)
        if calls is None:
            calls = self._local.calls = []
        return calls

    def _open(self, path, flags, mode=0o777, *, dir_fd=None):
        """os.open as the guard has it: checked before the real one runs."""
        fd, call = self._open_call(path, flags, mode, dir_fd)
        if not call.seen:           # a guard error, but no protection itself
            os.close(fd)
            self.refuse(f"os.open: no event for {call.path!r}, closed again")
        return fd

    def _open_call(self, path, flags, mode, dir_fd):
        """Check and run one os.open(); (descriptor, the call)."""
        path, flags, mode = _plain_path(path), _plain_int(flags), _plain_int(mode)
        dir_fd = None if dir_fd is None else _plain_int(dir_fd)
        busy = getattr(self._busy, "on", False)
        self._busy.on = True
        try:
            why = self._open_target(path, flags & _WRITE_FLAGS, dir_fd)
        except Exception as e:      # a broken check refuses, never lets through
            why = f"could not check ({type(e).__name__}: {e})"
        finally:
            self._busy.on = busy
        if why:                     # before anything is opened, recorded once
            self.refuse(f"os.open: {why}")
        # The event tells the flags as os.open has them: with O_CLOEXEC
        call = _Call(path, flags | _CLOEXEC, dir_fd)
        self._calls().append(call)
        try:
            fd = self._real_open(path, flags, mode, dir_fd=dir_fd)
        except BaseException:
            if not self._forget(call):
                self.violations.append(f"os.open: calls out of order at {path!r}")
            raise
        if not self._forget(call):
            os.close(fd)
            self.refuse(f"os.open: calls out of order at {path!r}, closed again")
        return fd, call

    def _forget(self, call):
        """Take call off this thread's calls, and anything left above it
        (no call any more either); whether it was the innermost one."""
        calls = self._calls()
        tidy = bool(calls) and calls[-1] is call
        while calls and calls.pop() is not call:
            pass
        return tidy

    # -- the hook ------------------------------------------------------------
    def _hook(self, event, args):
        if getattr(self._busy, "on", False):
            return                  # what checking itself does
        self._busy.on = True
        try:
            why = self._check(event, args)
        except Exception as e:      # a broken check refuses, never lets through
            why = f"could not check ({type(e).__name__}: {e})"
        finally:
            self._busy.on = False
        if why:
            self.refuse(f"{event}: {why}")

    def refuse(self, what):
        """Record a violation and raise PermissionError. Also for stubs
        that stand in for something a test must never reach."""
        self.violations.append(what)
        raise PermissionError(errno.EACCES, f"isolation guard: {what}")

    def _check(self, event, args):
        if event == "open":
            path, mode, flags = (list(args) + [None, None])[:3]
            if isinstance(path, int):
                return None         # an open file descriptor
            if mode is None:        # os.open(), the only "open" without a mode
                return self._os_open_event(path, flags)
            writes = (isinstance(flags, int) and flags & _WRITE_FLAGS) or (
                isinstance(mode, str) and any(c in mode for c in "wax+"))
            return self._open_target(path, writes, None)
        if event in _PATH_EVENTS:
            for i, write, fd_index in _PATH_EVENTS[event]:
                if i >= len(args) or args[i] is None:
                    continue
                path = args[i]
                if event.startswith("glob.") and isinstance(path, (str, bytes)):
                    path = _glob_base(os.fsdecode(path))
                dir_fd = args[fd_index] if fd_index is not None and \
                    fd_index < len(args) else None
                why = self._path(path, write, dir_fd, event)
                if why:
                    return why
            return None
        if event in _ALWAYS_REFUSED:
            return "starting programs this way is not allowed"
        if event == "subprocess.Popen":
            return self._command(*args[:3])
        if event in ("os.kill", "os.killpg"):
            return None if args and args[0] == self.pid else \
                f"signal to another process ({args[0]})"
        if event in _NAME_LOOKUPS:
            return self._host(args[_NAME_LOOKUPS[event]])
        if event == "socket.getnameinfo":
            return self._address(args[0])
        if event in _SOCKET_ADDRESSES:
            return self._address(args[1] if len(args) > 1 else None)
        if event == "http.client.connect":
            return self._host(args[1])
        if event == "urllib.Request":
            return self._url(args[0])
        return None

    def _os_open_event(self, path, flags):
        """The event of an os.open(): relative to the dir_fd of the call
        under way in this thread that it matches (used up then), relative
        to the current folder only if that call had none; a relative path
        without such a call is refused."""
        calls = self._calls()
        writes = isinstance(flags, int) and flags & _WRITE_FLAGS
        if calls and calls[-1].matches(path, flags):
            call = calls[-1]
            call.seen = True
            return self._open_target(path, writes, call.dir_fd)
        try:
            text = os.fsdecode(os.fspath(path))
        except TypeError:
            return f"a path that can't be checked: {path!r}"
        if not os.path.isabs(text):
            return f"a relative os.open() not made through the guard's os.open: {text!r}"
        return self._open_target(path, writes, None)

    def _open_target(self, path, writes, dir_fd):
        """What is wrong with opening path (relative to the folder of dir_fd
        if one is given), writing or not; None if nothing."""
        if isinstance(path, int):
            return None             # an open file descriptor
        try:
            text = os.fsdecode(os.fspath(path))
        except TypeError:
            return f"a path that can't be checked: {path!r}"
        if dir_fd is not None and not os.path.isabs(text):
            # Only in the writable folders, for reading too: no folder
            # descriptor of anything else comes out of it either
            return self._at(dir_fd, text, bool(writes))
        why = self._path(text, write=bool(writes))
        if why or writes:
            return why
        # No descriptor of a folder that isn't writable, which a dir_fd
        # could lead out through
        real = _resolved(text)
        if os.path.isdir(real) and not any(_inside(real, w) for w in self.writable):
            return f"a descriptor of a folder outside the test folders: {real}"
        return None

    # -- what is allowed -------------------------------------------------------
    def _path(self, path, write, dir_fd=None, event=None):
        if isinstance(path, int):
            if write and event == "os.chmod":
                return self._fchmod(path)
            return "a write through a file descriptor" if write else None
        try:
            text = os.fsdecode(os.fspath(path))
        except TypeError:
            return f"a path that can't be checked: {path!r}"
        if not os.path.isabs(text) and not _no_dir_fd(event, dir_fd):
            if event in _AT_EVENTS:
                return self._at(dir_fd, text, write)
            return f"a path relative to a folder descriptor: {text!r}"
        plain = _normal(text)
        # As written first: a path refused as it stands is never even
        # looked at (resolving links reads the file system)
        why = self._place(plain, write)
        if why:
            return why
        real = _resolved(text)          # from text: links before ".."
        return self._place(real, write) if real != plain else None

    def _at(self, dir_fd, text, write):
        """A relative path below the folder of the descriptor dir_fd: both
        the folder and the path below it, as written and resolved, must be
        in the writable folders, also for reading."""
        folder = _folder_of(dir_fd)
        if folder is None:
            return f"a folder descriptor that can't be checked: {dir_fd!r}"
        if not any(_inside(folder, w) for w in self.writable):
            return f"a folder descriptor outside the test folders: {folder}"
        target = os.path.join(folder, text)
        doing = "writing" if write else "reading"
        plain = _normal(target)
        if not any(_inside(plain, w) for w in self.writable):
            return f"{doing} through a folder descriptor outside the test folders: {plain}"
        real = _resolved(target)        # only once it is known to stay inside
        if not any(_inside(real, w) for w in self.writable):
            return f"{doing} through a folder descriptor outside the test folders: {real}"
        return None

    def _fchmod(self, fd):
        """fchmod of the descriptor fd: of a folder, or of a file that has
        no other name, whose path in /proc is that very file or folder, in
        the writable folders."""
        try:
            st = os.fstat(fd)
            if stat.S_ISREG(st.st_mode):
                if st.st_nlink != 1:
                    return f"a mode change of a file with {st.st_nlink} names"
            elif not stat.S_ISDIR(st.st_mode):
                return "a mode change of something neither file nor folder"
            where = _fd_path(fd)
            if not where.startswith("/") or where.endswith(" (deleted)"):
                return f"a mode change of something no longer there: {where!r}"
            if not _same(os.stat(where, follow_symlinks=False), st):
                return f"a mode change through a descriptor of another file than {where}"
        except (OSError, ValueError) as e:
            return f"a mode change through a descriptor that can't be checked: {fd!r} ({e})"
        why = self._path(where, write=True)
        return why and f"a mode change through a descriptor: {why}"

    def _place(self, path, write):
        if any(_inside(path, w) for w in self.writable):
            return None
        if write:
            return None if path == "/dev/null" else \
                f"writing outside the test folders: {path}"
        return self._denied(path)

    def _denied(self, path):
        if _inside(path, "/proc"):
            parts = path.split("/")         # "", "proc", pid, ...
            if len(parts) > 2 and parts[2] in ("self", "thread-self", str(self.pid)):
                return None
            return f"processes: {path}"
        if _inside(path, "/dev"):
            return None if path in HARMLESS_DEVICES else f"a device: {path}"
        if any(_inside(path, r) for r in self.readable):
            return None
        for root in self.denied:
            if _inside(path, root):
                return f"not part of the test: {path}"
        return None

    def _command(self, executable, argv, cwd):
        argv = tuple(map(os.fsdecode, argv)) if isinstance(argv, (list, tuple)) \
            else (os.fsdecode(argv),)
        here = _clean_root(cwd if cwd is not None else os.getcwd())
        # Popen tells argv[0] as the program when none was given apart
        program = None if executable is None else os.fsdecode(executable)
        if program in (None, argv[0] if argv else None) and \
                (argv, here) in self.commands:
            return None
        return f"program not allowed: {list(argv)} in {here}"

    def _host(self, host):
        if isinstance(host, bytes):
            host = host.decode("ascii", "replace")
        if self.loopback and host in ("localhost", "127.0.0.1", "::1"):
            return None
        return f"network: {host!r}"

    def _address(self, address):
        if isinstance(address, (str, bytes)):           # a Unix socket
            text = os.fsdecode(address)
            if text.startswith("\0") or not text:
                return f"an abstract Unix socket: {text!r}"
            return self._path(text, write=True) and f"a Unix socket outside the test: {text}"
        if isinstance(address, tuple) and address:
            host = address[0]
            if isinstance(host, bytes):
                host = host.decode("ascii", "replace")
            try:
                loop = ipaddress.ip_address(str(host).split("%")[0]).is_loopback
            except ValueError:
                loop = False
            if self.loopback and loop:
                return None
            return f"network: {address!r}"
        return f"a socket address that can't be checked: {address!r}"

    def _url(self, url):
        from urllib.parse import urlsplit
        parts = urlsplit(str(url))
        if parts.scheme in ("http", "https", "ftp"):
            return self._host(parts.hostname or "")
        if parts.scheme in ("file", "data", ""):
            return None if parts.scheme != "file" else self._path(parts.path, False)
        return f"URL scheme {parts.scheme!r}"


def _glob_base(pattern):
    """The folder a glob pattern reads first: the part before the first
    wildcard, up to its last slash."""
    for i, c in enumerate(pattern):
        if c in "*?[":
            return os.path.dirname(pattern[:i]) or "."
    return pattern


def protected_homes(environ=os.environ, getpwuid=pwd.getpwuid):
    """The homes a test must not touch, each once: the HOME of whoever
    started it (UNDERSTEER_TEST_REAL_HOME, set by test_ui.py) and the
    user's home in the user database, which no changed HOME can hide.
    Raises ValueError if either is missing or no absolute path."""
    try:
        user = getpwuid(os.getuid()).pw_dir
    except (KeyError, OSError) as e:
        raise ValueError(f"the user's home is not known: {e}") from e
    homes = []
    for source, home in (("UNDERSTEER_TEST_REAL_HOME (start through test_ui.py)",
                          environ.get("UNDERSTEER_TEST_REAL_HOME")),
                         ("the user database", user)):
        if not isinstance(home, str) or not os.path.isabs(home):
            raise ValueError(f"no absolute home from {source}: {home!r}")
        home = _clean_root(home)
        if home not in homes:
            homes.append(home)
    return homes


def check_environment(scratch, environ=os.environ, getpwuid=pwd.getpwuid):
    """What is wrong with the environment for an isolated run below the
    folder scratch, as a list of texts; empty if nothing is."""
    scratch = _clean_root(scratch)
    problems = []
    try:
        homes = protected_homes(environ, getpwuid)
    except ValueError as e:
        problems.append(f"the real home is not known: {e}")
        homes = []
    folders = [scratch]
    for name in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
                 "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
        value = environ.get(name)
        if not value or not _inside(_clean_root(value), scratch):
            problems.append(f"{name} is not below the test folder: {value!r}")
        if value:
            folders.append(_clean_root(value))
    # Writable wins over denied in the guard: neither may hold the other
    for home in homes:
        for folder in folders:
            if _inside(folder, home):
                problems.append(f"a test folder is inside a protected home: {folder}")
        if _inside(home, scratch):
            problems.append(f"a protected home inside the test folder: {home}")
    runtime = environ.get("XDG_RUNTIME_DIR")
    if runtime and os.path.isdir(runtime) and \
            os.stat(runtime).st_mode & 0o777 != 0o700:
        problems.append("XDG_RUNTIME_DIR is not private (0700)")
    bus = environ.get("DBUS_SESSION_BUS_ADDRESS", "")
    if not bus.startswith("unix:path=") or not _inside(
            _clean_root(bus[len("unix:path="):].split(",")[0]), scratch):
        problems.append(f"no isolated session bus: {bus!r}")
    system_bus = environ.get("DBUS_SYSTEM_BUS_ADDRESS", "")
    if not system_bus.startswith("unix:path=") or not _inside(
            _clean_root(system_bus[len("unix:path="):].split(",")[0]), scratch):
        problems.append(f"the system bus is not cut off: {system_bus!r}")
    if environ.get("GSETTINGS_BACKEND") != "memory":
        problems.append("GSETTINGS_BACKEND is not memory")
    for name in ("WAYLAND_DISPLAY", "APPIMAGE", "APPDIR", "LD_PRELOAD",
                 "PYTHONSTARTUP", "PYTHONHOME", "http_proxy", "https_proxy",
                 "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy",
                 "SSH_AUTH_SOCK", "GIO_EXTRA_MODULES", "GTK_MODULES"):
        if environ.get(name):
            problems.append(f"{name} is set")
    return problems
