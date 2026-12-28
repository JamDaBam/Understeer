"""Signal handlers that don't keep widgets in memory for ever.

A widget holds its handlers. A handler that holds the widget in turn, itself
or through the dialog or page it is in, closes a circle, and Python can't
free it: it doesn't see that GTK holds the parts of a widget. So every
dialog closed and every page built anew would stay in memory. A handler that
holds only the window is fine, and so is one that uses the widget it is
called with."""
import weakref

from gi.repository import GObject


def while_open(dialog, part, signal, handler):
    """Connect a part of dialog to handler until the dialog is closed; then
    handler may hold the dialog and its other parts. Not for signals of the
    dialog itself: an Adw.AlertDialog may tell its response only after
    "closed"."""
    if not hasattr(dialog, "part_handlers"):
        dialog.part_handlers = []
        dialog.connect("closed", _end_part_handlers)
    # Weak: parts taken away while it is open are free at once
    dialog.part_handlers.append((part.weak_ref(), part.connect(signal, handler)))


def _end_part_handlers(dialog):
    for ref, handler_id in dialog.part_handlers:
        part = ref()
        if part is not None and part.handler_is_connected(handler_id):
            part.disconnect(handler_id)
    dialog.part_handlers.clear()


def weakly(owner, call):
    """A handler that calls call(owner, ...) without holding owner, e.g.
    the object of a page with its widgets. Nothing happens once owner is
    gone, so something else must hold it as long as it is needed."""
    ref = (owner.weak_ref() if isinstance(owner, GObject.Object)
           else weakref.ref(owner))

    def handler(*args):
        owner = ref()
        return None if owner is None else call(owner, *args)
    return handler
