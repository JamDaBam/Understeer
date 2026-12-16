"""The trash of a page: deleted presets on the Presets page, deleted games
on the Games page, each opened with a button next to Select. A small
dialog with a list that scrolls when it gets long."""
import logging

from gi.repository import Adw, Gtk

from .. import config, trash
from ..i18n import _
from .dates import date_text
from .names import cap_row, short

log = logging.getLogger("understeer.window")

ROW_HEIGHT = 56
ROWS_SHOWN = 6          # more scroll, with half a row showing there are more


class TrashMixin:
    """Part of TunerWindow: the trash dialogs and their buttons."""

    def _trash_button(self, kind):
        """The button that opens the trash of kind ("preset" or "game")."""
        button = Gtk.Button(child=Adw.ButtonContent(
            icon_name="user-trash-symbolic", label=_("Trash")))
        button.add_css_class("flat")
        button.set_tooltip_text(
            _("Deleted presets, to put back for {days} days").format(days=trash.KEEP_DAYS)
            if kind == "preset" else
            _("Deleted games, to put back for {days} days").format(days=trash.KEEP_DAYS))
        button.connect("clicked", lambda b: self._show_trash(kind))
        return button

    def _show_trash(self, kind):
        dialog = Adw.Dialog(title=_("Trash"), content_width=480)
        header = Adw.HeaderBar()
        empty = Gtk.Button(label=_("Empty"))
        empty.add_css_class("destructive-action")
        empty.connect("clicked", lambda b: self._ask_empty_trash(kind))
        header.pack_start(empty)

        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                         margin_top=12, margin_bottom=18, margin_start=18,
                         margin_end=18)
        about = Gtk.Label(wrap=True, xalign=0, label=(
            _("Deleted presets stay here for {days} days, then they are "
              "deleted for good.") if kind == "preset" else
            _("Deleted games stay here for {days} days, with their preset "
              "and picture, then they are deleted for good.")).format(
                  days=trash.KEEP_DAYS))
        about.add_css_class("dim-label")
        column.append(about)
        rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        rows.add_css_class("boxed-list")
        scroll = Gtk.ScrolledWindow(
            child=rows, propagate_natural_height=True,
            max_content_height=ROWS_SHOWN * ROW_HEIGHT + ROW_HEIGHT // 2,
            hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroll.set_overflow(Gtk.Overflow.HIDDEN)    # keep the round corners
        scroll.add_css_class("suggestions")
        column.append(scroll)

        view = Adw.ToolbarView(content=column)
        view.add_top_bar(header)
        dialog.set_child(view)
        dialog.kind, dialog.rows, dialog.empty_button = kind, rows, empty
        self._trash_dialog = dialog
        dialog.connect("closed", lambda d: setattr(self, "_trash_dialog", None))
        self._fill_trash(dialog)
        dialog.present(self)
        return dialog

    def _fill_trash(self, dialog):
        rows = dialog.rows
        while (row := rows.get_first_child()) is not None:
            rows.remove(row)
        items = trash.items(dialog.kind)
        dialog.items = items
        dialog.empty_button.set_sensitive(bool(items))
        if not items:
            row = Adw.ActionRow(title=_("The trash is empty"))
            row.add_css_class("dim-label")
            rows.append(row)
            return
        for item in items:
            try:
                date = date_text(item["deleted"])
            except (TypeError, ValueError, OverflowError):
                date = _("Unknown date")
            parts = [_("Deleted on {date}").format(date=date)]
            if item.get("folder"):
                parts.insert(0, _("Folder: {folder}").format(folder=short(item["folder"])))
            row = cap_row(Adw.ActionRow(title=item["name"], subtitle=" · ".join(parts),
                                        use_markup=False))
            back = Gtk.Button(icon_name="edit-undo-symbolic", valign=Gtk.Align.CENTER,
                              tooltip_text=_("Restore"))
            back.add_css_class("flat")
            back.connect("clicked", lambda b, i=item: self._restore_from_trash(i))
            gone = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                              tooltip_text=_("Delete for Good"))
            gone.add_css_class("flat")
            gone.connect("clicked", lambda b, i=item: self._delete_from_trash(i))
            row.add_suffix(back)
            row.add_suffix(gone)
            rows.append(row)

    def _trash_changed(self):
        """The trash changed: show it anew if it is open."""
        dialog = getattr(self, "_trash_dialog", None)
        if dialog is not None:
            self._fill_trash(dialog)

    def _restore_from_trash(self, item):
        if item["kind"] == "game":
            if self.games_page.restore(item.get("reference")):
                self._notify(_("“{name}” restored").format(name=short(item["name"])))
            return
        self._restore_presets((item["reference"],))

    def _restore_presets(self, references):
        restored, failure = [], None
        for reference in references:
            result = trash.restore_preset(reference)
            if not result.restored:
                failure = result
                break
            restored.append(result.path.name)
        self._presets_changed()
        self._trash_changed()
        if failure is not None:
            self._preset_restore_error(failure)
        if len(restored) == 1:
            self._notify(_("Preset restored as “{file}”").format(file=restored[0]))
        elif restored:
            self._notify(_("Restored preset files: {files}").format(files=", ".join(restored)))

    def _preset_restore_error(self, result):
        parts = []
        if result.target_kept:
            parts.append(_("Preset saved at “{file}”.").format(file=result.path))
        elif result.publication is not None and result.publication.state in (
                config.PublicationState.CONFIRMED, config.PublicationState.UNFINISHED,
                config.PublicationState.UNKNOWN):
            parts.append(_("Could not verify the restored file at “{file}”.").format(file=result.path))
        if result.entry_kept:
            parts.append(_("Trash entry kept at “{entry}”.").format(entry=result.entry))
        elif result.publication is not None and result.entry is not None:
            parts.append(_("Could not verify the trash entry at “{entry}”.").format(entry=result.entry))
        if result.folder is trash.RestoreFolder.FAILED:
            parts.append(_("The preset folder could not be saved."))
        if result.error is not None:
            parts.append(str(result.error))
        self._error(_("Could not restore presets"), " ".join(parts))

    def _delete_from_trash(self, item):
        result = trash.remove(item["id"], selected=item)
        if result is trash.Removal.REMOVED:
            log.info("%s %r deleted for good", item["kind"], item["name"])
        self._trash_changed()
        if result is not trash.Removal.REMOVED:
            counts = dict.fromkeys(trash.Removal, 0)
            counts[result] = 1
            self._trash_removal_error(counts)

    def _trash_removal_error(self, counts):
        self._error(_("Trash Removal Incomplete"), _(
            "Removed: {removed}. Left unchanged: {kept}. Partly removed: {partial}."
        ).format(removed=counts[trash.Removal.REMOVED],
                 kept=counts[trash.Removal.KEPT],
                 partial=counts[trash.Removal.PARTIAL]))

    def _ask_empty_trash(self, kind):
        shown = getattr(self, "_trash_dialog", None)
        selected = shown.items if shown is not None and shown.kind == kind else trash.items(kind)
        dialog = Adw.AlertDialog(
            heading=_("Empty Trash?"),
            body=_("The presets in it are deleted for good.") if kind == "preset"
            else _("The games in it are deleted for good."))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("empty", _("Empty Trash"))
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("empty", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(d, response):
            if response == "empty":
                counts = trash.empty(kind, selected=selected)
                removed = counts[trash.Removal.REMOVED]
                if removed:
                    log.info("Trash entries deleted for good (%s): %d", kind, removed)
                self._trash_changed()
                if counts[trash.Removal.KEPT] or counts[trash.Removal.PARTIAL]:
                    self._trash_removal_error(counts)

        dialog.connect("response", on_response)
        dialog.present(self)
        return dialog
