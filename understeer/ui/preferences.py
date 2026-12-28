"""The preferences window, with export, import and the log file."""
import logging
import time

from gi.repository import Adw, Gio, GLib, Gtk

from .. import background, backup, config, i18n, updates
from .. import log as session_log
from ..i18n import _
from . import files, theme
from .layout import SwitchRow
from .look_prefs import LookGroups, restoring, show_stored
from .report_dialog import ReportDialog

LAYOUTS = ["full", "compact"]      # tile sizes, see SettingTile.set_compact
PRESET_ON_DISPLAY = "preset_on_display"   # app setting, off if missing

log = logging.getLogger("understeer.window")


def _groups(widget):
    """The preferences groups inside widget (not those inside them)."""
    child = widget.get_first_child()
    while child is not None:
        if isinstance(child, Adw.PreferencesGroup):
            yield child
        else:
            yield from _groups(child)
        child = child.get_next_sibling()


class PreferencesMixin:
    """Part of TunerWindow: the preferences window and what its Data page
    does."""

    def _build_preferences(self):
        """The preferences dialog, made once and shown again when reopened.

        After the language changed only the content of its pages is made
        again, so open preferences stay open, on the same page. The pages
        themselves stay: replacing the shown page made Libadwaita crash now
        and then.
        """
        prefs = getattr(self, "prefs", None)
        if prefs is None:
            self.prefs = prefs = Adw.PreferencesDialog(
                search_enabled=False)     # sized by fit_dialog when shown
            # A key typed just before closing counts without Enter.
            prefs.connect("closed", lambda d: self.games_page.key_entry.flush())
            self._prefs_pages = {}
        rebuilt = bool(self._prefs_pages)
        prefs.set_title(_("Preferences"))

        # -- General --------------------------------------------------------
        general = self._prefs_page("general", _("General"), "preferences-system-symbolic")
        look = self._look_groups = LookGroups()
        appearance = Adw.PreferencesGroup(title=_("Appearance"))
        appearance.add(look.scheme_row)
        layout_row = Adw.ComboRow(title=_("Layout"),
                                  subtitle=_("Size of the tiles"))
        layout_row.set_model(Gtk.StringList.new([_("Full"), _("Compact")]))
        layout_row.set_selected(LAYOUTS.index(self.layout))
        layout_row.connect("notify::selected", lambda r, _p:
                           self._set_layout(LAYOUTS[r.get_selected()]))
        appearance.add(layout_row)

        languages = [None] + i18n.available_languages()
        current = config.get_text("language")
        language_row = Adw.ComboRow(title=_("Language"))
        language_row.set_model(Gtk.StringList.new(
            [_("System language")] + [i18n.language_name(c) for c in languages[1:]]))
        language_row.set_selected(languages.index(current)
                                  if current in languages else 0)
        language_row.connect("notify::selected", lambda r, _p:
                             self._set_language(languages[r.get_selected()]))
        appearance.add(language_row)
        general.add(appearance)
        general.add(look.theme_group)
        general.add(look.shape_group)
        background_group, notify_group = self._background_groups()
        general.add(background_group)
        general.add(self._updates_group())

        # -- Wheelbase -----------------------------------------------------
        wheel = self._prefs_page("wheelbase", _("Wheelbase"), "understeer-steering-symbolic")
        hardware = Adw.PreferencesGroup(title=_("Hardware"))
        copy = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER,
                          tooltip_text=_("Copy Device Information"))
        copy.add_css_class("flat")
        copy.update_property([Gtk.AccessibleProperty.LABEL],
                             [_("Copy Device Information")])
        copy.connect("clicked", lambda b: self._copy_device_info())
        hardware.set_header_suffix(copy)
        self.base_row = Adw.ActionRow(title=_("Wheelbase"), subtitle_selectable=True)
        self.rim_row = Adw.ActionRow(title=_("Steering Wheel"), subtitle_selectable=True)
        hardware.add(self.base_row)
        hardware.add(self.rim_row)
        # USB ids and the kernel driver, for when something doesn't work
        details = Adw.ExpanderRow(title=_("Device Details"),
                                  subtitle=_("Device name, USB IDs and kernel driver"))
        self.device_info_rows = {}
        for key, title in (("device_name", _("Device Name")),
                           ("vendor_id", _("USB Vendor ID")),
                           ("product_id", _("USB Product ID")),
                           ("driver", _("Kernel Driver")),
                           ("driver_version", _("Driver Version")),
                           ("driver_build", _("Driver Build"))):
            row = Adw.ActionRow(title=title, subtitle_selectable=True)
            row.add_css_class("property")
            details.add_row(row)
            self.device_info_rows[key] = row
        hardware.add(details)
        hardware.add(self._build_mode_row())
        wheel.add(hardware)
        self._show_wheel_info()

        self.slot_names_group = Adw.PreferencesGroup(
            title=_("Slot Names"),
            description=_("Name the slots like on the display of your "
                          "wheelbase, e.g. “A” or “Set 1”. The names are saved for "
                          "this wheelbase model."))
        self.slot_name_rows = {}
        self._show_slot_name_rows()
        wheel.add(self.slot_names_group)

        # The Standard menu has its own two setups, named on their own
        self.standard_names_group = Adw.PreferencesGroup(
            title=_("Slot Names in the Standard Menu"), visible=False,
            description=_("The Standard tuning menu has two setups of its own, "
                          "e.g. “A SET” and “C SET”."))
        self.standard_name_rows = {}
        for n, title in ((0, _("Auto")), (1, _("Custom"))):
            entry = Adw.EntryRow(title=title)
            entry.connect("changed", lambda e, n=n: self._on_slot_name_changed(
                n, e.get_text(), standard=True))
            self.standard_name_rows[n] = entry
            self.standard_names_group.add(entry)
        wheel.add(self.standard_names_group)

        system =Adw.PreferencesGroup(title=_("System"))
        # Writing the settings and reading the live input
        self.perm_row = Adw.ActionRow(title=_("Permissions"), subtitle="")
        self.perm_btn = Gtk.Button(label=_("Set Up"))
        self.perm_btn.set_valign(Gtk.Align.CENTER)
        self.perm_btn.connect("clicked", lambda b: self._fix_permissions())
        self.perm_row.add_suffix(self.perm_btn)
        system.add(self.perm_row)
        # No reset of the tuning slots: Understeer never writes RESET (nor
        # CENTER), see device._NEVER
        wheel.add(system)

        rumble = Adw.PreferencesGroup(
            title=_("Pedal Rumble Test"),
            description=_("Sends a single rumble command to ClubSport Pedals "
                          "V3 or CSL Elite/LC pedals."))
        self.rumble_adj = {}
        for key, title in [("a", _("Throttle Motor")),
                           ("b", _("Brake Motor")),
                           ("dur", _("Duration (×10 ms)"))]:
            r = Adw.SpinRow.new_with_range(0, 255, 1)
            r.set_title(title)
            r.set_value(20 if key == "dur" else 128)
            self.rumble_adj[key] = r
            rumble.add(r)
        fire = Adw.ActionRow(title=_("Send Rumble"))
        fire_btn = Gtk.Button(label=_("Send"))
        fire_btn.set_valign(Gtk.Align.CENTER)
        fire_btn.connect("clicked", lambda b: self._send_rumble())
        fire.add_suffix(fire_btn)
        rumble.add(fire)
        self.rumble_group = rumble
        wheel.add(rumble)
        wheel.add(self._preset_display_group())
        wheel.add(self._display_group())

        # -- Games ----------------------------------------------------------
        games_prefs = self._prefs_page("games", _("Games"), "applications-games-symbolic")
        games_prefs.add(self.games_page.options)
        games_prefs.add(notify_group)

        # -- Data -----------------------------------------------------------
        data = self._prefs_page("data", _("Data"), "folder-symbolic")
        transfer = Adw.PreferencesGroup(
            title=_("Transfer"),
            description=_("Presets, games with their pictures and all "
                          "settings in one file, e.g. to move them to "
                          "another computer."))
        for title, subtitle, label, callback in (
                (_("Export"), _("Saves everything except your SteamGridDB API key to a ZIP file."),
                 _("Export…"), self._ask_export),
                (_("Import"), _("Adds the presets and games from an exported "
                                "file. Ones with the same name are replaced."),
                 _("Import…"), self._ask_import)):
            row = Adw.ActionRow(title=title, subtitle=subtitle)
            button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
            button.connect("clicked", lambda b, cb=callback: cb())
            row.add_suffix(button)
            transfer.add(row)
        data.add(transfer)

        problems = Adw.PreferencesGroup(title=_("Reporting Problems"))
        report_row = Adw.ActionRow(
            title=_("Report a Problem"),
            subtitle=_("Opens a filled-in issue on GitHub with the details "
                       "needed to help you."))
        report_btn = Gtk.Button(label=_("Report…"), valign=Gtk.Align.CENTER)
        report_btn.connect("clicked", lambda b: ReportDialog(self))
        report_row.add_suffix(report_btn)
        problems.add(report_row)
        log_row = Adw.ActionRow(
            title=_("Log File"),
            subtitle=_("Records what happened in this session. Attach it "
                       "when you report a problem."))
        log_row.set_tooltip_text(str(session_log.LOG_FILE))
        for label, callback in ((_("Open"), self._open_log),
                                (_("Show Folder"), self._open_log_folder)):
            button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
            button.connect("clicked", lambda b, cb=callback: cb())
            log_row.add_suffix(button)
        problems.add(log_row)
        data.add(problems)
        if rebuilt:
            prefs.set_focus(None)   # not on whatever took the old focus' place

    def _build_mode_row(self):
        """The tuning menu mode and its observation status."""
        self._mode_description = _(
            "The tuning menu on the display of the wheelbase. "
            "Advanced shows all settings and the tuning slots, "
            "Standard a short menu without the slots. Understeer "
            "changes the settings in both: switch this on to use "
            "the tuning slots.")
        self.mode_row = Adw.ActionRow(
            title=_("Advanced Tuning Menu"), visible=False,
            subtitle=self._mode_description)
        self.mode_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._mode_handler = self.mode_switch.connect(
            "state-set", lambda s, state:
            self._on_mode_chosen(state) if s is self.mode_switch else True)
        self.mode_row.add_suffix(self.mode_switch)
        targets = Gtk.AccessibleList.new_from_list([self.mode_row])
        self.mode_switch.update_relation([Gtk.AccessibleRelation.LABELLED_BY],
                                         [targets])
        return self.mode_row

    def _preset_display_group(self):
        """Whether the name of an applied preset goes to the display of the
        steering wheel; off unless switched on."""
        group = Adw.PreferencesGroup(title=_("Steering Wheel Display"))
        row = SwitchRow(
            title=_("Show Preset Name on Wheel Display"),
            subtitle=_("After you apply a preset and the values read from the "
                       "driver match, show up to three characters of its name "
                       "on the wheel display."))
        row.set_active(bool(config.get_setting(PRESET_ON_DISPLAY, False)))
        row.connect("notify::active", lambda r, _p: self._set_preset_on_display(
            r.get_active()))
        self.preset_display_row = row
        group.add(row)
        return group

    def _set_preset_on_display(self, on):
        stored = bool(config.get_setting(PRESET_ON_DISPLAY, False))
        if on != stored and not restoring(self.preset_display_row):
            if config.set_setting(PRESET_ON_DISPLAY, on or None):
                log.info("Preset name on the wheel display: %s",
                         "on" if on else "off")
            else:
                show_stored(self.preset_display_row, stored)

    def _display_group(self):
        """A test of the display of the steering wheel: whether there is
        one and Understeer can write to it. Written only when Show or Clear
        is clicked. TunerWindow._update_display_group() says whether it
        can be used."""
        group = Adw.PreferencesGroup(
            title=_("Steering Wheel Display Test"),
            description=_("Checks whether your steering wheel has an LED "
                          "display and Understeer can write to it, which the "
                          "driver can't tell: click Show and look at the "
                          "wheel. “888” lights every segment. Nothing is "
                          "written until you click, and the text stays when "
                          "Understeer closes; a game that uses the display "
                          "replaces it."))
        text = getattr(self, "display_entry", None)
        self.display_entry = Adw.EntryRow(title=_("Text"))
        # Kept when the language changes; "888" lights every segment.
        self.display_entry.set_text(text.get_text() if text is not None else "888")
        self.display_entry.connect("changed", lambda e: self._update_display_group())
        self.display_entry.connect("entry-activated", lambda e: self._show_display_text())
        self.display_show_btn = Gtk.Button(label=_("Show"), valign=Gtk.Align.CENTER)
        self.display_show_btn.connect("clicked", lambda b: self._show_display_text())
        self.display_entry.add_suffix(self.display_show_btn)
        group.add(self.display_entry)
        # What can be shown, or why not
        self.display_status_row = Adw.ActionRow(title=_("Characters"))
        group.add(self.display_status_row)
        self.display_clear_row = Adw.ActionRow(
            title=_("Clear Display"),
            subtitle=_("Turns off every position of the display."))
        clear_btn = Gtk.Button(label=_("Clear"), valign=Gtk.Align.CENTER)
        clear_btn.connect("clicked", lambda b: self._clear_display())
        self.display_clear_row.add_suffix(clear_btn)
        group.add(self.display_clear_row)
        return group

    def _updates_group(self):
        """Looking for new versions; only the AppImage can."""
        group = Adw.PreferencesGroup(title=_("Updates"))
        row = SwitchRow(title=_("Look for New Versions"))
        row.connect("notify::active", lambda r, _p: r.get_sensitive() and
                    r.get_active() != bool(config.get_setting("update_check"))
                    and self.set_update_check(r.get_active()))
        self.update_row = row
        beta = SwitchRow(title=_("Notify About Test Versions"))
        beta.connect("notify::active", lambda r, _p: r.get_sensitive() and
                     r.get_active() != (config.get_setting("beta_notify") is True)
                     and self.set_beta_notify(r.get_active()))
        self.beta_row = beta
        self._refresh_update_row()
        group.add(row)
        group.add(beta)
        return group

    def _refresh_update_row(self):
        possible = updates.can_check(self._current_version())
        row = self.update_row
        row.set_subtitle(
            _("At start and every hour, Understeer asks GitHub whether there "
              "is a newer version and shows a note at the top.") if possible else
            _("Only in the AppImage; a copy from git is updated with git."))
        row.set_sensitive(possible)
        row.set_active(bool(config.get_setting("update_check")) and possible)
        beta = getattr(self, "beta_row", None)
        if beta is None:
            return
        looks = possible and config.get_setting("update_check") is True
        if looks:
            beta.set_subtitle(_(
                "Once a day, Understeer looks for a test version of the next "
                "release and asks once per release whether to show it on "
                "GitHub. While you use a test version, it tells you once "
                "about each newer one. Nothing is installed."))
        elif possible:
            beta.set_subtitle(_("Needs “Look for New Versions”."))
        else:
            beta.set_subtitle(_("Only in the AppImage; a copy from git is "
                                "updated with git."))
        beta.set_sensitive(looks)
        beta.set_active(looks and config.get_setting("beta_notify") is True)

    def _background_groups(self):
        """Two groups: running in the background and starting at login (for
        General), telling when a game starts (for Games). Made together: the
        other two can only be switched while running in the background is on."""
        group = Adw.PreferencesGroup(title=_("Background"))
        run = SwitchRow(
            title=_("Run in the Background"),
            subtitle=_("Presets of games are also applied with the window "
                       "closed. An icon in the system tray shows that "
                       "Understeer runs; quit it there or in the main menu."))
        run.set_active(bool(config.get_setting("background")))
        login = SwitchRow(
            title=_("Start at Login"),
            subtitle=_("Starts in the background when you log in."))
        login.set_active(background.autostart_enabled())
        login.set_sensitive(run.get_active())
        notify = SwitchRow(
            title=_("Notify When a Game Starts"),
            subtitle=_("With the window closed, a notification tells whether "
                       "the preset of the game was applied."))
        notify.set_active(bool(config.get_setting("game_notifications", True)))
        notify.set_sensitive(run.get_active())

        def run_changed(row, _param):
            on = row.get_active()
            if restoring(row):
                return
            if not config.set_setting("background", on or None):
                show_stored(row, bool(config.get_setting("background")))
                return
            log.info("Running in the background %s", "on" if on else "off")
            self.get_application().update_tray()
            login.set_sensitive(on)
            notify.set_sensitive(on)
            if not on:
                login.set_active(False)

        def notify_changed(row, _param):
            on = row.get_active()
            if restoring(row):
                return
            if not config.set_setting("game_notifications", None if on else False):
                show_stored(row, bool(config.get_setting("game_notifications", True)))
                return
            log.info("Notifications when a game starts %s", "on" if on else "off")

        def login_changed(row, _param):
            on = row.get_active()
            if on == background.autostart_enabled():
                return
            try:
                background.set_autostart(on)
                log.info("Start at login %s (%s)", "on" if on else "off",
                         background.autostart_file())
            except OSError as e:
                self._error(_("Could not change the start at login"), str(e))
                row.set_active(not on)      # back; the check above stops here

        run.connect("notify::active", run_changed)
        login.connect("notify::active", login_changed)
        notify.connect("notify::active", notify_changed)
        group.add(run)
        group.add(login)
        notify_group = Adw.PreferencesGroup(
            title=_("Notifications"),
            description=_("Only while “Run in the Background” under General is on."))
        notify_group.add(notify)
        return group, notify_group

    def _prefs_page(self, name, title, icon_name):
        """The preferences page name, emptied, or a new one."""
        page = self._prefs_pages.get(name)
        if page is None:
            page = Adw.PreferencesPage(name=name, icon_name=icon_name)
            self.prefs.add(page)
            self._prefs_pages[name] = page
        else:
            for group in list(_groups(page)):
                page.remove(group)
        page.set_title(title)
        return page

    def _show_preferences(self, page=None):
        if page:
            self.prefs.set_visible_page_name(page)
        self.fit_dialog(self.prefs)
        self._refresh_update_row()
        self.prefs.present(self)
        self.prefs.set_focus(None)      # don't start typing in a slot name

    def _prefs_open(self):
        """Whether the preferences are shown. A closed Adw.Dialog still
        counts as visible, but it no longer sits in the window."""
        return self.prefs.get_parent() is not None

    @staticmethod
    def _zip_dialog(title, **props):
        """A file dialog for an export of everything."""
        return files.file_dialog(title, _("Understeer Export (ZIP)"), ("*.zip",),
                                 ("application/zip",), **props)

    def _ask_export(self):
        dialog = self._zip_dialog(
            _("Export"), initial_name=time.strftime("Understeer-%Y-%m-%d.zip"))
        dialog.save(self, None, self._export_chosen)

    def _export_chosen(self, dialog, result):
        path = files.chosen_path(dialog.save_finish, result)
        if path is None:
            return                              # cancelled
        if not path.lower().endswith(".zip"):
            path += ".zip"
        try:
            counts = backup.export(path)
        except OSError as e:
            self._error(_("Could not export"), str(e))
            return
        self._notify(_("Exported (presets: {presets}, games: {games})").format(
            **counts), _("Show Folder"), lambda: files.show_in_folder(self, path))

    def _ask_import(self):
        self._zip_dialog(_("Import")).open(self, None, self._import_chosen)

    def _import_chosen(self, dialog, result):
        path = files.chosen_path(dialog.open_finish, result)
        if path is None:
            return                              # cancelled
        try:
            found = backup.read(path)
        except (backup.Error, OSError) as e:
            log.warning("Import of %s refused: %s", path, e)
            self._error(_("Could not import"),
                        _("This is not a file exported by Understeer, or it "
                          "is damaged."))
            return
        counts = backup.summary(found)
        dialog = Adw.AlertDialog(
            heading=_("Import from This File?"),
            body=_("Presets: {presets} · Games: {games} · Pictures: "
                   "{covers}\n\nPresets and games with the same name are replaced, "
                   "everything else stays. Settings like the language and "
                   "slot names are taken from the file.\n\nBefore anything is "
                   "changed, a safety copy of every file the import changes "
                   "is made in {folder}. It is private: it holds your settings "
                   "as they are, also those that stay on this computer, and "
                   "your pictures, so don't share it. It is no export and "
                   "can't be imported: the README.txt in it says how to put "
                   "the files back by hand."
                   ).format(folder=session_log.LOG_DIR / backup.SAFETY_FOLDER,
                            **counts))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("import", _("Import"))
        dialog.set_response_appearance("import", Adw.ResponseAppearance.SUGGESTED)
        dialog.connect("response", lambda d, r: r == "import" and
                       self._import(found))
        dialog.present(self)

    def _import(self, found):
        """Plan, make the safety copy, import: one message, told by the
        kind of refusal (never by its text), a copy named as one to rely
        on only once it was checked.

        Begun only with no live change waiting to be written (its timer is
        neither run nor stopped here) and the API key typed saved first
        (KeyRow.save_for_import()): nothing of the window is written later
        for what was there before. From here to the end of backup.import_()
        nothing runs the main loop (no dialog waited for, no iteration),
        so no live change can come up meanwhile: one that stopped partway
        (_import_stopped()) is shown with none waiting."""
        if self._live_timer:
            log.warning("Import not begun: a change is still being written "
                        "to the wheelbase")
            self._error(_("Could not import"),
                        _("Nothing was imported.\n\n{error}").format(
                            error="a change was still being written to the "
                                  "wheelbase: import again once it is written"))
            return
        if not self.games_page.key_entry.save_for_import():
            self._error(_("Could not import"),
                        _("Nothing was imported.\n\n{error}").format(
                            error="the SteamGridDB API key entered couldn't be "
                                  "saved in app.json"))
            return
        try:
            # Checked, then the safety copy of what it changes made: no
            # import without it
            copy = backup.safety_copy(backup.plan_import(found))
        except backup.CopyFailed as e:  # nothing imported
            if e.made is None:
                body = _("No safety copy could be made, so nothing was "
                         "imported.\n\n{error}").format(error=e)
            else:
                body = _("No safety copy could be made, so nothing was "
                         "imported. A file was left at {path}, but it could "
                         "not be checked: don't rely on it to put anything "
                         "back.\n\n{error}").format(path=e.made, error=e)
            self._error(_("Could not import"), body)
            return
        except OSError as e:            # refused before any copy was made
            self._error(_("Could not import"),
                        _("Nothing was imported.\n\n{error}").format(error=e))
            return
        try:
            backup.import_(found, copy)
        except backup.CopyUnusable as e:    # nothing written, no copy to rely on
            if e.path is None:
                body = _("Nothing was imported: there is no usable safety copy "
                         "for it.\n\n{error}").format(error=e)
            else:
                body = _("Nothing was imported: the safety copy made for it "
                         "can no longer be used (it is missing or was changed). "
                         "Don't rely on {path} to put anything back."
                         "\n\n{error}").format(path=e.path, error=e)
            self._error(_("Could not import"), body)
            return
        except backup.Refused as e:     # nothing written
            if e.verified is None:
                body = _("Nothing was imported.\n\n{error}").format(error=e)
            else:
                body = _("Nothing was imported, nothing was changed. The "
                         "safety copy made and checked before is {path}."
                         "\n\n{error}").format(path=e.verified, error=e)
            self._error(_("Could not import"), body)
            return
        except OSError as e:            # Incomplete: part may be written
            verified = getattr(e, "verified", None)
            if verified is None:
                body = _("The import stopped partway: some of it may be "
                         "imported already.\n\n{error}").format(error=e)
            else:
                body = _("The import stopped partway: some of it may be "
                         "imported already. The safety copy made and checked "
                         "before it is {path}: the README.txt in it says how "
                         "to put back the state before by hand.\n\n{error}"
                         ).format(path=verified, error=e)
            self._import_stopped(body)
            return
        log.info("Safety copy made before the import: %s", copy.path)
        # Show what was imported: language, look, layout, the tray icon,
        # presets, games, names.
        i18n.set_language(config.get_text("language"))
        theme.apply()
        app = self.get_application()
        if app is not None:
            app.update_tray()
        layout = config.get_text("layout")
        self.layout = layout if layout in LAYOUTS else "full"
        self._apply_layout()
        (self.axis_roles, self.roles_before_hidden,
         self.axes_loaded) = config.read_axis_roles()

        def rebuild():
            self.relocalize()
            counts = backup.summary(found)
            # Two short lines, the copy by its whole name only: where it
            # is, the question before told (and the log, with its path)
            self._notify(_("Imported (presets: {presets}, games: {games})\n"
                           "Copy: {name}").format(name=copy.path.name,
                                                  **counts))
        GLib.idle_add(lambda: rebuild() and False)

    def _import_stopped(self, body):
        """An import stopped partway: what the window holds may be older
        than what is stored now, and saving it would undo what was
        imported. Right away, none of it is saved any more (the Games page
        retired, the axis roles held as read from a file that couldn't be
        used, cover downloads held back, the tray icon not known to be as
        set, the buttons of the messages shown dropped); then it is read
        again and shown (_read_again_after_import()), then the one message
        body (the error, with the safety copy checked)."""
        self.games_page.retire()
        self.axes_loaded = config.UNUSABLE
        self._covers_held = True
        self._tray_unsure = True
        self._drop_message_actions()
        log.info("Import stopped partway: the window is read again, "
                 "nothing of it saved before")
        GLib.idle_add(lambda: self._read_again_after_import(body) and False)

    def _read_again_after_import(self, body):
        """Show what is stored after an import that stopped partway, as
        after one that was made, with nothing written for it: no live
        change (none waits, relocalize(flush=False)), no cover downloaded
        (_covers_held), no setting saved. Each part on its own: one that
        fails is logged and leaves the others; what it would have read
        again stays as _import_stopped() left it (nothing saved from it).
        Not tried again. Then the error body, once, whatever failed."""
        def tray():
            app = self.get_application()
            tray = getattr(app, "tray", None)
            if app is None or tray is None:
                return
            app.update_tray()
            shown = app.runs_in_background()
            if tray.running == shown:
                self._tray_unsure = False
            else:
                log.warning("Tray icon not as set after the import (running "
                            "in the background %s): closing the window quits",
                            "on" if shown else "off")

        def look():
            i18n.set_language(config.get_text("language"))
            theme.apply()
            layout = config.get_text("layout")
            self.layout = layout if layout in LAYOUTS else "full"
            self._apply_layout()

        def axes():
            # Saved from again only once read: until then held as unusable
            (self.axis_roles, self.roles_before_hidden,
             self.axes_loaded) = config.read_axis_roles()

        def window():
            if self._live_timer:        # never: _import() began without one
                log.error("Window not rebuilt after the import: a live "
                          "change waits to be written")
                return
            self.relocalize(flush=False)
        try:
            for what, part in (("tray icon", tray), ("language and look", look),
                               ("axis roles", axes), ("window", window)):
                try:
                    part()
                except Exception:
                    log.exception("Showing the state after the import: %s "
                                  "failed", what)
        finally:
            self._error(_("Could not import"), body)

    def _open_log(self):
        """Open the session log in the default text editor."""
        if session_log.LOG_FILE.exists():
            Gtk.FileLauncher.new(Gio.File.new_for_path(
                str(session_log.LOG_FILE))).launch(self, None, None)

    def _open_log_folder(self):
        files.show_in_folder(self, session_log.LOG_FILE)
