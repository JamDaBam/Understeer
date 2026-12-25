"""Whether the wheelbase took a value, told by its answers: with files in
place of the driver's and a model of a wheelbase in place of the kernel's
events. No GTK, no real wheelbase, no socket."""
import errno

import pytest

from understeer import answers, safe_files
from understeer.answers import Answers

NAMES = ("FF", "SHO", "NDP")


class Base:
    """The wheelbase behind the files of folder, and the Listener that
    hears it: a value changed there is taken and answered with a report of
    all its values, but one refused(name, value) says no to is ignored."""

    def __init__(self, folder, refused=lambda name, value: False):
        self.folder, self.refused = folder, refused
        self.has = self.files()
        self.deaf = self.lost = False
        self.waits = []

    def files(self):
        return {n: (self.folder / n).read_text() for n in (*NAMES, "SLOT")}

    def report(self, **values):
        """Changed on the wheelbase itself."""
        self.has.update({n: f"{v}\n" for n, v in values.items()})
        self.pending = True

    pending = False

    def heard(self, name, timeout=0):
        assert name == self.folder.name
        self.waits.append(timeout)
        if self.lost:
            self.lost = False
            return None
        taken = {} if self.pending else {
            n: v for n, v in self.files().items()
            if v != self.has[n] and not self.refused(n, int(v))}
        if self.deaf or not (taken or self.pending):
            return False
        self.has.update(taken)
        self.pending = False
        for n, v in self.has.items():
            (self.folder / n).write_text(v)
        return True

    def close(self):
        pass


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "0003:0EB7:0020.0001"
    d.mkdir()
    for name, value in {"FF": 50, "SHO": 100, "NDP": 15, "SLOT": 2,
                        "advanced_mode": 1}.items():
        (d / name).write_text(f"{value}\n")
    return d


@pytest.fixture
def base(folder):
    return Base(folder, lambda n, v: n == "SHO" and v not in (0, 100))


@pytest.fixture
def heard(folder, base):
    found = Answers(NAMES, base)
    found.look(str(folder))
    return found


def write(heard, folder, **values):
    heard.begin()
    for name, value in values.items():
        heard.look(str(folder))
        (folder / name).write_text(f"{value}\n")
        heard.wrote(name)


def test_a_value_ignored_is_told_with_the_one_kept(heard, folder):
    write(heard, folder, FF=60, SHO=50, NDP=20)
    assert heard.not_taken == {"SHO": (50, 100)}
    assert heard.refused == [("SHO", 50)]
    assert heard.details() == "SHO 50"


def test_the_value_kept_stands_in_until_the_driver_shows_it(heard, folder):
    write(heard, folder, FF=60, SHO=50)
    assert (folder / "SHO").read_text() == "50\n"       # the driver's copy
    assert heard.value("SHO", 50) == 100
    assert heard.value("SHO", 30) == 30                 # written elsewhere
    assert heard.value("FF", 60) == 60


@pytest.mark.parametrize("value", [0, 100])
def test_a_value_taken_after_all_ends_it(heard, folder, value):
    """0 is answered; 100 is what it has, so there is no answer to wait
    for and nothing is told."""
    write(heard, folder, FF=60, SHO=50)
    write(heard, folder, SHO=value)
    assert heard.not_taken == {} and heard.value("SHO", value) == value


def test_nothing_is_told_before_an_answer_was_heard(heard, folder, base):
    write(heard, folder, SHO=50)
    assert heard.not_taken == {} and not heard.heard_any
    assert heard.details() == "not known, no answer heard"
    assert set(base.waits) == {0}                       # nor waited for
    write(heard, folder, FF=60)                         # its report shows it
    assert heard.not_taken == {"SHO": (50, 100)}


def test_a_wheelbase_that_never_answers_is_not_waited_for(heard, folder, base):
    base.deaf = True
    write(heard, folder, FF=60, SHO=50, NDP=20)
    assert heard.not_taken == {} and set(base.waits) == {0}


def test_a_value_as_it_was_needs_no_answer(heard, folder, base):
    write(heard, folder, FF=60)
    base.waits.clear()
    write(heard, folder, FF=60, NDP=15)
    assert heard.not_taken == {} and set(base.waits) == {0}


def test_waiting_ends_for_a_whole_batch(heard, folder, base, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(answers.time, "monotonic", lambda: now[0])
    write(heard, folder, FF=60)
    real = base.heard

    def slowly(name, timeout=0):
        now[0] += timeout
        return real(name, timeout)
    base.heard, base.deaf = slowly, True
    for value in range(10, 20):
        heard.look(str(folder))
        (folder / "NDP").write_text(f"{value + 10}\n")
        heard.wrote("NDP")
    assert now[0] == pytest.approx(answers.BATCH_WAIT_S, abs=answers.ANSWER_S)


def test_a_value_the_wheelbase_rounds_is_taken(heard, folder, base):
    """Another value than before and than written: not ignored."""
    write(heard, folder, FF=60)
    (folder / "NDP").write_text("33\n")
    base.report(NDP=30)
    base.refused = lambda n, v: True
    heard.wrote("NDP")
    assert heard.not_taken == {}


@pytest.mark.parametrize("change", [{"SHO": 0}, {"SLOT": 3}])
def test_changed_on_the_wheelbase(heard, folder, base, change):
    write(heard, folder, FF=60, SHO=50)
    base.report(**change)
    heard.look(str(folder))
    assert heard.not_taken == {} and heard.refused == [("SHO", 50)]


def test_an_answer_that_came_late(heard, folder, base):
    """Told as not taken, then the wheelbase has it all the same."""
    write(heard, folder, FF=60, SHO=50)
    base.report(SHO=50)
    heard.look(str(folder))
    assert heard.not_taken == {} and heard.details() == "none"


def test_a_value_known_to_be_ignored_is_waited_for_less(heard, folder, base):
    write(heard, folder, FF=60, SHO=50)
    assert max(base.waits) == answers.ANSWER_S
    base.waits.clear()
    write(heard, folder, SHO=50)
    assert max(base.waits) == answers.KNOWN_S
    assert heard.not_taken == {"SHO": (50, 100)} and heard.refused == [("SHO", 50)]


def test_another_report_leaves_it(heard, folder, base):
    write(heard, folder, FF=60, SHO=50)
    base.report(NDP=20)
    heard.look(str(folder))
    assert heard.not_taken == {"SHO": (50, 100)}
    assert (folder / "SHO").read_text() == "100\n"


def test_lost_events(heard, folder, base):
    """What is known stays while the driver shows the same: a report lost
    would have replaced the value ignored."""
    write(heard, folder, FF=60, SHO=50)
    base.lost = True
    heard.look(str(folder))
    assert heard.not_taken == {"SHO": (50, 100)} and heard.heard_any
    (folder / "SHO").write_text("100\n")
    base.lost = True
    heard.look(str(folder))
    assert heard.not_taken == {} and heard.refused == [("SHO", 50)]


def test_lost_events_of_a_model_not_heard_yet(heard, folder, base):
    base.lost = True
    heard.look(str(folder))
    assert not heard.heard_any and heard.not_taken == {}


def test_another_wheelbase_forgets_everything(heard, folder):
    write(heard, folder, FF=60, SHO=50)
    folder.rename(folder.with_name("gone"))
    heard.look(str(folder))
    assert heard.not_taken == {} and heard.refused == []
    heard.wrote("SHO")                                  # nothing to read


# -- kept for the next start -------------------------------------------------
@pytest.fixture
def path(tmp_path):
    return tmp_path / "state" / "answers.json"


def started(folder, base, path):
    found = Answers(NAMES, base, path)
    found.look(str(folder))
    return found


def test_a_value_ignored_is_known_after_a_restart(folder, base, path):
    """The driver still shows 30, the wheelbase has 0: 0 is what is told,
    and the next value ignored is told at once, without an answer."""
    first = started(folder, base, path)
    write(first, folder, SHO=0)
    write(first, folder, SHO=30)
    first.close()
    again = started(folder, base, path)
    assert again.not_taken == {"SHO": (30, 0)} and again.value("SHO", 30) == 0
    assert again.details() == "SHO 30"
    write(again, folder, SHO=0)                 # it has that: no answer
    assert again.not_taken == {}
    write(again, folder, SHO=40)
    assert again.not_taken == {"SHO": (40, 0)}


def test_kept_once_and_only_if_it_changed(folder, base, path, monkeypatch):
    found = started(folder, base, path)
    found.save()
    assert not path.exists()                    # never heard: nothing to keep
    write(found, folder, FF=60)
    found.save()
    monkeypatch.setattr(safe_files, "write_file", lambda *a: pytest.fail("again"))
    found.save()


@pytest.mark.parametrize("change", ["value", "slot", "boot", "folder"])
def test_not_taken_up_if_anything_changed(folder, base, path, change, monkeypatch, tmp_path):
    """Then the driver shows what the wheelbase reported since."""
    first = started(folder, base, path)
    write(first, folder, FF=60, SHO=50)
    first.close()
    if change == "boot":
        (tmp_path / "boot").write_text("another\n")
        monkeypatch.setattr(answers, "BOOT_ID", str(tmp_path / "boot"))
    elif change == "folder":                    # plugged in again
        folder = folder.rename(folder.with_name("0003:0EB7:0020.0002"))
        base.folder = folder
    else:
        base.report(**({"NDP": 40} if change == "value" else {"SLOT": 3}))
        base.heard(folder.name)
    again = started(folder, base, path)
    assert again.not_taken == {} and again.heard_any


def test_the_first_value_after_plugging_in(folder, base, path):
    """The model is known to answer: told without waiting for a report."""
    first = started(folder, base, path)
    write(first, folder, FF=60)
    first.close()
    folder = folder.rename(folder.with_name("0003:0EB7:0020.0002"))
    base.folder = folder
    again = started(folder, base, path)
    write(again, folder, SHO=50)
    assert again.not_taken == {"SHO": (50, 100)}


def test_another_model_is_not_known_to_answer(folder, base, path):
    first = started(folder, base, path)
    write(first, folder, FF=60)
    first.close()
    folder = folder.rename(folder.with_name("0003:0EB7:0E03.0002"))
    base.folder = folder
    again = started(folder, base, path)
    write(again, folder, SHO=50)
    assert again.not_taken == {} and not again.heard_any


@pytest.mark.parametrize("text", [
    "", "{", "[]", "{}", "[" * 100000, '{"models": 1}', "\xff",
    '{"models": [], "real": {"SHO": "x"}, "state": [], "not_taken": {}}',
    '{"models": [], "real": {}, "state": [], "not_taken": {"SHO": 1}}',
    '{"models": [[]], "real": {}, "state": [], "not_taken": {}}'])
def test_a_file_that_cannot_be_used(folder, base, path, text):
    path.parent.mkdir()
    path.write_bytes(text.encode("latin-1"))
    found = started(folder, base, path)
    assert not found.heard_any and found.not_taken == {}
    write(found, folder, FF=60, SHO=50)
    found.close()
    assert answers.read_memory(path)["not_taken"] == {"SHO": 50}


def test_a_file_that_cannot_be_written(folder, base, tmp_path):
    (tmp_path / "file").write_text("")
    found = started(folder, base, tmp_path / "file" / "answers.json")
    write(found, folder, FF=60, SHO=50)
    found.close()                               # told in the log only
    assert found.not_taken == {"SHO": (50, 100)}


# -- the events of the kernel ------------------------------------------------
NAME = "0003:0EB7:0020.0001"
EVENT = (b"change@/devices/x/ftec_tuning/" + NAME.encode() + b"\0ACTION=change\0"
         b"DEVPATH=/devices/x/ftec_tuning/" + NAME.encode()
         + b"\0SUBSYSTEM=ftec_tuning\0SEQNUM=1\0")


@pytest.mark.parametrize("data, found", [
    (EVENT, True), (b"", False), (b"\xff\0" * 40, False),
    (EVENT.replace(b"ACTION=change", b"ACTION=add"), False),
    (EVENT.replace(b"SUBSYSTEM=ftec_tuning", b"SUBSYSTEM=hid"), False),
    (EVENT.replace(b".0001", b".0002"), False),
])
def test_only_a_change_of_that_folder_counts(data, found):
    assert answers.is_change(data, NAME) is found


class Socket:
    def __init__(self, *events):
        self.events, self.closed = list(events), False

    def bind(self, address):
        assert address == (0, answers.KERNEL_EVENTS)

    def recvfrom(self, _size):
        if not self.events:
            raise BlockingIOError
        event = self.events.pop(0)
        if isinstance(event, OSError):
            raise event
        return event

    def close(self):
        self.closed = True


def listener(monkeypatch, *events):
    sock = Socket(*events)
    monkeypatch.setattr(answers.socket, "socket", lambda *a: sock)
    monkeypatch.setattr(answers.select, "select", lambda *a: ([], [], []))
    return answers.Listener()


def test_events_of_the_kernel_only(monkeypatch):
    kernel, other = (0, 1), (4711, 1)
    assert listener(monkeypatch, (EVENT, kernel)).heard(NAME) is True
    assert listener(monkeypatch, (EVENT, other)).heard(NAME) is False
    assert listener(monkeypatch, (b"x", kernel), (EVENT, kernel),
                    (b"x", kernel)).heard(NAME) is True
    assert listener(monkeypatch).heard(NAME, 0.01) is False


def test_too_many_events(monkeypatch):
    lost = OSError(errno.ENOBUFS, "no buffer space")
    assert listener(monkeypatch, lost).heard(NAME) is None


def test_no_events_to_be_had(monkeypatch):
    def refused(*_args):
        raise PermissionError(errno.EPERM, "not permitted")
    monkeypatch.setattr(answers.socket, "socket", refused)
    found = answers.Listener()
    assert found.heard(NAME, 1) is False
    found.close()
