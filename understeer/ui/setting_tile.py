"""One tile per setting: icon, name, large value and the control below."""
from gi.repository import Gdk, Gtk, Pango

from ..i18n import _
from ..settings import format_value, slider_position
from .handlers import weakly
from .layout import margins

# What is known of the value of a setting on the wheelbase (set_state())
NOT_PROVIDED = "not provided"   # (1) the driver doesn't provide it there
UNOBSERVED = "unobserved"       # (2) it couldn't be read reliably
OBSERVED = "observed"           # (3) read as a valid value
# Why a value is UNOBSERVED (for the log and the tile)
MISSING_UNCONFIRMED = "missing-unconfirmed"     # no file, not known why
CONTEXT_UNCONFIRMED = "context-unconfirmed"     # read from an unbound context
NO_PERMISSION = "no permission"
READ_ERROR = "read error"
INVALID_VALUE = "invalid value"
DRIVER_NOT_READY = "driver not ready"   # its slot not reported yet (E4)
NOT_READ_BACK = "not read back"     # written, then not read back (D1)


BUTTONS = (Gdk.ModifierType.BUTTON1_MASK | Gdk.ModifierType.BUTTON2_MASK
           | Gdk.ModifierType.BUTTON3_MASK)


def usable(state, cause=None):
    """Whether a tile of a value in state (and cause) can be used: read
    as a valid value, or written and not read back after it (D1)."""
    return state == OBSERVED or (state == UNOBSERVED and cause == NOT_READ_BACK)


class SettingTile:
    """Wraps the widgets of one setting and exposes get/set of its value.

    `card` is the tile widget. `row` is its part with the value and the
    controls: its sensitivity tells whether the tile can be used, which
    depends on observation and the current tuning context. The head (name,
    undo, info) stays outside it, so that the information about a setting
    can be opened also while it can't be changed.

    on_state, if set, is called whenever the value shown, the baseline or
    whether it can be used may have changed.
    """

    def __init__(self, setting, on_change):
        self.setting = setting
        self.on_change = on_change
        self.baseline = None
        self.state, self.cause = OBSERVED, None     # see set_state()
        self._tuning_editable = True
        self.note = None            # (text, tip), see set_note()
        self.held = False           # the slider is held with the pointer
        self._silent = False
        self.on_state = None
        # Auto (value 0 of a setting with "auto") is no place on the
        # slider: the slider then sits at its end and the value says Auto.
        # Hardware without Auto takes its largest value instead.
        self._auto = False
        self.has_auto = bool(setting.get("auto"))
        self._placing = False       # set() moves the slider, not the user
        kind = setting.get("kind", "slider")

        tile = self.card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                                   spacing=6, css_classes=["card", "tile"])
        tile.set_tooltip_text(_(setting["desc"]))
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        # Icon, name, undo and info
        head = Gtk.Box(spacing=10)
        icon = Gtk.Image.new_from_icon_name(setting.get("icon", "emblem-system-symbolic"))
        icon.add_css_class("tile-icon")
        icon.set_valign(Gtk.Align.START)
        title = Gtk.Label(label=_(setting["label"]), xalign=0, wrap=True,
                          hexpand=True)
        title.add_css_class("tile-title")
        # Small natural widths, so the tile width from the stylesheet
        # decides how many tiles fit next to each other.
        title.set_max_width_chars(8)

        self.revert_btn = Gtk.Button(icon_name="edit-undo-symbolic")
        self.revert_btn.set_tooltip_text(_("Undo changes to this setting"))
        self.revert_btn.set_valign(Gtk.Align.START)
        self.revert_btn.add_css_class("flat")
        self.revert_btn.add_css_class("circular")
        self.revert_btn.connect("clicked", weakly(self, lambda self, b: self.revert()))

        info = self.info_btn = Gtk.MenuButton(icon_name="help-about-symbolic")
        info.set_valign(Gtk.Align.START)
        info.add_css_class("flat")
        info.add_css_class("circular")
        info.set_tooltip_text(_("About this setting"))
        info.update_property([Gtk.AccessibleProperty.LABEL,
                              Gtk.AccessibleProperty.DESCRIPTION],
                             [_("About this setting"), _(setting["label"])])
        pop_label = margins(Gtk.Label(label=_(setting["desc"]), wrap=True,
                                      max_width_chars=40), 8)
        popover = Gtk.Popover()
        popover.set_child(pop_label)
        info.set_popover(popover)
        for w in (icon, title, self.revert_btn, info):
            head.append(w)
        tile.append(head)
        self.head = head

        # Large value with the sysfs name next to it
        value_line = Gtk.Box(spacing=8)
        self.value_label = Gtk.Label(xalign=0, hexpand=True)
        self.value_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.value_label.add_css_class("tile-value")
        self.value_label.set_max_width_chars(4)
        self.id_label = Gtk.Label(label=setting["id"], xalign=1)
        self.id_label.set_valign(Gtk.Align.END)
        self.id_label.set_margin_bottom(6)
        self.id_label.add_css_class("tile-id")
        value_line.append(self.value_label)
        value_line.append(self.id_label)
        body.append(value_line)
        self.value_line = value_line
        self.compact = self.narrow = False

        # Control
        if kind == "choice":
            self.values = [v for v, _l in setting["choices"]]
            labels = [_(label) for _v, label in setting["choices"]]
            if len(labels) == 2:
                control = Gtk.Box(homogeneous=True)
                control.add_css_class("linked")
                self.toggles = []
                for label in labels:
                    b = Gtk.ToggleButton(label=label)
                    if self.toggles:
                        b.set_group(self.toggles[0])
                    control.append(b)
                    self.toggles.append(b)
                self.toggles[0].set_active(True)
                for b in self.toggles:
                    b.connect("toggled", weakly(
                        self, lambda self, b: b.get_active() and self._changed()))
            else:
                self.combo = Gtk.DropDown.new_from_strings(labels)
                self.combo.connect("notify::selected", weakly(
                    self, lambda self, *a: self._changed()))
                control = self.combo
        else:
            lo, hi, step = setting["lo"], setting["hi"], setting.get("step", 1)
            self.adj = Gtk.Adjustment(value=max(lo, 0), lower=lo, upper=hi,
                                      step_increment=step,
                                      page_increment=max(10, 5 * step))
            control = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL,
                                adjustment=self.adj, hexpand=True)
            control.set_draw_value(False)
            pointer = Gtk.EventControllerLegacy()
            pointer.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            pointer.connect("event", weakly(self, SettingTile._pointer))
            control.add_controller(pointer)
            control.connect("unmap", weakly(
                self, lambda self, c: setattr(self, "held", False)))
            if step > 1:
                control.connect("change-value", weakly(self, SettingTile._snap))
            if lo < 0 < hi:
                # No fill from the left: 0 ("off") sits in the middle.
                control.set_has_origin(False)
                control.add_mark(0, Gtk.PositionType.BOTTOM, None)
            self.adj.connect("value-changed", weakly(
                self, lambda self, *a: self._slid()))
        body.append(control)
        tile.append(body)

        self.row = body
        self._update_label()

    def set_compact(self, compact):
        """Compact: the value moves up next to the name and the info button
        and the sysfs name are left out (the tooltip still explains the
        setting), so the tile is two rows shorter."""
        if compact == self.compact:
            return
        self.compact = compact
        self.value_label.unparent()
        if compact:
            self.value_label.set_hexpand(False)
            self.value_label.set_valign(Gtk.Align.CENTER)
            self.head.append(self.value_label)
        else:
            self.value_label.set_hexpand(True)
            self.value_label.set_valign(Gtk.Align.FILL)
            self.value_line.prepend(self.value_label)
        self.head.set_spacing(6 if compact else 10)
        self.info_btn.set_visible(not compact)
        self._update_ellipsize()
        self._update_id_line()
        self._update_label()

    def set_narrow(self, narrow):
        """In a narrow window a long choice may be cut next to the name in
        a compact tile: the list below shows it whole. A number never is."""
        self.narrow = narrow
        self._update_ellipsize()

    def _update_ellipsize(self):
        cut = not self.compact or (self.narrow and hasattr(self, "combo"))
        self.value_label.set_ellipsize(Pango.EllipsizeMode.END if cut
                                       else Pango.EllipsizeMode.NONE)

    def _update_id_line(self):
        # In compact tiles only a value that can't be used or wasn't taken
        # is told there.
        self.value_line.set_visible(not self.compact or self.note is not None
                                    or not self.row.get_sensitive())

    def add_extra(self, widget):
        """Add a widget below the control, e.g. quick select buttons."""
        self.row.append(widget)

    # -- value access ------------------------------------------------------
    def get(self):
        if hasattr(self, "toggles"):
            for value, b in zip(self.values, self.toggles):
                if b.get_active():
                    return value
            return self.values[0]
        if hasattr(self, "combo"):
            return self.values[self.combo.get_selected()]
        if self._auto:
            return 0
        return int(round(self.adj.get_value()))

    def set(self, value, silent=True):
        """Show value; a slider takes the nearest value it has. Unless
        silent, on_change() follows if the value changed."""
        if not silent and not self.row.is_sensitive():
            return
        before = self.get()
        self._silent = self._placing = True
        try:
            if hasattr(self, "toggles"):
                if value in self.values:
                    self.toggles[self.values.index(value)].set_active(True)
            elif hasattr(self, "combo"):
                if value in self.values:
                    self.combo.set_selected(self.values.index(value))
            else:
                auto, position = slider_position(self.setting, value,
                                                 self.adj.get_upper())
                self._auto = auto and self.has_auto
                self.adj.set_value(position)    # GTK keeps it in range
        finally:
            self._silent = self._placing = False
        self._update_label()
        if not silent and self.get() != before:
            self.on_change(self)

    def set_upper(self, hi, has_auto=True):
        """The largest value the hardware takes, e.g. the steering angle
        of the connected wheelbase, and whether it has Auto; a larger
        value shown is cut to it."""
        if not hasattr(self, "adj") or (hi == self.adj.get_upper()
                                        and has_auto == self.has_auto):
            return
        value = self.get()
        self.has_auto = has_auto
        self.adj.set_upper(hi)
        self.set(value)

    def set_baseline(self, value):
        self.baseline = value
        self._update_label()

    def revert(self):
        if (self.row.is_sensitive() and self.baseline is not None
                and self.baseline != self.get()):
            self.set(self.baseline, silent=False)

    @property
    def has_value(self):
        """Whether the tile shows a value that is a value of the wheelbase
        (read as valid, or written and not read back, D1), whether it may
        be edited now or not: unlike row.get_sensitive(), which is that and
        editable (set_tuning_editable())."""
        return usable(self.state, self.cause)

    def set_tuning_editable(self, editable):
        self._tuning_editable = editable
        self._set_sensitive(editable and usable(self.state, self.cause))

    def _set_sensitive(self, sensitive):
        """Whether the value and the controls can be used; the head stays."""
        self.row.set_sensitive(sensitive)
        if sensitive:
            self.card.remove_css_class("unusable")
        else:
            self.card.add_css_class("unusable")
        self._update_id_line()
        self._update_label()        # the undo button follows

    def set_state(self, state, cause=None):
        """What is known of the value of the setting (NOT_PROVIDED,
        UNOBSERVED with its cause, OBSERVED): the tile can be used as
        usable() tells and says why not; a value written and not read back
        (D1) can be used and says so. Shows nothing else, sets no value."""
        self.state, self.cause = state, cause
        self._set_sensitive(self._tuning_editable and usable(state, cause))
        if state == OBSERVED:
            text = None
        elif state == NOT_PROVIDED:
            text = _("Not provided by the driver")
        elif cause == NOT_READ_BACK:
            text = _("Not read back from the driver")
        else:
            text = _("Could not be read from the driver")
        tip = {DRIVER_NOT_READY: _("The driver has not reported its settings "
                                   "yet"),
               INVALID_VALUE: _("The driver reported an invalid tuning "
                                "value.")}.get(cause) if state == UNOBSERVED else None
        if text is None and self.note is not None:
            text, tip = self.note
        self.id_label.set_label(self.setting["id"] if text is None
                                else f"{text}  ·  {self.setting['id']}")
        self.id_label.set_tooltip_text(tip)

    def set_note(self, wanted=None, kept=None):
        """Tell that the wheelbase didn't take the value wanted and still
        has kept; without them, nothing (any more)."""
        note = None if wanted is None else (
            _("{value} not taken").format(value=self.format(wanted)),
            _("Your wheelbase did not take {value}. {kept} still applies.").format(
                value=self.format(wanted), kept=self.format(kept)))
        if note != self.note:
            self.note = note
            self.set_state(self.state, self.cause)

    def set_supported(self, supported):
        """Kept for callers of before: OBSERVED or NOT_PROVIDED."""
        self.set_state(OBSERVED if supported else NOT_PROVIDED)

    # -- internals ---------------------------------------------------------
    def _pointer(self, controller, _event):
        """Note whether the slider is held; the event goes on to it.
        PyGObject hands None on as the event of this signal."""
        event = controller.get_current_event()
        if event is None:
            return False
        kind = event.get_event_type()
        if kind in (Gdk.EventType.BUTTON_PRESS, Gdk.EventType.TOUCH_BEGIN):
            self.held = True
        elif kind in (Gdk.EventType.BUTTON_RELEASE, Gdk.EventType.TOUCH_END,
                      Gdk.EventType.TOUCH_CANCEL, Gdk.EventType.GRAB_BROKEN):
            self.held = False
        elif kind == Gdk.EventType.MOTION_NOTIFY and not (
                event.get_modifier_state() & BUTTONS):
            self.held = False           # let go without it being told
        return False

    def _snap(self, _scale, _scroll, value):
        """Moved by the user: only to the steps the wheelbase takes, so
        the value shown is the one it keeps."""
        step = self.setting["step"]
        lo, hi = self.adj.get_lower(), self.adj.get_upper()
        self.adj.set_value(min(max(step * round(value / step), lo), hi))
        return True

    def _slid(self):
        if not self._placing:
            self._auto = False          # moved by the user: a number again
        self._changed()

    def _changed(self):
        self._update_label()
        if not self._silent and self.row.is_sensitive():
            self.on_change(self)

    def format(self, v):
        """Human-readable value, e.g. "900°", "70 %", "Peak"."""
        return format_value(self.setting, v)

    def _update_label(self):
        self.value_label.set_label(self.format(self.get()))
        modified = self.baseline is not None and self.get() != self.baseline
        self.revert_btn.set_opacity(1 if modified else 0)
        self.revert_btn.set_sensitive(modified and self.row.get_sensitive())
        # Compact tiles have no room to keep for it.
        self.revert_btn.set_visible(modified or not self.compact)
        for widget in (self.card, self.row):
            if modified:
                widget.add_css_class("modified")
            else:
                widget.remove_css_class("modified")
        if self.on_state is not None:
            self.on_state()
