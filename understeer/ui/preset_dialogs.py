"""Two dialogs for saved presets, opened from the ⋮ menu of a preset: the
user's note on it, and comparing it with another one. Neither reads or
writes the wheelbase, nor changes what any preset sets."""
import logging
import pathlib

from gi.repository import Adw, GLib, Gtk, Pango

from .. import config
from ..i18n import _
from ..settings import SETTINGS_BY_ID, TABS, compare, format_value
from .names import full_name_tip, label_factory, short

log = logging.getLogger("understeer.window")


class PresetDialogsMixin:
    """Part of TunerWindow."""

    # -- note ------------------------------------------------------------------
    def _ask_preset_note(self, path):
        """Edit the note of a preset; saved empty, it is taken away."""
        path = pathlib.Path(path)
        dialog = Adw.Dialog(title=_("Note on “{name}”").format(
            name=short(self._preset_name(path))), content_width=480)
        header = Adw.HeaderBar(show_start_title_buttons=False,
                               show_end_title_buttons=False)
        cancel = Gtk.Button(label=_("Cancel"))
        cancel.connect("clicked", lambda b: dialog.close())
        save = Gtk.Button(label=_("Save"))
        save.add_css_class("suggested-action")
        header.pack_start(cancel)
        header.pack_end(save)
        about = Gtk.Label(
            label=_("For example the car, the track or what you changed. Sharing "
                    "the preset leaves the note out. An export under Preferences "
                    "→ Data contains it."), wrap=True, xalign=0)
        about.add_css_class("dim-label")
        view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False,
                            top_margin=8, bottom_margin=8, left_margin=8,
                            right_margin=8)
        view.update_property([Gtk.AccessibleProperty.LABEL], [_("Note")])
        scroll = Gtk.ScrolledWindow(child=view, min_content_height=140, vexpand=True,
                                    hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroll.add_css_class("card")
        scroll.set_overflow(Gtk.Overflow.HIDDEN)    # round corners
        count = Gtk.Label(xalign=1)
        count.add_css_class("caption")
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                         margin_top=12, margin_bottom=18, margin_start=18,
                         margin_end=18)
        for widget in (about, scroll, count):
            column.append(widget)
        toolbar = Adw.ToolbarView(content=column)
        toolbar.add_top_bar(header)
        dialog.set_child(toolbar)
        buffer = view.get_buffer()
        before = config.preset_note(path)

        def text():
            return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(),
                                   False)

        def changed(*_args):
            # Too long is told and not saved, instead of cut unseen
            n = len(text().strip())
            count.set_label(f"{n} / {config.MAX_NOTE}")
            count.set_css_classes(
                ["caption", "error" if n > config.MAX_NOTE else "dim-label"])
            save.set_sensitive(n <= config.MAX_NOTE)

        def on_save(_button):
            note = config.clean_note(text())
            dialog.close()
            if note != before:
                self._save_preset_note(path, note)

        buffer.connect("changed", changed)
        save.connect("clicked", on_save)
        buffer.set_text(before or "")
        changed()
        dialog.note_buffer, dialog.save_button = buffer, save      # for the tests
        dialog.present(self)
        view.grab_focus()
        return dialog

    def _save_preset_note(self, path, note):
        name = short(self._preset_name(path))
        try:
            config.set_preset_note(path, note)
        except (OSError, ValueError) as e:
            self._error(_("Could not save note"), str(e))
            self._presets_changed()
            return
        # What it says is the user's own: not for the log
        log.info("Note of preset %s %s", path.name, "saved" if note else "removed")
        self._presets_changed()
        self._notify((_("Note on “{name}” saved") if note else
                      _("Note on “{name}” removed")).format(name=name))

    # -- comparing two presets ---------------------------------------------------
    def _compare_preset(self, path):
        """The settings in which a preset differs from another saved one,
        chosen at the top: first the active one, else one of its folder."""
        path = pathlib.Path(path)
        try:
            name, values = self._read_preset(path)
        except (OSError, ValueError) as e:
            self._error(_("Could not load preset"), str(e))
            return
        own_folder = config.preset_folder(path)
        others = [(folder, other, p)
                  for folder, group in config.list_presets_by_folder()
                  for other, p in group if p != path]
        if not others:                      # deleted since the menu was made
            self._presets_changed()
            return
        first = next((i for i, (_f, _n, p) in enumerate(others)
                      if p == self.active_preset), None)
        if first is None:
            first = next((i for i, (folder, _n, _p) in enumerate(others)
                          if own_folder and folder
                          and folder.casefold() == own_folder.casefold()), 0)
        labels = [other if folder is None else _("{folder} – {name}").format(
                      folder=short(folder, 20), name=other)
                  for folder, other, _p in others]
        choose = Adw.ComboRow(title=_("Compare With"), selected=first,
                              model=Gtk.StringList.new(labels))
        choose.set_factory(label_factory(
            {label: other for label, (_f, other, _p) in zip(labels, others)},
            chars=24))
        choose.set_list_factory(label_factory(in_list=True))
        page = Adw.PreferencesPage()
        top = Adw.PreferencesGroup()
        top.add(choose)
        page.add(top)
        shown = []

        def fill(*_args):
            for group in shown:
                page.remove(group)
            shown.clear()
            _folder, other, other_path = others[choose.get_selected()]
            try:
                other_values = self._read_preset(other_path)[1]
            except (OSError, ValueError) as e:
                log.warning("Preset %s can't be compared: %s", other_path.name, e)
                top.set_description(_("Could not load preset"))
                return
            differ, same = compare(values, other_values)
            top.set_description(
                _("Settings that differ: {n}. The same in both: {same}.").format(
                    n=len(differ), same=same) if differ else
                _("Both presets have the same settings."))
            shown.extend(self._compared_groups((name, other), differ))
            for group in shown:
                page.add(group)

        choose.connect("notify::selected", fill)
        fill()
        dialog = self.fit_dialog(Adw.Dialog(title=_("Compare Presets")))
        toolbar = Adw.ToolbarView(content=page)
        toolbar.add_top_bar(Adw.HeaderBar())
        dialog.set_child(toolbar)
        dialog.compare_row = choose                                 # for the tests
        log.info("Comparing preset %s", path.name)
        dialog.present(self)
        return dialog

    def _compared_groups(self, names, differ):
        """differ (settings.compare()) as Adw.PreferencesGroups, one per tab
        with settings that differ: the names of both presets above their
        values, in columns that line up from row to row."""
        chars = 10 if self._narrow else 17

        def row(title, texts, css_class):
            columns = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER, homogeneous=True)
            for text in texts:
                # Long ones wrap in their column, a name to about two lines.
                # Never bold: that is wider, and the columns wouldn't line up
                heading = css_class == "accent"
                label = Gtk.Label(
                    label=short(text, 2 * chars) if heading else text, xalign=0,
                    width_chars=chars, max_width_chars=chars, wrap=True,
                    wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=[css_class])
                if heading:
                    full_name_tip(label, text, 2 * chars)
                columns.append(label)
            line = Adw.ActionRow(use_markup=False, title=title)
            line.add_suffix(columns)
            return line

        groups = []
        for tab, title in TABS:
            rows = [(SETTINGS_BY_ID[a], pair) for a, *pair in differ
                    if SETTINGS_BY_ID[a]["page"] == tab]
            if not rows:
                continue
            # Group titles are markup: "Pedals & Paddles"
            group = Adw.PreferencesGroup(title=GLib.markup_escape_text(_(title)))
            group.add(row(_("Setting"), names, "accent"))
            for setting, pair in rows:
                group.add(row(_(setting["label"]),
                              [format_value(setting, v) if v is not None
                               else _("not set") for v in pair], "numeric"))
            groups.append(group)
        return groups
