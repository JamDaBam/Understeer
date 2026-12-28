"""Scrolling a page while something is dragged near its top or bottom edge."""
from gi.repository import GLib, Gtk

from .handlers import weakly

ZONE = 60           # how close to an edge scrolling starts, in pixels
FASTEST = 1200      # pixels per second right at the edge
LONGEST_STEP = 0.05     # seconds: no jump after a frame that took long


def speed(y, height):
    """Pixels per second to scroll with the pointer at y of a page this
    high: negative is up, 0 between the zones; faster nearer the edge."""
    zone = min(ZONE, height / 4)        # a low page keeps a middle to rest in
    if zone <= 0:
        return 0
    if y < zone:
        return -FASTEST * min(1, (zone - y) / zone)
    if y > height - zone:
        return FASTEST * min(1, (y - height + zone) / zone)
    return 0


class EdgeScroll:
    """Scrolls page (a Gtk.ScrolledWindow) between start() and stop(), as
    long as a drag is held near its top or bottom edge."""

    def __init__(self, page, moved):
        """moved(x, y): called when the content under the pointer may be
        another one, as the pointer or the page moved; x and y are None
        once the drag has left the page or ended."""
        self.page = page
        self.active = False         # between start() and stop()
        self._moved = moved
        self._at = None             # the pointer on the page
        self._tick = 0
        self._last = None           # time of the last step
        motion = Gtk.DropControllerMotion()
        for signal in ("enter", "motion"):
            motion.connect(signal, weakly(self, lambda self, _c, x, y: self.pointer(x, y)))
        motion.connect("leave", weakly(self, lambda self, _c: self.leave()))
        page.add_controller(motion)

    def start(self):
        self.active = True

    def stop(self):
        """The drag has ended, or its page is built again."""
        self.active = False
        self.leave()

    def leave(self):
        """The pointer isn't on the page: it stays where it is."""
        if self._tick:
            self.page.remove_tick_callback(self._tick)
            self._tick = 0
        if self._at is not None:
            self._at = None
            self._moved(None, None)

    def pointer(self, x, y):
        """The drag is at x, y of the page."""
        if not self.active:
            return                  # something else is dragged, e.g. a file
        self._at = (x, y)
        self._moved(x, y)
        if not self._tick and speed(y, self.page.get_height()):
            self._last = None
            self._tick = self.page.add_tick_callback(self._step)

    def _step(self, _page, clock):
        """Once per frame while in a zone, also when the pointer rests."""
        pace = speed(self._at[1], self.page.get_height())
        if not pace:
            self._tick = 0
            return GLib.SOURCE_REMOVE
        now = clock.get_frame_time() / GLib.USEC_PER_SEC
        if self._last is not None:
            place = self.page.get_vadjustment()     # keeps to its ends itself
            place.set_value(place.get_value()
                            + pace * min(now - self._last, LONGEST_STEP))
            self._moved(*self._at)
        self._last = now
        return GLib.SOURCE_CONTINUE
