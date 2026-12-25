"""Whether the wheelbase took a value, told by its answers. Without GTK.

A value written changes the driver's copy at once, and that is what is read
back. The wheelbase itself answers a change with a report of all its values,
which hid-fanatecff copies over its own and tells with an event of the
kernel (KOBJ_CHANGE of the tuning folder). A CSL DD does so within 5 ms, but
not for a value it ignores: of the wheel vibration (SHO) it only takes 0
and 100 (with a Podium Steering Wheel GT). The driver then goes on showing
the value ignored until the next report puts the old one back.

So a changed value without an answer was not taken. That is only told of a
model that was heard to answer before. The driver asks the wheelbase for its
values only when it is connected, so a value ignored would be shown as its
own after a restart of the app: what the wheelbase has is kept in a file
(FILE) and taken up again while the driver shows just what it did then.
Nothing here writes to the wheelbase.
"""
import json
import logging
import os
import select
import socket
import time

from . import safe_files
from .device import VALUE_READY, read_value_strict, tuning_identity
from .log import LOG_DIR

log = logging.getLogger("understeer.answers")

NETLINK_KOBJECT_UEVENT = 15     # linux/netlink.h
KERNEL_EVENTS = 1               # the group the kernel sends its events to
ANSWER_S = 0.1                  # how long to wait for an answer
KNOWN_S = 0.02                  # ... for a value it didn't take before
BATCH_WAIT_S = 0.3              # ... at most for all values written in one go
STATE = ("SLOT", "advanced_mode")
FILE = LOG_DIR / "answers.json"
BOOT_ID = "/proc/sys/kernel/random/boot_id"     # folder names start anew then


class Listener:
    """The events of the kernel for tuning folders. Needs no permission;
    where they can't be had (a sandbox), nothing is ever heard."""

    def __init__(self):
        self._socket = None
        try:
            self._socket = socket.socket(
                socket.AF_NETLINK, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK
                | socket.SOCK_CLOEXEC, NETLINK_KOBJECT_UEVENT)
            self._socket.bind((0, KERNEL_EVENTS))
        except (OSError, AttributeError) as e:
            log.info("The answers of the wheelbase can't be heard: %s", e)
            self.close()

    def close(self):
        if self._socket is not None:
            self._socket.close()
            self._socket = None

    def heard(self, name, timeout=0):
        """Whether the tuning folder called name changed since this was
        last asked, waiting for it up to timeout seconds. None if events
        were lost: then it can't be told."""
        if self._socket is None:
            return False
        end, found = time.monotonic() + timeout, False
        while True:
            try:
                data, sender = self._socket.recvfrom(65536)
            except BlockingIOError:
                left = end - time.monotonic()
                if found or left <= 0:
                    return found
                select.select([self._socket], [], [], left)
                continue
            except OSError as e:            # e.g. ENOBUFS: too many at once
                log.info("Events of the wheelbase were lost: %s", e)
                return None
            # Only the kernel itself (0) is believed, no other program
            found = found or (sender[0] == 0 and is_change(data, name))


def is_change(data, name):
    """Whether data, an event of the kernel, is a change of the tuning
    folder called name."""
    fields = data.split(b"\0")
    path = next((f[8:] for f in fields if f.startswith(b"DEVPATH=")), b"")
    return (b"ACTION=change" in fields and b"SUBSYSTEM=ftec_tuning" in fields
            and path.rsplit(b"/", 1)[-1] == os.fsencode(name))


def read_memory(path):
    """What was kept in path (Answers.save()); {} if there is nothing in
    it that can be used."""
    def numbers(found, kind):
        return isinstance(found, dict) and all(type(v) is kind for v in found.values())
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if (isinstance(data["models"], list) and numbers(data["real"], int)
                and isinstance(data["state"], list) and numbers(data["not_taken"], int)
                and set(data["not_taken"]) <= set(data["real"])
                and all(isinstance(m, str) for m in data["models"])):
            return data
        log.warning("Not used, not as written: %s", path)
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as e:
        log.warning("Not used: %s (%s)", path, e)
    return {}


class Answers:
    """What the wheelbase is known to have, from its reports.

    names: the settings (ids). Values are those the driver's files show.
    not_taken: {id: (value written, value the wheelbase kept)}, until the
    setting is taken, changed on the wheelbase or another slot is used.
    refused: every (id, value written) not taken by this wheelbase so far.
    path: the file it is kept in (None: in none), see save().
    """

    def __init__(self, names, listener=None, path=None):
        self.names = tuple(names)
        self.listener = Listener() if listener is None else listener
        self.path = path
        self._memory = {} if path is None else read_memory(path)
        self._models = set(self._memory.get("models", ()))  # heard to answer
        try:
            with open(BOOT_ID, encoding="ascii") as f:
                self._boot = f.read().strip()
        except OSError:
            self._boot = None
        self._forget(None)

    def _forget(self, identity, kept=None):
        """Another wheelbase, or events lost: only what was kept of it, or
        else what the driver shows, asked for when it was connected, is
        known; that only of a model that answers."""
        self._identity = identity
        self._real = {}             # as of its last report
        self._state = None          # ... in this slot and tuning menu
        self._before = {} if identity is None else self._read_all()
        self._open = {}             # written since, not answered (yet)
        self._waited = 0.0
        self.not_taken = {}
        self.refused = []
        if self.heard_any:
            self._real, self._state = self._before, self._read_state()
            self._recall(self._memory if kept is None else kept)

    def _recall(self, kept):
        """Take up what was kept, if the driver shows just that: no report
        came in since, it would have replaced a value not taken."""
        real = kept.get("real", {})
        ignored = kept.get("not_taken", {})
        if (self._boot is not None and kept.get("boot") == self._boot
                and kept.get("folder") == self._identity[0]
                and tuple(kept["state"]) == self._state
                and {**real, **ignored} == self._before):
            self._real = dict(real)
            self.not_taken = {n: (v, real[n]) for n, v in ignored.items()}
            self.refused = list(ignored.items())
            if ignored:
                log.info("Still not taken by the wheelbase: %s", " ".join(
                    f"{n}={v} (stays {real[n]})" for n, v in ignored.items()))

    def _known(self):
        """What is known now, as kept in the file."""
        return {"models": sorted(self._models), "boot": self._boot,
                "folder": self._identity[0], "state": list(self._state),
                "real": dict(self._real),
                "not_taken": {n: v for n, (v, _kept) in self.not_taken.items()}}

    def save(self):
        """Keep what is known in the file, if it changed."""
        if self.path is None or not self.heard_any:
            return
        data = self._known()
        if data == self._memory:
            return
        self._memory = data
        try:
            safe_files.write_file(self.path, json.dumps(data, indent=1).encode())
        except OSError as e:
            log.warning("Not kept: %s (%s)", self.path, e)

    def close(self):
        self.save()
        self.listener.close()

    @property
    def _model(self):
        """Bus, vendor and product of the wheelbase, e.g. 0003:0EB7:0020."""
        return os.path.basename(self._identity[0]).split(".")[0]

    @property
    def heard_any(self):
        """Whether this model of wheelbase was heard to answer."""
        return self._identity is not None and self._model in self._models

    # -- called around writing (device.write_tuning()) and now and then ------
    def begin(self):
        """Values are written in one go now."""
        self._waited = 0.0

    def look(self, folder):
        """Take in the reports that came in since the last look."""
        identity = tuning_identity(folder)
        if identity != self._identity:
            self._forget(identity)
        if identity is not None:
            self._listen()

    def wrote(self, name):
        """The driver took a value for name just now, after look()."""
        shown = None if self._identity is None else self._read(name)
        if shown is None:
            return
        self._open[name] = shown
        kept = self._real.get(name)
        if self._listen() or kept is None:
            return                          # answered, or nothing to go by
        if shown == kept:                   # nothing changed: no answer
            self._open.pop(name, None)
            self.not_taken.pop(name, None)
            return
        if self._waited >= BATCH_WAIT_S:
            return                          # told by the next report
        since = time.monotonic()
        known = (name, shown) in self.refused       # e.g. a slider moved
        answered = self._listen(KNOWN_S if known else ANSWER_S)
        self._waited += time.monotonic() - since
        if not answered and name in self._open:
            del self._open[name]
            self._refuse(name, shown, kept)

    def value(self, name, value):
        """value, read from the driver for name, or the one the wheelbase
        has instead while the driver still shows one it didn't take."""
        wanted, kept = self.not_taken.get(name, (None, None))
        return kept if value == wanted else value

    def details(self):
        """The line about it in a problem report."""
        if self.refused:
            return ", ".join(f"{n} {v}" for n, v in self.refused[-20:])
        return "none" if self.heard_any else "not known, no answer heard"

    # -- internals -----------------------------------------------------------
    def _read(self, name):
        state, value, _error = read_value_strict(os.path.join(self._identity[0], name))
        return value if state == VALUE_READY else None

    def _read_all(self):
        return {n: v for n in self.names if (v := self._read(n)) is not None}

    def _read_state(self):
        found = []
        for name in STATE:
            try:
                with open(os.path.join(self._identity[0], name),
                          encoding="ascii", errors="replace") as f:
                    found.append(f.read(16).strip())
            except OSError:
                found.append(None)
        return tuple(found)

    def _listen(self, timeout=0):
        """Whether a report came in; what it says is taken over."""
        heard = self.listener.heard(os.path.basename(self._identity[0]), timeout)
        if heard is None:
            refused = self.refused
            self._forget(self._identity, self._known() if self.heard_any else {})
            self.refused = refused
        elif heard:
            self._report()
        return bool(heard)

    def _report(self):
        """The driver shows what the wheelbase has now."""
        before, self._real = self._real or self._before, self._read_all()
        old_state, self._state = self._state, self._read_state()
        self._models.add(self._model)
        written, self._open = self._open, {}
        if old_state not in (None, self._state):    # another slot or menu
            self.not_taken = {}
            return
        for name, (wanted, kept) in list(self.not_taken.items()):
            if self._real.get(name) != kept:
                del self.not_taken[name]
                if self._real.get(name) == wanted:  # taken, answered late
                    self.refused.remove((name, wanted))
        for name, wanted in written.items():
            real = self._real.get(name)
            if real is not None and real != wanted and real == before.get(name):
                self._refuse(name, wanted, real)
            else:                           # taken, maybe rounded
                self.not_taken.pop(name, None)

    def _refuse(self, name, wanted, kept):
        self.not_taken[name] = (wanted, kept)
        if (name, wanted) not in self.refused:
            self.refused.append((name, wanted))
        log.info("Not taken by the wheelbase: %s=%s, stays %s", name, wanted, kept)
