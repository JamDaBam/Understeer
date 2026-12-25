"""Writing to a file of the driver in sysfs, for the display and the LEDs of
the steering wheel, without GTK. The settings go another way, see device.py.
"""
import errno
import os

# How write() ended
OK = "ok"
UNAVAILABLE = "unavailable"     # the file is gone: unplugged, wheel taken off?
DENIED = "denied"               # no permission
FAILED = "failed"               # refused, or another error


def write(path, data):
    """Send data (bytes) to the file at path. Returns (OK, None), or
    UNAVAILABLE, DENIED or FAILED with why, for the log."""
    try:
        # Without O_CREAT: a file that is gone is not made anew.
        # O_TRUNC, as "echo >" uses, means nothing to sysfs.
        fd = os.open(path, os.O_WRONLY | os.O_TRUNC)
    except OSError as e:
        return _failure(e)
    try:
        # One write: the driver takes each write as a whole value.
        written = os.write(fd, data)
    except OSError as e:
        return _failure(e)
    finally:
        os.close(fd)
    if written != len(data):
        return FAILED, f"it took only {written} of {len(data)} bytes"
    return OK, None


def _failure(e):
    why = e.strerror or str(e)
    if e.errno in (errno.ENOENT, errno.ENODEV, errno.ENXIO):
        return UNAVAILABLE, why     # ENODEV: the wheelbase went while writing
    if e.errno in (errno.EACCES, errno.EPERM):
        return DENIED, why
    return FAILED, why
