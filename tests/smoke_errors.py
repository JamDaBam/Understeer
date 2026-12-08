"""The error gate of the UI smoke test: every ERROR (or CRITICAL) record
of the app's logger counts as a failure, unless the scenario that caused
it expected exactly that message, that many times.

Plain Python (no GTK), so tests/test_smoke_errors.py can test it.

How it works:

- ErrorGate is a logging handler on the logger "understeer". It is put
  there early (install()), before anything of Understeer is imported;
  session_log.setup() takes every handler away, so after it, once, the
  gate is put back (after_setup()). What was logged before then is kept
  and judged; an ERROR line the session log got while setup() ran (the
  gate wasn't there then) counts as well. Whether the gate still works
  (attached, not filtered, nothing disabled on the way) is checked at
  every control point (problems()): the smoke test stops at once if not.

- Scopes: the smoke test opens one for each step (scope()), and a step
  may say which ERROR messages it causes (Scope.expect(): the exact text,
  how many times). A scope is judged when it ends: an ERROR not expected
  there, one too many, or one expected and missing is a failure. No
  patterns, no message accepted anywhere else.

- Where a record comes from: code run in the step belongs to the step's
  scope; work started there for later (bind(): a thread's target, a main
  loop callback) keeps belonging to it, wherever it runs. An ERROR of a
  scope that has ended can't be expected by any other one: it is a
  failure ("late"); so is one of a thread nothing bound ("unbound").

- An uncaught exception is logged by session_log's excepthook (one ERROR
  record; in a thread: its threading.excepthook) and then given to the
  hook before it, the smoke test's own:
  claim_hook() tells that hook it was that very incident, so it is
  counted once. Only the record logged right before on the same thread
  is claimed, nothing else with the same text, type or exception.
"""
import collections
import contextlib
import logging
import re
import threading

# A line of the session log (FORMAT of understeer/log.py) at ERROR or
# CRITICAL: "2026-12-08 11:17:07,123 ERROR   understeer.window: ..."
SESSION_LOG_ERROR = re.compile(
    r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} (ERROR|CRITICAL)\s")
# The records session_log's sys.excepthook and threading.excepthook log
# for an uncaught exception (their msg, before formatting)
UNCAUGHT = ("Unexpected error", "Unexpected error in thread %s")


class Scope:
    """What happened in one scenario: the ERROR messages it expects (exact
    text -> how many) and those that came from it."""

    def __init__(self, name, probe=False):
        self.name = name
        self.probe = probe          # the gate's own probe, counted apart
        self.expected = collections.Counter()
        self.seen = []
        self.closed = False

    def expect(self, message, count=1):
        """message (exact text) comes from this scope count times."""
        if self.closed:
            raise RuntimeError(f"{self.name} has ended: nothing to expect")
        if not isinstance(message, str) or not message:
            raise TypeError("an expected message is a text, not empty")
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            raise ValueError("an expected message comes at least once")
        self.expected[message] += count

    def expect_all(self, messages):
        """expect() each of messages (text -> how many times)."""
        for message, count in messages.items():
            self.expect(message, count)


# Where a record of a thread nothing bound comes from: no scenario's
_UNBOUND = Scope("no scenario (a thread or callback nothing bound)")
_UNBOUND.closed = True


class ErrorGate(logging.Handler):
    """See the module. failures: what went wrong, as text, in order."""

    def __init__(self, logger_name="understeer"):
        super().__init__(level=logging.ERROR)
        self.logger_name = logger_name
        self.logger = logging.getLogger(logger_name)
        self.failures = []
        self.accepted = 0           # expected records that came
        self.probe_accepted = 0     # ... of the probe, apart
        self._guard = threading.RLock()     # _fail() may run while held
        self._main = threading.current_thread()
        self._local = threading.local()     # origin of a bound thread; hooks
        self._stack = [Scope("start, before session_log.setup()")]
        self._set_up = False
        self._finished = False

    # -- life cycle ----------------------------------------------------------
    def install(self):
        """Put the gate on its logger (early, before setup())."""
        if self not in self.logger.handlers:
            self.logger.addHandler(self)
        return self

    def close(self):
        """Taken away (e.g. by session_log.setup()): it can be put back."""

    def after_setup(self, log_file):
        """Right after session_log.setup(), which returned log_file (None:
        not set up): once only. Judges what was logged before, counts an
        ERROR line the log file got while setup() ran, puts the gate back
        and opens the scope of the run. Whether the session log was set
        up and the gate works now (problems()); what was logged is judged
        either way, a failure kept, never taken back."""
        if self._set_up:
            self._fail("the error gate was set up twice")
            return False
        self._set_up = True
        if log_file is None:
            self._fail("the session log wasn't set up (session_log.setup() "
                       "returned None)")
        else:
            try:
                with open(log_file, encoding="utf-8", errors="replace") as f:
                    for line in f:
                        if SESSION_LOG_ERROR.match(line):
                            self._fail("ERROR logged while session_log.setup() "
                                       f"ran: {line.rstrip()}")
            except OSError as e:
                self._fail(f"the session log can't be read after setup: {e}")
        if self not in self.logger.handlers:
            self.logger.addHandler(self)
        start = self._stack.pop()
        self._judge(start)
        self._stack.append(Scope("the run"))
        problems = self.problems()
        for problem in problems:
            self._fail(f"error gate not effective after setup: {problem}")
        return log_file is not None and not problems

    def problems(self):
        """Why an ERROR record might not reach the gate (empty: none seen):
        not on its logger, a level, a filter or something disabled on the
        way from the logger or one of its children."""
        found = []
        logger = self.logger
        if self not in logger.handlers:
            found.append(f"not on the logger {self.logger_name!r}")
        if self.level > logging.ERROR:
            found.append(f"its own level is {logging.getLevelName(self.level)}")
        if self.filters:
            found.append("it has filters")
        if logging.root.manager.disable >= logging.ERROR:
            found.append("logging.disable() hides ERROR records")
        loggers = [logger] + [
            child for name, child in list(logging.root.manager.loggerDict.items())
            if name.startswith(self.logger_name + ".")
            and isinstance(child, logging.Logger)]
        for each in loggers:
            if each.disabled:
                found.append(f"the logger {each.name!r} is disabled")
            if each.getEffectiveLevel() > logging.ERROR:
                found.append(f"the logger {each.name!r} drops ERROR records")
            if each.filters:
                found.append(f"the logger {each.name!r} has filters")
            if each is not logger and not each.propagate:
                found.append(f"the logger {each.name!r} doesn't pass records on")
        return found

    def finish(self):
        """At the end: every scope still open judged, the gate checked
        once more; a record after this is a failure."""
        for problem in self.problems():
            self._fail(f"error gate not effective at the end: {problem}")
        with self._guard:
            open_scopes, self._stack = self._stack[::-1], []
            self._finished = True
        for scope in open_scopes:
            if not scope.closed:
                self._judge(scope)

    # -- scopes --------------------------------------------------------------
    @contextlib.contextmanager
    def scope(self, name, probe=False):
        """A scenario, on the main thread: what it logs at ERROR and what
        it expects are judged when it ends."""
        if threading.current_thread() is not self._main:
            raise RuntimeError("scopes are opened on the main thread only")
        scope = Scope(name, probe)
        with self._guard:
            self._stack.append(scope)
        try:
            yield scope
        finally:
            with self._guard:
                if self._stack and self._stack[-1] is scope:
                    self._stack.pop()
                else:
                    self._fail(f"{name}: scopes ended out of order")
                    if scope in self._stack:
                        self._stack.remove(scope)
            self._judge(scope)

    def current(self):
        """The innermost scope open on the main thread (None if none)."""
        with self._guard:
            return self._stack[-1] if self._stack else None

    def bind(self, function):
        """function, run later (in a thread, or by the main loop), as part
        of the scope it is bound in now: its records belong there."""
        origin = self._origin() or _UNBOUND

        def bound(*args, **kwargs):
            if threading.current_thread() is self._main:
                with self._guard:
                    self._stack.append(origin)
                try:
                    return function(*args, **kwargs)
                finally:
                    with self._guard:
                        if self._stack and self._stack[-1] is origin:
                            self._stack.pop()
                        else:
                            self._fail(f"{origin.name}: a callback left the "
                                       "scopes out of order")
            before = getattr(self._local, "origin", None)
            self._local.origin = origin
            try:
                return function(*args, **kwargs)
            finally:
                self._local.origin = before
        return bound

    def _origin(self):
        """The scope a record logged now comes from; None if none."""
        if threading.current_thread() is self._main:
            with self._guard:
                return self._stack[-1] if self._stack else None
        return getattr(self._local, "origin", None)

    # -- records -------------------------------------------------------------
    def emit(self, record):
        try:
            message = record.getMessage()
            origin = self._origin()
            self._local.hooked = (
                record.exc_info[1]
                if record.exc_info and record.name == self.logger_name
                and record.msg in UNCAUGHT else None)
            with self._guard:
                if self._finished:
                    late = "after the end"
                elif origin is None or origin is _UNBOUND:
                    late = _UNBOUND.name
                elif origin.closed:
                    late = f"{origin.name}, which had ended"
                else:
                    origin.seen.append(message)
                    return
            self._fail(f"ERROR from {late}: {message}")
        except Exception as e:      # never into the code that logged
            self._fail(f"the error gate failed on a record: {e!r}")

    def claim_hook(self, value):
        """Whether the exception value given to an excepthook now is the
        one the ERROR record logged just before on this thread was about
        (session_log's excepthook logs it, then calls the hook before
        it): then that record counts for it. Once only."""
        hooked = getattr(self._local, "hooked", None)
        self._local.hooked = None
        return hooked is not None and hooked is value

    # -- judging -------------------------------------------------------------
    def _judge(self, scope):
        with self._guard:
            scope.closed = True
            seen = collections.Counter(scope.seen)
        for message, count in (seen - scope.expected).items():
            self._fail(f"unexpected ERROR in {scope.name} ({count}x): {message}")
        for message, count in (scope.expected - seen).items():
            self._fail(f"expected ERROR missing in {scope.name} ({count}x): "
                       f"{message}")
        came = sum((seen & scope.expected).values())
        with self._guard:
            if scope.probe:
                self.probe_accepted += came
            else:
                self.accepted += came

    def _fail(self, text):
        with self._guard:
            self.failures.append(text)
