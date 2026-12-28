"""Building blocks of the pages, the same on all of them: a scrolling
column, section headings, grids of tiles and the dashed tiles that make
something new."""
import weakref

from gi.repository import Adw, Gdk, GLib, GObject, Gtk

from ..i18n import _
from .handlers import weakly, while_open

SIDES = ("top", "bottom", "start", "end")
# How wide the content of a page gets in a large window: more than a
# Full HD screen leaves free, so a maximized window there uses its width,
# but not the whole of a 4K screen, where lines would get hard to follow.
CONTENT_WIDTH = 1800


def margins(widget, size, sides=SIDES):
    """Give widget a margin of size on these sides; returns it."""
    for side in sides:
        getattr(widget, f"set_margin_{side}")(size)
    return widget


def content_clamp(child=None):
    """Centres child, at most CONTENT_WIDTH wide, the same on every page: all
    of the width up to there, not less and less of it on the way."""
    return Adw.Clamp(maximum_size=CONTENT_WIDTH,
                     tightening_threshold=CONTENT_WIDTH, child=child)


def dialog_header(dialog, action):
    """The header bar of a dialog that asks for something: Cancel, which
    closes it, and the button for action; returns (header bar, button)."""
    header = Adw.HeaderBar(show_start_title_buttons=False,
                           show_end_title_buttons=False)
    cancel = Gtk.Button(label=_("Cancel"))
    while_open(dialog, cancel, "clicked", lambda b: dialog.close())
    button = Gtk.Button(label=action)
    button.add_css_class("suggested-action")
    header.pack_start(cancel)
    header.pack_end(button)
    return header, button


def scroll_page():
    """Scrollable page with a centred column; returns (page, column)."""
    column = margins(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6), 12)
    clamp = content_clamp(column)
    page = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                              vexpand=True, child=clamp)
    return page, column


_ALL_COLUMNS = weakref.WeakSet()


class Columns:
    """The column width the tile grids of one page share, so their tiles
    line up and each grid has as many per row as the others.

    Gtk.FlowBox gives a row as many tiles as fit at the natural width of
    its widest tile, and that depends on its text: a grid with a long
    preset name got fewer, wider tiles than the one above, and asked for
    more height than it then used. Here every tile asks for the same
    width: the largest minimum width of all tiles of the page, which
    comes from the CSS (min-width) and from what can't shrink, such as
    the quick select of the steering angle.
    """

    def __init__(self):
        self.width = 0
        # Held here: a WeakSet loses grids nothing else in Python holds,
        # although GTK still shows them. Grids taken off the page are
        # dropped in _update().
        self._grids = []
        self._scheduled = False
        _ALL_COLUMNS.add(self)

    def add(self, grid):
        self._grids.append(grid)
        grid.connect("notify::root", Columns._moved)
        self.schedule()

    @staticmethod
    def _moved(grid, _pspec):
        """A grid no longer in a window isn't held here: its tiles hold
        these columns, so neither would ever be freed. Back in one, it
        counts again."""
        columns = grid.columns
        if grid.get_root() is None:
            columns._grids = [g for g in columns._grids if g is not grid]
        elif grid not in columns._grids:
            columns._grids.append(grid)
            columns.schedule()

    def clear(self):
        """Forget all grids, when the page takes all of them off to build
        new ones: one never put on the page would otherwise stay here (see
        _update()). The width stays until the new tiles are measured; an
        update already waiting just sees the grids added since."""
        self._grids = []

    def schedule(self):
        """Measure again once the main loop is idle, e.g. after tiles were
        added or the layout changed."""
        if not self._scheduled:
            self._scheduled = True
            GLib.idle_add(self._update)

    def _update(self):
        self._scheduled = False
        kept = []
        for grid in self._grids:
            if grid.get_parent() is not None:
                grid.placed = True
            elif getattr(grid, "placed", False):
                continue                # was on the page, is gone now
            kept.append(grid)
        self._grids = kept
        places = [place for grid in kept if grid.get_parent()
                  for place in _children(grid)]
        width = max((tile.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
                     for place in places
                     if (tile := place.get_child()) is not None
                     and tile.get_visible()), default=0)
        if width != self.width:
            self.width = width
            for place in places:
                place.queue_resize()
        return GLib.SOURCE_REMOVE


def update_columns():
    """Measure every page's tiles again, e.g. after switching between the
    full and the compact layout, whose tiles have other minimum widths."""
    for columns in list(_ALL_COLUMNS):
        columns.schedule()


def columns():
    """A Columns for the tile grids of one page."""
    return Columns()


def _children(grid):
    child = grid.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.FlowBoxChild):
            yield child
        child = child.get_next_sibling()


class _ColumnLayout(Gtk.LayoutManager):
    """The place of a tile in a TileGrid: as wide as the shared columns
    naturally, not as its text would like; at least its minimum width."""

    def __init__(self, columns):
        super().__init__()
        self.columns = columns
        self._minimum = None

    def do_measure(self, widget, orientation, for_size):
        tile = widget.get_first_child()
        if tile is None or not tile.get_visible():
            return 0, 0, -1, -1
        minimum, natural, _mb, _nb = tile.measure(orientation, for_size)
        if orientation == Gtk.Orientation.HORIZONTAL:
            if minimum != self._minimum:
                # A new tile, or the layout or theme changed: the shared
                # width is measured again once the CSS applies
                self._minimum = minimum
                self.columns.schedule()
            natural = max(minimum, self.columns.width)
        return minimum, natural, -1, -1

    def do_allocate(self, widget, width, height, baseline):
        tile = widget.get_first_child()
        if tile is not None:
            tile.allocate(width, height, baseline, None)


class TileGrid(Gtk.FlowBox):
    """A grid of tiles that wraps to the window width; see Columns."""
    __gtype_name__ = "UndersteerTileGrid"

    def __init__(self, columns=None, **props):
        super().__init__(**props)
        self.columns = columns or Columns()
        self.columns.add(self)

    def append(self, tile):
        place = Gtk.FlowBoxChild()
        place.set_layout_manager(_ColumnLayout(self.columns))
        place.set_child(tile)
        super().append(place)
        self.columns.schedule()


def tile_grid(min_per_line=1, max_per_line=5, columns=None):
    """Grid of tiles that wraps to the window width. Grids of one page
    share columns (see Columns), so their tiles line up."""
    # vexpand set to False: tiles stretch a line inside them (vexpand)
    # to keep their buttons at the bottom, which would otherwise make the
    # grid take the free height of a page that is shorter than the window,
    # with empty space below the first grid
    return TileGrid(columns, selection_mode=Gtk.SelectionMode.NONE,
                    homogeneous=True, min_children_per_line=min_per_line,
                    max_children_per_line=max_per_line, column_spacing=12,
                    row_spacing=12, valign=Gtk.Align.START, vexpand=False)


def _place(child, x, y, width, height):
    place = Gdk.Rectangle()
    place.x, place.y, place.width, place.height = x, y, width, height
    child.size_allocate(place, -1)


def _shown(widget):
    child = widget.get_first_child()
    while child is not None:
        if child.should_layout():
            yield child
        child = child.get_next_sibling()


class _FlowLayout(Gtk.LayoutManager):
    """Widgets next to each other, each as wide as it would like to be, in
    as many lines as the width needs (Adw.WrapBox needs Libadwaita 1.7)."""

    def __init__(self, spacing):
        super().__init__()
        self.spacing = spacing

    def do_get_request_mode(self, widget):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def _lines(self, widget, width):
        """[(height, [(child, width)])] for this width, -1: a single line."""
        lines, used = [], 0
        for child in _shown(widget):
            minimum, size = child.measure(Gtk.Orientation.HORIZONTAL, -1)[:2]
            if width >= 0:
                size = max(minimum, min(size, width))
            if lines and (width < 0 or used + self.spacing + size <= width):
                lines[-1].append((child, size))
                used += self.spacing + size
            else:
                lines.append([(child, size)])
                used = size
        return [(max(c.measure(Gtk.Orientation.VERTICAL, w)[1] for c, w in line),
                 line) for line in lines]

    def do_measure(self, widget, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            sizes = [c.measure(orientation, -1)[:2] for c in _shown(widget)]
            return (max((s[0] for s in sizes), default=0),
                    sum(s[1] for s in sizes)
                    + self.spacing * max(0, len(sizes) - 1), -1, -1)
        lines = self._lines(widget, for_size)
        height = (sum(h for h, _line in lines)
                  + self.spacing * max(0, len(lines) - 1))
        return height, height, -1, -1

    def do_allocate(self, widget, width, _height, _baseline):
        y = 0
        for height, line in self._lines(widget, width):
            x = 0
            for child, size in line:
                _place(child, x, y, size, height)
                x += size + self.spacing
            y += height + self.spacing


class _HeadLayout(Gtk.LayoutManager):
    """A text and what belongs at its end: side by side if there is room
    for both, else the second below the text."""
    TEXT = 260      # room a long text needs next to it before that

    def __init__(self, spacing, line_spacing):
        super().__init__()
        self.spacing = spacing
        self.line_spacing = line_spacing

    def do_get_request_mode(self, widget):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def _beside(self, text, suffix, width):
        """How wide suffix is next to text, None: it goes below."""
        minimum, natural = text.measure(Gtk.Orientation.HORIZONTAL, -1)[:2]
        size = suffix.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        room = max(minimum, min(natural, self.TEXT)) + self.spacing + size
        return size if width < 0 or room <= width else None

    def do_measure(self, widget, orientation, for_size):
        text, suffix = _shown(widget)
        if orientation == Gtk.Orientation.HORIZONTAL:
            one, two = (c.measure(orientation, -1) for c in (text, suffix))
            return max(one[0], two[0]), one[1] + self.spacing + two[1], -1, -1
        size = self._beside(text, suffix, for_size)
        if size is not None:
            rest = -1 if for_size < 0 else for_size - self.spacing - size
            height = max(text.measure(orientation, rest)[1],
                         suffix.measure(orientation, size)[1])
        else:
            height = (text.measure(orientation, for_size)[1] + self.line_spacing
                      + suffix.measure(orientation, for_size)[1])
        return height, height, -1, -1

    def do_allocate(self, widget, width, height, _baseline):
        text, suffix = _shown(widget)
        size = self._beside(text, suffix, width)
        if size is not None:
            _place(text, 0, 0, width - self.spacing - size, height)
            _place(suffix, width - size, 0, size, height)
            return
        above = text.measure(Gtk.Orientation.VERTICAL, width)[1]
        below = above + self.line_spacing
        _place(text, 0, 0, width, above)
        _place(suffix, 0, below, width, height - below)


def flow_row(spacing=6):
    """A box whose widgets wrap to more lines in a narrow window."""
    row = Gtk.Box()
    row.set_layout_manager(_FlowLayout(spacing))
    return row


def _head(text, suffix):
    head = Gtk.Box()
    head.set_layout_manager(_HeadLayout(12, 6))
    head.append(text)
    head.append(suffix)
    return head


def section(column, title, description=None, suffix=None):
    """A section heading in column, with a line about it and a widget at
    its end (e.g. buttons), below it where there is no room."""
    label = Gtk.Label(label=title, xalign=0, hexpand=True, wrap=True,
                      natural_wrap_mode=Gtk.NaturalWrapMode.NONE)
    label.add_css_class("section-title")
    if suffix is not None:
        suffix.set_valign(Gtk.Align.END)
        column.append(_head(label, suffix))
    else:
        column.append(label)
    if description:
        section_text(column, description)


def section_text(column, text):
    """The line about a section, below its heading."""
    desc = Gtk.Label(label=text, xalign=0, wrap=True)
    desc.add_css_class("dim-label")
    desc.set_margin_start(6)
    desc.set_margin_bottom(6)
    column.append(desc)


def wrap_heading(label):
    """Let a centred label take more lines, but only where there is no room
    for it in one. Returns it."""
    label.set_wrap(True)
    label.set_natural_wrap_mode(Gtk.NaturalWrapMode.NONE)
    label.set_justify(Gtk.Justification.CENTER)
    return label


def tab_row(stack, tabs):
    """A row of tab buttons above stack, as above the settings of the
    Tuning view. tabs: [(key, title, page)]; the first is shown. Returns
    the row (more widgets can be appended at its end)."""
    row = Gtk.Box(spacing=2, css_classes=["tab-row"])
    buttons = {}
    for key, title, page in tabs:
        button = Gtk.ToggleButton(label=title, css_classes=["flat", "tab"])
        # Long names take two lines where they don't fit next to each other
        wrap_heading(button.get_child())
        if buttons:
            button.set_group(next(iter(buttons.values())))
        button.connect("toggled", weakly(stack, lambda stack, b, k=key:
                       b.get_active() and stack.set_visible_child_name(k)))
        buttons[key] = button
        row.append(button)
        stack.add_named(page, key)
    buttons[tabs[0][0]].set_active(True)
    stack.connect("notify::visible-child-name", lambda s, _p:
                  buttons[s.get_visible_child_name()].set_active(True))
    return row


def page_head(column, intro, buttons=()):
    """The line about a page, with its buttons at the end, below it where
    there is no room."""
    label = Gtk.Label(label=intro, xalign=0, wrap=True, hexpand=True)
    label.add_css_class("dim-label")
    if not buttons:
        column.append(label)
        return
    row = flow_row(12)
    row.set_valign(Gtk.Align.START)
    for button in buttons:
        row.append(button)
    column.append(_head(label, row))


def level_bar(**props):
    """A bar for a value 0..1, in the accent colour all the way (GTK
    colours a full bar differently)."""
    bar = Gtk.LevelBar(min_value=0, max_value=1, **props)
    for offset in (Gtk.LEVEL_BAR_OFFSET_LOW, Gtk.LEVEL_BAR_OFFSET_HIGH,
                   Gtk.LEVEL_BAR_OFFSET_FULL):
        bar.remove_offset_value(offset)
    return bar


def dashed_tile(icon, title, hint=None, action=None, clicked=None):
    """A dashed tile that makes something new: action is the name of the
    action it starts, or clicked() is called."""
    button = Gtk.Button(action_name=action,
                        css_classes=["card", "tile", "new-preset"])
    if clicked:
        button.connect("clicked", lambda b: clicked())
    inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                    valign=Gtk.Align.CENTER)
    image = Gtk.Image.new_from_icon_name(icon)
    image.set_pixel_size(32)
    image.add_css_class("tile-icon")
    image.set_halign(Gtk.Align.CENTER)
    inner.append(image)
    inner.append(wrap_heading(Gtk.Label(label=title, css_classes=["heading"])))
    if hint:
        label = Gtk.Label(label=hint, wrap=True, max_width_chars=30,
                          justify=Gtk.Justification.CENTER)
        label.add_css_class("dim-label")
        inner.append(label)
    button.set_child(inner)
    return button


class SwitchRow(Adw.ActionRow):
    """A row with a switch at its end that only the switch turns on and
    off, not a click elsewhere on the row (Adw.SwitchRow toggles on any
    click). Used like Adw.SwitchRow: active, get_active(), set_active()."""
    __gtype_name__ = "UndersteerSwitchRow"

    active = GObject.Property(type=bool, default=False)

    def __init__(self, **props):
        active = props.pop("active", False)
        super().__init__(**props)
        self.switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.bind_property("active", self.switch, "active",
                           GObject.BindingFlags.BIDIRECTIONAL
                           | GObject.BindingFlags.SYNC_CREATE)
        self.add_suffix(self.switch)
        # The switch tells screen readers what it is for
        targets = Gtk.AccessibleList.new_from_list([self])
        self.switch.update_relation([Gtk.AccessibleRelation.LABELLED_BY], [targets])
        self.active = active

    def get_active(self):
        return self.active

    def set_active(self, active):
        self.active = bool(active)
