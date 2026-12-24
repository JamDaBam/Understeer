"""Live input on the Tuning view: steering angle and pedal axes."""
from gi.repository import GLib, Gtk, Pango

from .. import config
from ..i18n import _
from ..inputs import AXIS_ROLES
from . import layout
from .live import WheelView

STRIP_PEDALS = 4        # pedals shown in the live strip


class LiveInputMixin:
    """Part of TunerWindow: the live strip above the tabs and the pedal
    axes on the pedals tab. Uses self.inputs (an InputMonitor)."""

    def _build_live_strip(self):
        """Steering angle and pedals, always in view above the tabs."""
        self.live_strip = strip = Gtk.Box(spacing=18,
                                          css_classes=["card", "tile"])
        steering = Gtk.Box(spacing=18, hexpand=True)
        self.wheel_view = WheelView("understeer-steering-symbolic")
        steering.append(self.wheel_view)
        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                       hexpand=True, valign=Gtk.Align.CENTER)
        caption = Gtk.Label(label=_("Current Angle"), xalign=0)
        caption.add_css_class("dim-label")
        self.steer_label = Gtk.Label(xalign=0)
        self.steer_label.add_css_class("live-value")
        self.steer_adj = Gtk.Adjustment(lower=-1, upper=1)
        scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL,
                          adjustment=self.steer_adj)
        scale.set_draw_value(False)
        scale.set_has_origin(False)
        scale.add_mark(0, Gtk.PositionType.BOTTOM, None)
        scale.set_can_target(False)     # display only
        scale.set_focusable(False)
        self.steer_status = Gtk.Label(xalign=0, wrap=True)
        self.steer_status.add_css_class("dim-label")
        for w in (caption, self.steer_label, scale, self.steer_status):
            info.append(w)
        steering.append(info)
        strip.append(steering)

        self.live_divider = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        strip.append(self.live_divider)
        self.strip_pedals = Gtk.Box(spacing=18, homogeneous=True, hexpand=True,
                                    valign=Gtk.Align.CENTER)
        strip.append(self.strip_pedals)
        self.strip_widgets = {}
        return strip

    def _build_live_pedals(self, column):
        reset = Gtk.Button(label=_("Reset Max"))
        reset.add_css_class("flat")
        reset.connect("clicked", lambda b: self._reset_peaks())
        layout.section(column, _("Pedal Axes"),
                      _("Press a pedal to see which bar moves and choose "
                        "what it is. Max shows the highest value since the "
                        "last reset."), suffix=reset)
        tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                       css_classes=["card", "tile"])
        self.axes_empty = Gtk.Label(xalign=0, wrap=True)
        self.axes_flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE,
                                     homogeneous=True, min_children_per_line=2,
                                     max_children_per_line=8,
                                     column_spacing=18, row_spacing=18)
        self.hidden_box = Gtk.Box(spacing=12)
        self.hidden_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.hidden_switch.connect("notify::active", lambda sw, _p:
                                   self._toggle_hidden(sw.get_active()))
        self.hidden_label = Gtk.Label(xalign=0)
        self.hidden_box.append(self.hidden_switch)
        self.hidden_box.append(self.hidden_label)
        for w in (self.axes_empty, self.axes_flow, self.hidden_box):
            tile.append(w)
        column.append(tile)

    def _start_inputs(self):
        if getattr(self, "_in_background", False):
            return          # nobody sees the live display; show_again() starts it
        self.inputs.start()
        self._rebuild_axes_list()
        if self.axis_diagnostics:
            self.axis_diagnostics.rebuild()
        if self.button_diagnostics:
            self.button_diagnostics.rebuild()
        self._update_inputs()
        self._update_permission_row()

    def _input_problem(self):
        if self.inputs.denied:
            return _("No read access to the input device. The Permissions "
                     "row in the preferences tells what is missing.")
        return _("No Fanatec input device found.")

    def _rebuild_axes_list(self):
        self.axes_flow.remove_all()
        self.axis_widgets = {}
        steering = self.inputs.steering_axis()
        axes = [a for a in self.inputs.axes.values() if a is not steering]
        self.axes_empty.set_label(self._input_problem())
        self.axes_empty.set_visible(not axes)
        self.axes_flow.set_visible(bool(axes))
        self.hidden_box.set_visible(False)
        if not axes:
            self._rebuild_strip_pedals(axes)
            return

        # Hiding is not a role: the eye hides an axis, the list holds the
        # roles only; a hidden axis keeps its role (roles_before_hidden).
        choices = [(k, l) for k, l in AXIS_ROLES if k != "hidden"]
        role_keys = [k for k, _l in choices]
        hidden = 0
        for axis in axes:
            is_hidden = self.axis_roles.get(axis.key) == "hidden"
            if is_hidden:
                hidden += 1
                if not self.show_hidden_axes:
                    continue
            role = self._axis_role(axis.key)
            label = dict(AXIS_ROLES).get(role) if role else None
            pedal = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            pedal.add_css_class("pedal")
            if is_hidden:
                pedal.add_css_class("dim-label")
            name = Gtk.Label(label=_(label) if label else
                             _("Axis {name}").format(name=axis.name))
            name.add_css_class("heading")
            eye = Gtk.Button(icon_name="view-reveal-symbolic" if is_hidden
                             else "view-conceal-symbolic",
                             valign=Gtk.Align.CENTER,
                             css_classes=["flat", "circular"])
            eye.set_tooltip_text(_("Show this axis again") if is_hidden
                                 else _("Hide this axis"))
            eye.connect("clicked", lambda b, k=axis.key, h=is_hidden:
                        self._set_axis_hidden(k, not h))
            head = Gtk.CenterBox(center_widget=name, end_widget=eye)
            bar = layout.level_bar(orientation=Gtk.Orientation.VERTICAL,
                             inverted=True, halign=Gtk.Align.CENTER)
            value = Gtk.Label()
            value.add_css_class("pedal-value")
            peak = Gtk.Label()
            peak.add_css_class("dim-label")
            choose = Gtk.DropDown.new_from_strings(
                [_(l) for _k, l in choices])
            choose.set_selected(role_keys.index(role) if role in role_keys else 0)
            choose.set_tooltip_text(_("What this axis is"))
            choose.connect("notify::selected", lambda d, _p, k=axis.key:
                           self._choose_axis_role(k, role_keys[d.get_selected()]))
            source = Gtk.Label(label=f"{axis.device} · {axis.name}")
            source.set_ellipsize(Pango.EllipsizeMode.END)
            source.add_css_class("tile-id")
            for w in (head, bar, value, peak, choose, source):
                pedal.append(w)
            self.axes_flow.append(pedal)
            self.axis_widgets[axis.key] = (bar, value, peak)

        if hidden:
            self.hidden_label.set_label(
                _("Show hidden axes ({n})").format(n=hidden))
            self.hidden_box.set_visible(True)
        self._rebuild_strip_pedals(axes)
        self._update_inputs()

    def _rebuild_strip_pedals(self, axes):
        """The pedals in the live strip: assigned ones in the order of
        AXIS_ROLES, else the axes not hidden, at most STRIP_PEDALS."""
        while (child := self.strip_pedals.get_first_child()) is not None:
            self.strip_pedals.remove(child)
        self.strip_widgets = {}
        order = [k for k, _l in AXIS_ROLES if k and k != "hidden"]
        roles = {a.key: self.axis_roles.get(a.key, "") for a in axes}
        shown = sorted((a for a in axes if roles[a.key] in order),
                       key=lambda a: order.index(roles[a.key]))
        if not shown:
            shown = [a for a in axes if roles[a.key] != "hidden"]
        if not shown:
            label = Gtk.Label(label=_("No pedals found"), xalign=0)
            label.add_css_class("dim-label")
            self.strip_pedals.append(label)
            return
        for axis in shown[:STRIP_PEDALS]:
            role = roles[axis.key]
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            name = Gtk.Label(xalign=0, label=_(dict(AXIS_ROLES)[role]) if role
                             else _("Axis {name}").format(name=axis.name))
            # All as wide as the longest: four of them didn't fit next to
            # the steering in a window of medium width
            name.set_ellipsize(Pango.EllipsizeMode.END)
            name.set_width_chars(5)
            box.set_tooltip_text(name.get_label())
            name.add_css_class("dim-label")
            bar = layout.level_bar(css_classes=["strip-bar"])
            value = Gtk.Label(xalign=0)
            value.add_css_class("strip-value")
            for w in (name, bar, value):
                box.append(w)
            self.strip_pedals.append(box)
            self.strip_widgets[axis.key] = (bar, value)

    def _axes_can_save(self):
        """Whether axes.json can be saved now, checked before a role
        changes; if not, told (_axes_not_saved())."""
        if config.axis_roles_writable(self.axes_loaded):
            return True
        self._axes_not_saved()
        return False

    def _axes_before(self):
        """The roles as they are, to go back to if saving fails."""
        return dict(self.axis_roles), dict(self.roles_before_hidden)

    def _axes_not_saved(self, before=None):
        """axes.json wasn't written. Read again when it was read while it
        couldn't be used or was missing and is otherwise now (repaired,
        removed or made meanwhile): the roles are read again from it, the
        only way to go on (the change isn't made again). Not when it is as
        it was read (e.g. still missing, writing failed): then, as else,
        they go back to before, if given. A file that can't be used now is
        held as such: once repaired, the roles are read again before any
        change is saved. Shown again and told."""
        roles, hidden, state = config.read_axis_roles()
        reread = self.axes_loaded != config.OK \
            and state not in (config.UNUSABLE, self.axes_loaded)
        if reread:
            self.axis_roles, self.roles_before_hidden = roles, hidden
            self.axes_loaded = state
        else:
            if before is not None:
                self.axis_roles, self.roles_before_hidden = before
            if state == config.UNUSABLE:
                self.axes_loaded = config.UNUSABLE
        self._show_axis_roles()
        file_name = config.AXES_FILE.name
        self._notify((_("Not saved: {file} changed meanwhile and was read again. "
                        "Please make the change again.") if reread else
                      _("Not saved: {file} couldn't be written.")).format(
                          file=file_name))

    def _set_axis_role(self, key, role):
        """Give the axis a role; hiding it keeps its role for showing it
        again (_show_axis_again). Not if axes.json can't be saved, as far
        as that is known before."""
        if not self._axes_can_save():
            return
        before = self._axes_before()
        old = self.axis_roles.get(key, "")
        if role == "hidden":
            if old and old != "hidden":
                self.roles_before_hidden[key] = old
        else:
            self.roles_before_hidden.pop(key, None)
        if role:
            self.axis_roles[key] = role
        else:
            self.axis_roles.pop(key, None)
        self._axis_roles_changed(before)

    def _axis_roles_changed(self, before):
        """Save the roles (changed from before) and show them on the pedals
        tab and in the axis diagnostics; if not saved, see
        _axes_not_saved()."""
        if config.save_axis_roles(self.axis_roles, self.roles_before_hidden,
                                  self.axes_loaded):
            self.axes_loaded = config.OK
            self._show_axis_roles()
        else:
            self._axes_not_saved(before)

    def _show_axis_roles(self):
        """Show the roles on the pedals tab and in the axis diagnostics,
        after the signal of the list or button has finished."""
        GLib.idle_add(lambda: self._rebuild_axes_list() and False)
        if self.axis_diagnostics:       # it shows the roles as names
            GLib.idle_add(lambda: self.axis_diagnostics and
                          self.axis_diagnostics.rebuild() and False)

    def _show_axis_again(self, key):
        """A hidden axis shown again, with the role it had before."""
        self._set_axis_role(key, self.roles_before_hidden.get(key, ""))

    def _axis_role(self, key):
        """The role of the axis, also while it is hidden; "" if none."""
        role = self.axis_roles.get(key, "")
        if role == "hidden":
            return self.roles_before_hidden.get(key, "")
        return role

    def _set_axis_hidden(self, key, hide):
        """The eye on the pedals tab and in the axis diagnostics."""
        if hide:
            self._set_axis_role(key, "hidden")
        else:
            self._show_axis_again(key)

    def _choose_axis_role(self, key, role):
        """A role chosen in the list; a hidden axis stays hidden."""
        if self.axis_roles.get(key) != "hidden":
            self._set_axis_role(key, role)
            return
        if not self._axes_can_save():
            return
        before = self._axes_before()
        if role:
            self.roles_before_hidden[key] = role
        else:
            self.roles_before_hidden.pop(key, None)
        self._axis_roles_changed(before)

    def _toggle_hidden(self, show):
        if show != self.show_hidden_axes:
            self.show_hidden_axes = show
            GLib.idle_add(lambda: self._rebuild_axes_list() and False)

    def _reset_peaks(self):
        for axis in self.inputs.axes.values():
            axis.peak = axis.fraction()
        self._update_inputs()

    def _on_input_gone(self):
        """Pedals (or the wheelbase) unplugged: their bars go."""
        GLib.idle_add(lambda: self._rebuild_axes_list() and False)
        if self.axis_diagnostics:
            GLib.idle_add(lambda: self.axis_diagnostics and
                          self.axis_diagnostics.rebuild() and False)
        if self.button_diagnostics:
            GLib.idle_add(lambda: self.button_diagnostics and
                          self.button_diagnostics.rebuild() and False)

    def _on_input(self):
        # Wheels report up to 1000 updates per second; redraw at ~30 fps.
        if not self._input_timer:
            self._input_timer = GLib.timeout_add(33, self._update_inputs)

    def _update_inputs(self):
        self._input_timer = 0
        axis = self.inputs.steering_axis()
        if axis:
            c = axis.centered()
            self.steer_adj.set_value(c)
            # The full axis range covers the configured steering angle.
            sen = self.rows["SEN"].get() if "SEN" in self.rows else 0
            v, unit = (round(c * sen / 2), "°") if sen > 0 else (round(c * 100), " %")
            self.steer_label.set_label(f"{v:+d}{unit}" if v else f"0{unit}")
            self.steer_status.set_label(_("Turn the wheel to see the angle"))
            self.wheel_view.set_angle(c * (sen / 2 if sen > 0 else 450))
        else:
            self.steer_label.set_label("—")
            self.steer_status.set_label(self._input_problem())
            self.wheel_view.set_angle(0)
        for key, (bar, value, peak) in self.axis_widgets.items():
            a = self.inputs.axes.get(key)
            if a:
                f = a.fraction()
                bar.set_value(f)
                value.set_label(f"{f * 100:.0f} %")
                peak.set_label(_("Max {n} %").format(n=f"{a.peak * 100:.0f}"))
        for key, (bar, value) in self.strip_widgets.items():
            a = self.inputs.axes.get(key)
            if a:
                bar.set_value(a.fraction())
                value.set_label(f"{a.fraction() * 100:.0f} %")
        # The diagnostics show the inputs read here (no second reader of
        # the input devices); only the tab on screen is drawn.
        diagnostics = self.diagnostics_page
        if diagnostics and diagnostics.shown("axes"):
            self.axis_diagnostics.update()
        if diagnostics and diagnostics.shown("buttons"):
            self.button_diagnostics.update()
        return GLib.SOURCE_REMOVE
