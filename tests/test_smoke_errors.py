"""The error gate of the UI smoke test (smoke_errors.py): plain Python,
no GTK, no Understeer, each test on a logger of its own."""
import itertools
import logging
import sys
import threading

import pytest

import smoke_errors

_names = itertools.count()


@pytest.fixture
def gate():
    """A gate on a logger of its own, set up as after session_log.setup()
    (no log file to read: after_setup() is tested apart)."""
    g = smoke_errors.ErrorGate(f"smoke_gate_test_{next(_names)}").install()
    g._judge(g._stack.pop())            # "start": nothing logged
    g._stack.append(smoke_errors.Scope("the run"))
    g._set_up = True
    yield g
    g.logger.removeHandler(g)


def failing(g, part):
    return [f for f in g.failures if part in f]


# -- the 12 cases of the concept ----------------------------------------------
def test_expected_record_accepted(gate):
    with gate.scope("step") as s:
        s.expect("Could not save: Disk full")
        gate.logger.error("Could not save: %s", "Disk full")
    gate.finish()
    assert gate.failures == [] and gate.accepted == 1


def test_unexpected_record_fails(gate):
    with gate.scope("step"):
        gate.logger.error("not expected")
    assert failing(gate, "unexpected ERROR in step (1x): not expected")


def test_missing_record_fails(gate):
    with gate.scope("step") as s:
        s.expect("never logged")
    assert failing(gate, "expected ERROR missing in step (1x): never logged")


def test_one_too_many_fails(gate):
    with gate.scope("step") as s:
        s.expect("twice", 2)
        for _ in range(3):
            gate.logger.error("twice")
    assert failing(gate, "unexpected ERROR in step (1x): twice")
    assert gate.accepted == 2


def test_expected_in_another_step_fails_both(gate):
    with gate.scope("A") as a:
        a.expect("for A")
    with gate.scope("B"):
        gate.logger.error("for A")
    assert failing(gate, "expected ERROR missing in A (1x): for A")
    assert failing(gate, "unexpected ERROR in B (1x): for A")


def test_exact_text_only(gate):
    with gate.scope("step") as s:
        s.expect("Could not import: Nothing was imported.")
        gate.logger.error("Could not import: Nothing was imported.\n\nmore")
    assert len(gate.failures) == 2 and gate.accepted == 0


def test_critical_counts_warning_does_not(gate):
    with gate.scope("step"):
        gate.logger.warning("only a warning")
        gate.logger.critical("critical")
    assert gate.failures == ["unexpected ERROR in step (1x): critical"]


def test_child_logger_reaches_gate(gate):
    with gate.scope("step") as s:
        s.expect("from a child")
        logging.getLogger(gate.logger_name + ".window").error("from a child")
    assert gate.failures == [] and gate.accepted == 1


def test_bound_thread_belongs_to_its_step(gate):
    with gate.scope("step") as s:
        s.expect("in a thread")
        t = threading.Thread(target=gate.bind(lambda: gate.logger.error("in a thread")))
        t.start()
        t.join()
    assert gate.failures == [] and gate.accepted == 1


def test_unbound_thread_fails(gate):
    with gate.scope("step") as s:
        s.expect("in a thread")
        t = threading.Thread(target=lambda: gate.logger.error("in a thread"))
        t.start()
        t.join()
    assert failing(gate, "ERROR from no scenario")
    assert failing(gate, "expected ERROR missing in step (1x): in a thread")


def test_bound_callback_runs_in_its_step(gate):
    with gate.scope("step") as s:
        s.expect("in a callback")
        callback = gate.bind(lambda: gate.logger.error("in a callback"))
        with gate.scope("inner"):       # e.g. run by the main loop meanwhile
            callback()
    assert gate.failures == [] and gate.accepted == 1


def test_uncaught_exception_counted_once(gate):
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        info = sys.exc_info()
    with gate.scope("step"):
        # session_log's excepthook: the record, then the hook before it
        gate.logger.error("Unexpected error", exc_info=info)
        assert gate.claim_hook(info[1]) is True
        assert gate.claim_hook(info[1]) is False        # once only
    assert gate.failures == ["unexpected ERROR in step (1x): Unexpected error"]


# -- the cases added by the task ----------------------------------------------
def test_errors_before_and_while_setup_kept(tmp_path):
    g = smoke_errors.ErrorGate(f"smoke_gate_test_{next(_names)}").install()
    try:
        g.logger.error("before setup")
        log_file = tmp_path / "understeer.log"
        log_file.write_text(
            "2026-12-08 11:17:07,123 INFO    understeer: started\n"
            "2026-12-08 11:17:07,124 ERROR   understeer.config: while setup\n")
        g.logger.removeHandler(g)       # as setup() does
        g.close()
        assert g.after_setup(log_file) is True      # it works again ...
        assert g in g.logger.handlers
        # ... and nothing judged before is taken back
        assert failing(g, "unexpected ERROR in start, before session_log.setup() "
                          "(1x): before setup")
        assert failing(g, "ERROR logged while session_log.setup() ran: "
                          "2026-12-08 11:17:07,124 ERROR   understeer.config: while setup")
        assert len(g.failures) == 2
        assert g.after_setup(log_file) is False     # once only
        assert failing(g, "set up twice")
    finally:
        g.logger.removeHandler(g)


def test_setup_without_log_fails(tmp_path):
    g = smoke_errors.ErrorGate(f"smoke_gate_test_{next(_names)}").install()
    try:
        assert g.after_setup(None) is False
        assert failing(g, "session log wasn't set up")
    finally:
        g.logger.removeHandler(g)


@pytest.mark.parametrize("break_it, told", [
    (lambda g: g.logger.removeHandler(g), "not on the logger"),
    (lambda g: setattr(g.logger, "disabled", True), "is disabled"),
    (lambda g: g.logger.setLevel(logging.CRITICAL), "drops ERROR records"),
    (lambda g: g.addFilter(lambda r: False), "it has filters"),
    (lambda g: g.setLevel(logging.CRITICAL), "its own level is CRITICAL"),
    (lambda g: setattr(logging.getLogger(g.logger_name + ".child"), "propagate",
                       False), "doesn't pass records on"),
    (lambda g: logging.disable(logging.ERROR), "logging.disable()"),
])
def test_ineffective_gate_found(gate, break_it, told):
    assert gate.problems() == []
    try:
        break_it(gate)
        assert any(told in p for p in gate.problems())
    finally:
        logging.disable(logging.NOTSET)


def test_late_worker_never_meets_a_later_expectation(gate):
    go, done = threading.Event(), threading.Event()

    def late():
        go.wait(5)
        gate.logger.error("Could not import: late")
        done.set()
    with gate.scope("A"):
        threading.Thread(target=gate.bind(late)).start()
    with gate.scope("B") as b:
        b.expect("Could not import: late")      # the very text, other step
        go.set()
        assert done.wait(5)
    assert failing(gate, "ERROR from A, which had ended: Could not import: late")
    assert failing(gate, "expected ERROR missing in B (1x): Could not import: late")
    assert gate.accepted == 0


def test_late_callback_never_meets_a_later_expectation(gate):
    with gate.scope("A"):
        callback = gate.bind(lambda: gate.logger.error("same text"))
    with gate.scope("B") as b:
        b.expect("same text")
        callback()
    assert failing(gate, "ERROR from A, which had ended: same text")
    assert failing(gate, "expected ERROR missing in B (1x): same text")


def test_two_errors_of_the_same_text_count_twice(gate):
    def incident():
        try:
            raise ValueError("same")
        except ValueError:
            return sys.exc_info()
    first, second = incident(), incident()
    with gate.scope("step") as s:
        s.expect("Unexpected error")
        gate.logger.error("Unexpected error", exc_info=first)
        assert gate.claim_hook(first[1]) is True
        # The second: only its hook called, nothing logged for it now
        assert gate.claim_hook(second[1]) is False
        # The first again (same object), a record in between: not claimed
        gate.logger.error("Unexpected error", exc_info=first)
        gate.logger.error("something else")
        assert gate.claim_hook(first[1]) is False
    assert failing(gate, "unexpected ERROR in step (1x): Unexpected error")
    assert failing(gate, "unexpected ERROR in step (1x): something else")


def test_probe_masks_nothing(gate):
    with gate.scope("before"):
        gate.logger.error("a real error")
    kept = list(gate.failures)
    with gate.scope("probe", probe=True) as p:
        p.expect("probe 1")
        gate.logger.error("probe 1")
    assert gate.failures == kept == ["unexpected ERROR in before (1x): a real error"]
    assert (gate.probe_accepted, gate.accepted) == (1, 0)


def test_after_the_end_fails(gate):
    gate.finish()
    gate.logger.error("too late")
    assert failing(gate, "ERROR from after the end: too late")


def test_thread_exception_hook_record_claimed_in_its_thread(gate):
    claimed = []

    def work():
        try:
            raise OSError("in a thread")
        except OSError:
            info = sys.exc_info()
        gate.logger.error("Unexpected error in thread %s", "T", exc_info=info)
        claimed.append(gate.claim_hook(info[1]))
    with gate.scope("step"):
        t = threading.Thread(target=work)   # unbound: its record fails too
        t.start()
        t.join()
    assert claimed == [True]
    assert failing(gate, "ERROR from no scenario")
