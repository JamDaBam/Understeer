"""Handlers that don't keep dialogs and pages in memory (ui/handlers.py)."""
import gc

import pytest

pytest.importorskip("gi")

from gi.repository import GObject  # noqa: E402

from understeer.ui.handlers import weakly, while_open  # noqa: E402


class Dialog(GObject.Object):
    __gsignals__ = {"closed": (GObject.SignalFlags.RUN_LAST, None, ()),
                    "response": (GObject.SignalFlags.RUN_LAST, None, ())}


class Part(GObject.Object):
    __gsignals__ = {"clicked": (GObject.SignalFlags.RUN_LAST, None, (int,))}


@pytest.fixture
def no_gc():
    """Freed at once, not only by the garbage collector"""
    gc.disable()
    yield
    gc.enable()


def test_a_part_is_connected_until_its_dialog_is_closed():
    dialog, part, told = Dialog(), Part(), []
    while_open(dialog, part, "clicked", lambda p, n: told.append(n))
    dialog.connect("response", lambda d: told.append("response"))
    part.emit("clicked", 1)
    dialog.emit("closed")
    part.emit("clicked", 2)
    dialog.emit("response")         # an Adw.AlertDialog tells it after that
    dialog.emit("closed")
    assert told == [1, "response"]


def test_a_handler_may_close_its_dialog():
    dialog, part, told = Dialog(), Part(), []

    def clicked(_part, n):
        dialog.emit("closed")
        told.append(n)
    while_open(dialog, part, "clicked", clicked)
    part.emit("clicked", 1)
    part.emit("clicked", 2)
    assert told == [1]


def test_a_part_that_its_handler_holds_is_freed_with_the_dialog(no_gc):
    dialog, part, freed = Dialog(), Part(), []
    part.weak_ref(lambda: freed.append(True))
    while_open(dialog, part, "clicked", lambda p, n, held=part: None)
    part = None
    assert not freed
    dialog.emit("closed")
    assert freed


def test_a_part_taken_away_earlier_is_not_held(no_gc):
    dialog, part, freed = Dialog(), Part(), []
    part.weak_ref(lambda: freed.append(True))
    while_open(dialog, part, "clicked", lambda p, n: None)
    part = None
    assert freed
    dialog.emit("closed")


class Page:
    def __init__(self):
        self.told = []


@pytest.mark.parametrize("kind", [Page, Part])
def test_a_handler_does_not_hold_its_owner(kind, no_gc):
    owner, told, freed = kind(), [], []
    handler = weakly(owner, lambda owner, *args: told.append((type(owner), args)) or 5)
    assert handler(1, 2) == 5 and told == [(kind, (1, 2))]
    if kind is Part:
        owner.weak_ref(lambda: freed.append(True))
    owner = None
    assert handler(3) is None and len(told) == 1
    assert kind is Page or freed
