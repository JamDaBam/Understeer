"""Dialogs for saved presets, opened from the ⋮ menu of a preset: the
user's note on it, comparing it with another one, and its earlier versions.
Only restoring an earlier version changes what a preset sets, and applies it
if it is the active one; nothing else here writes to the wheelbase."""
import logging
import pathlib

from gi.repository import Adw, GLib, Gtk, Pango

from .. import config
from ..i18n import _
from ..settings import SETTINGS_BY_ID, TABS, compare, format_value
from .dates import moment_text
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

    # -- earlier versions ------------------------------------------------------
    def _show_versions(self, path):
        """The values a preset had before others were saved into it: choose
        a version at the top, see what differs from the preset as it is
        saved now (not from the settings shown), and give it those values
        back, which applies it too if it is the active one."""
        path = pathlib.Path(path)
        try:
            raw, data = config.read_preset_file(path)
        except (OSError, ValueError) as e:
            self._error(_("Could not load preset"), str(e))
            return
        versions = config.preset_versions(data)
        if not versions:                    # changed since the menu was made
            self._presets_changed()
            return
        stored = data.get("values", {})
        now = self._applicable(stored)
        labels = [moment_text(v.replaced) if v.replaced is not None
                  else _("Unknown date") for v in versions]
        choose = Adw.ComboRow(title=_("Replaced On"),
                              model=Gtk.StringList.new(labels))
        choose.set_factory(label_factory(chars=24))
        choose.set_list_factory(label_factory(in_list=True))
        page = Adw.PreferencesPage()
        top = Adw.PreferencesGroup()
        top.add(choose)
        page.add(top)
        header = Adw.HeaderBar(show_start_title_buttons=False,
                               show_end_title_buttons=False)
        cancel = Gtk.Button(label=_("Cancel"))
        cancel.connect("clicked", lambda b: dialog.close())
        restore = Gtk.Button(label=_("Restore"))
        restore.add_css_class("suggested-action")
        header.pack_start(cancel)
        header.pack_end(restore)
        shown = []

        def fill(*_args):
            for group in shown:
                page.remove(group)
            shown.clear()
            version = versions[choose.get_selected()]
            differ, same = compare(self._applicable(version.values), now)
            text = (_("Settings that differ: {n}. The same in both: {same}.").format(
                n=len(differ), same=same) if differ else
                _("This version has the same settings as the preset now."))
            if self.active_preset == path:
                text += "\n" + _("“Restore” also applies the preset.")
            top.set_description(text)
            restore.set_sensitive(version.values != stored)
            shown.extend(self._compared_groups(
                (labels[choose.get_selected()], _("Saved")), differ))
            for group in shown:
                page.add(group)

        def on_restore(_button):
            version = versions[choose.get_selected()]
            dialog.close()
            self._ask_restore_version(path, raw, version)

        choose.connect("notify::selected", fill)
        restore.connect("clicked", on_restore)
        fill()
        dialog = self.fit_dialog(Adw.Dialog(title=_("Previous Versions")))
        toolbar = Adw.ToolbarView(content=page)
        toolbar.add_top_bar(header)
        dialog.set_child(toolbar)
        dialog.version_row, dialog.restore_button = choose, restore  # for the tests
        log.info("Showing %d earlier versions of preset %s", len(versions), path.name)
        dialog.present(self)
        return dialog

    def _ask_restore_version(self, path, raw, version):
        """Restore an earlier version of the preset path. Only the active one
        is applied too; for it, first offer to save unsaved changes, applying
        would lose them. Asked before restoring: saved after it, they would
        replace the version just restored. Bound to the wheelbase as it is
        now, as at _ask_apply_preset()."""
        if self.active_preset != path:
            self._restore_version(path, raw, version)
            return
        bound = self._capture_values()
        reread = bool(self._unsaved_preset_changes())   # saving changes the file
        self._ask_save_changes(
            lambda: self._restore_version(path, None if reread else raw, version, bound),
            f"restoring a version of {path.name}",
            _("These settings differ from the preset. Then “{name}” is "
              "applied.").format(name=short(self._preset_name(path))))

    def _restore_version(self, path, raw, version, bound=None):
        """Give the preset path the values of an earlier version in its file,
        which must hold raw still (None: whatever it holds now), and apply
        it if it is the active preset; of another one, only the file changes.
        The values it had are an earlier version then, so this can be taken
        back the same way. If nothing may be written to the wheelbase now,
        only the file is changed, and that is told."""
        try:
            if raw is None:
                raw = config.read_preset_file(path)[0]
            data = config.restore_preset_version(path, raw, version)
        except config.PresetConflict as e:
            self._save_conflict(str(e))
            self._presets_changed()
            return
        except (OSError, ValueError) as e:
            self._error(_("Could not restore the version"), str(e))
            self._presets_changed()
            return
        log.info("Preset %s: version replaced at %s restored", path.name,
                 version.replaced)
        values = self._applicable(data["values"])
        self._preset_values_replaced(
            path, values, tuple(a for a in data["values"] if a not in values))
        self._presets_changed()
        if self.active_preset != path:
            self._notify(_("Earlier version of “{name}” restored").format(
                name=short(self._preset_name(path))))
            return
        if self._tuning_edits_blocked():
            self._notify(_("Earlier version of “{name}” restored, but not "
                           "applied: settings can't be changed right now").format(
                name=short(self._preset_name(path))))
            return
        self._ask_apply_preset(path, bound=bound, asked=True)

    def _compared_groups(self, names, differ):
        """differ (settings.compare()) as Adw.PreferencesGroups, one per tab
        with settings that differ: the names of both sides above their
        values, in columns that line up from row to row."""
        chars = 11 if self._narrow else 17      # “Gespeichert” whole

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
