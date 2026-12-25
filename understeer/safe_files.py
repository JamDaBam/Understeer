"""Reading and writing files so that nothing is lost, without GTK and without
knowing where Understeer keeps its files (config.py does).

A file is written whole to a temporary file of its own in the same folder,
made durable, then put in place in one step. What is read or replaced can be
bound to the folder and the file it was found as: not through a symbolic
link, never blocking on a FIFO, and noticed if it changed meanwhile. Not
safe from a race: a change right between the last check and the step after
it isn't noticed.
"""
from contextlib import contextmanager
import errno
import json
import logging
import os
import pathlib
import secrets
import stat
import tempfile
import typing

log = logging.getLogger("understeer.safe_files")

TEMP_TRIES = 100     # names tried for a temporary file of its own
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_TEMP_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


class WriteRefused(OSError):
    """Nothing was changed: the target (and its folder) is as it was; a
    temporary file of its own is removed (or, if that fails, logged)."""


class WriteUnfinished(OSError):
    """The target was changed (replaced or the folder made), but what had
    to follow failed (e.g. making it durable): it may hold the new data."""


class ImportTarget(typing.NamedTuple):
    """A file to write, as config.import_target() or bound_target() found
    it: path, the identity of its folder ((device, inode); None if the
    folder is missing) and of the file (target_identity(); None if
    missing), and the permission bits it has (None if missing)."""
    path: pathlib.Path
    folder: typing.Any
    seen: typing.Any
    mode: typing.Any


# -- what identifies a file ------------------------------------------------------
def dir_identity(st):
    return (st.st_dev, st.st_ino)


def target_identity(st):
    """What identifies a regular file: (device, inode, size, change and
    modification time)."""
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def file_seen(path):
    """What identifies the file at path now: (device, inode, size,
    modification time), or the kind of error, e.g. once it is gone. The
    same later: as far as can be told, the same file, unchanged (no
    guarantee against a change that keeps all four)."""
    try:
        st = os.lstat(path)
    except OSError as e:
        return ("error", e.errno)
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def plain_name(name):
    """name if it is a plain file name, else None. Keeps a games.json from
    an import pointing outside the folders of presets and pictures."""
    if isinstance(name, str) and name not in ("", ".", "..") and \
            "/" not in name and "\0" not in name:
        return name
    return None


# -- reading ---------------------------------------------------------------------
def read_regular(path, follow=True, *, dir_fd=None):
    """(stat, bytes) of the regular file at path, read through one file
    descriptor, opened without blocking (a FIFO put there can't hang it);
    follow=False: not through a symlink at path. Raises
    FileNotFoundError if nothing is there, else OSError, also for a
    file that isn't a regular one."""
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
    if not follow:
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags) if dir_fd is None else os.open(path, flags, dir_fd=dir_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        chunks = []
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
        return st, b"".join(chunks)
    finally:
        os.close(fd)


def load_json(path, default=None):
    """What the JSON file at path holds (read as UTF-8, as written), or
    default if it is missing or damaged."""
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):       # also JSONDecodeError, UnicodeDecodeError
        return default


def nested_deeper(text, limit):
    """Whether the JSON text nests lists and objects deeper than limit:
    the outermost one is at depth 1, each one in it a level deeper.
    Brackets in strings don't count. One pass, no recursion; stops at the
    first bracket too deep. No check of the syntax: json.loads() does
    that (broken text within the limit is left to it)."""
    depth = 0
    in_string = escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False         # any escaped character: \" \\ \u...
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch == "[" or ch == "{":
            depth += 1
            if depth > limit:
                return True
        elif ch == "]" or ch == "}":
            depth = max(depth - 1, 0)   # closing too many hides no depth
    return False


# -- a file through its open folder ----------------------------------------------
def named_directory(path, fd):
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or not os.path.samestat(st, os.fstat(fd)):
        raise OSError(errno.ESTALE, "the directory changed", str(path))
    return dir_identity(st)


def regular_or_missing(fd, name, path):
    """os.stat() of name in the folder fd (not through a symlink); None
    if nothing is there. Raises OSError for anything but a regular file
    (a symlink, a folder, a FIFO, ...): such a target is never written."""
    try:
        st = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode):
        raise OSError(errno.ELOOP, "a symbolic link, not written through", str(path))
    if not stat.S_ISREG(st.st_mode):
        raise OSError(errno.EINVAL, "not a regular file", str(path))
    return st


def bound_target(path, fd):
    """Observe a regular file through its directory, still at the named path."""
    directory = named_directory(path.parent, fd)
    st = regular_or_missing(fd, path.name, path)
    if st is None:
        return ImportTarget(path, directory, None, None)
    return ImportTarget(path, directory, target_identity(st),
                        stat.S_IMODE(st.st_mode))


def read_bound_regular(path, fd):
    """Read the whole regular file and check that its identity still matches."""
    st, data = read_regular(path.name, follow=False, dir_fd=fd)
    target = bound_target(path, fd)
    if target.seen != target_identity(st) or len(data) != st.st_size:
        raise OSError(errno.ESTALE, "the file changed while it was read", str(path))
    return target, data


# -- temporary files of our own --------------------------------------------------
def _temp_name():
    return f".understeer-import-{secrets.token_hex(8)}.part"


def own_temp(fd, path, *, prefix=None):
    """(name, file descriptor) of a new temporary file of our own (0600)
    in the folder fd: O_EXCL, so a name taken (by anything, also a
    symlink or FIFO) is never opened, only another one tried. The
    descriptor is kept open for as long as the file is used: it is what
    tells the file as ours (is_own_temp())."""
    for _ in range(TEMP_TRIES):
        name = (_temp_name() if prefix is None
                else f"{prefix}{secrets.token_hex(8)}.part")
        if name == path.name:
            continue
        try:
            temp = os.open(name, _TEMP_FLAGS, 0o600, dir_fd=fd)
        except FileExistsError:
            continue
        return name, temp
    raise OSError(errno.EEXIST, "no free name for a temporary file", str(path.parent))


def is_own_temp(fd, name, temp):
    """Whether name in the folder fd is (not through a symlink) the
    regular file of the file descriptor temp, which must still be open:
    while it is, its file isn't freed, so no other file can have its
    device and inode number (a number freed may be given again at once).
    Raises OSError (FileNotFoundError if nothing is there)."""
    own = os.fstat(temp)
    st = os.stat(name, dir_fd=fd, follow_symlinks=False)
    return stat.S_ISREG(st.st_mode) and (st.st_dev, st.st_ino) == (own.st_dev, own.st_ino)


def remove_own(fd, name, temp):
    """Delete the temporary file name in the folder fd if it is still our
    own: the file of the file descriptor temp, still open
    (is_own_temp()). Anything else there is left, also when that can't
    be told. Returns "removed" on a successful unlink, "left" if the
    entry is still observed as our file after a failed unlink, or
    "unknown" if it could have been moved or replaced. Never raises an
    OSError. A change between the check and unlink can go unnoticed."""
    try:
        if not is_own_temp(fd, name, temp):
            log.warning("Not deleted (not the file made here): %s", name)
            return "unknown"
        os.unlink(name, dir_fd=fd)
    except FileNotFoundError:
        return "unknown"
    except OSError as e:
        log.warning("Could not delete %s: %s", name, e)
        try:
            if is_own_temp(fd, name, temp):
                return "left"
        except OSError:
            pass
        return "unknown"
    return "removed"


def close_after_error(fd, what, *, published=None):
    """Close the file descriptor fd while an error is on its way: an
    error closing it is logged, not raised, so it doesn't hide that one
    (and closing isn't tried again). If published is given, report the
    close failure explicitly as occurring after publication."""
    try:
        os.close(fd)
    except OSError as e:
        if published is None:
            log.warning("Could not close %s: %s", what, e)
        else:
            log.warning("Published %s, then could not close %s: %s", published, what, e)


def write_all(fd, data):
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


# -- writing ---------------------------------------------------------------------
@contextmanager
def replace_file(path):
    """Yield a binary stream and replace path once the finished file is synced.

    Bind the directory without requiring read access or rejecting directory
    symlinks. Close the stream before replacing, while retaining the fd that
    identifies the file. The directory entry is not synced. Identity checks
    can miss changes between the last check and replace or unlink.
    """
    if not path.name:
        raise ValueError(f"{path} has no file name")
    folder = os.open(path.parent, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    published = None
    try:
        directory = dir_identity(os.fstat(folder))
        name, temp = own_temp(folder, path, prefix=".understeer-write-")
        try:
            out = os.fdopen(temp, "wb", closefd=False)
            try:
                yield out
                out.flush()
                os.fsync(temp)
            except BaseException:
                try:
                    out.close()
                except OSError as e:
                    log.warning("Could not close the stream for %s: %s", path, e)
                raise
            out.close()
            if dir_identity(os.stat(path.parent)) != directory:
                raise OSError(errno.ESTALE, "its folder changed", str(path))
            if not is_own_temp(folder, name, temp):
                raise OSError(errno.ESTALE, "its temporary file was replaced", str(path))
            os.replace(name, path.name, src_dir_fd=folder, dst_dir_fd=folder)
            published = path
        except BaseException as e:
            # Only the name relative to the original directory is considered.
            remainder = remove_own(folder, name, temp)
            if remainder == "left":
                try:
                    if dir_identity(os.stat(path.parent)) == directory:
                        e.part_left = path.parent / name
                    else:
                        remainder = "unknown"
                except OSError:
                    remainder = "unknown"
            if remainder == "unknown":
                e.part_unsure = True
            raise
        finally:
            close_after_error(temp, name, published=published)
    finally:
        close_after_error(folder, path.parent, published=published)


def write_file(path, data):
    """Write UTF-8 text or bytes and publish the complete file in one step."""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with replace_file(path) as out:
        out.write(data.encode("utf-8") if isinstance(data, str) else data)


def write_new_file(path, data):
    """Make the file path with data (bytes), never replacing anything:
    written whole to a temporary *.part file of its own in the same
    folder first, then linked to path, which fails if path is taken.
    Returns file_seen() of what was made, to tell it later from a file
    changed or put there by someone else. Raises OSError; the temporary
    file is removed (one that can't be is logged; backups and the bin
    leave *.part files out)."""
    path = pathlib.Path(path)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".understeer-new-",
                                suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            st = os.fstat(f.fileno())
        os.link(temp, path, follow_symlinks=False)
    finally:
        try:
            os.unlink(temp)
        except OSError as e:
            log.warning("Could not delete %s: %s", temp, e)
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def sync_folder(path):
    """Make the entries of the folder path durable: what was made, renamed
    or removed in it before. Raises OSError."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
