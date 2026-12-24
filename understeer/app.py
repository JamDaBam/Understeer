"""Application entry point."""
import pathlib
import sys

from . import (APP_ICON, APP_ID, DATA_DIR, background, config, games, i18n, log,
               releases, trash, updates)
from .device import TuningGuard
from .ui.window import SwitchFollow, TunerWindow  # also selects the GTK version
from .i18n import _
from .ui import apply_offer, theme, toolkit_versions
from .ui.tray import Tray

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

# Our own symbolic icons. They must sit in an icon theme folder
# (icons/hicolor/scalable/apps); loose files are not recoloured by GTK.
ICON_DIR = DATA_DIR / "icons"
STYLE = pathlib.Path(__file__).resolve().parent / "ui" / "style.css"


class TunerApplication(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.FLAGS_NONE)
        # Which games run; kept here so a rebuilt window doesn't apply
        # their presets again.
        self.game_watch = games.StartWatch()
        # The one guard over writes to the tuning folder (device.TuningGuard),
        # shared by every window: what it holds (a failed value write, a
        # switch not settled) outlasts a rebuilt window and running in the
        # background. In this process only: gone when Understeer ends.
        self.tuning_guard = TuningGuard()
        # ... and what is known of the slot or menu switch it holds, with
        # it: followed and let go once, whatever window there is
        self.tuning_switch = SwitchFollow()
        # Before this start saves anything: was Understeer used here before?
        # Then a first start of a new version counts as an update.
        self.used_before = releases.was_used(config.CONFIG_DIR)
        self.start_hidden = False   # --background: no window, only the tray
        self.tray = Tray(APP_ICON, self._tray_texts, self._tray_open,
                         self.quit_all, presets=self._tray_presets,
                         apply_preset=self._tray_apply_preset,
                         bind_preset=self._tray_bind_preset)
        self.add_main_option(
            "background", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
            "Start without a window, in the background (used at login)", None)

    def do_handle_local_options(self, options):
        if options.contains("background"):
            self.start_hidden = True
            try:
                self.register(None)
            except GLib.Error:
                return -1
            if self.get_is_remote():
                return 0        # already running: leave it as it is
        return -1               # go on as usual

    def do_startup(self):
        Adw.Application.do_startup(self)
        display = Gdk.Display.get_default()
        if ICON_DIR.is_dir():
            Gtk.IconTheme.get_for_display(display).add_search_path(str(ICON_DIR))
        css = Gtk.CssProvider()
        css.load_from_path(str(STYLE))
        Gtk.StyleContext.add_provider_for_display(
            display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        theme.apply()           # colour scheme, theme, accent and corners
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *a: self.quit_all())
        self.add_action(quit_action)
        # A click on a notification (TunerWindow._desktop_notify())
        opened = Gio.SimpleAction.new("open-window", None)
        opened.connect("activate", lambda *a: self._tray_open(None))
        self.add_action(opened)
        # The button of a notification (ui/apply_offer.py)
        offered = Gio.SimpleAction.new(apply_offer.ACTION, GLib.VariantType.new("s"))
        offered.connect("activate", lambda _a, token: self._apply_offered(
            token.get_string()))
        self.add_action(offered)
        self.set_accels_for_action("app.quit", ["<Control>q"])
        background.refresh_autostart()      # e.g. the AppImage moved
        trash.expire()                      # older than trash.KEEP_DAYS
        self.update_tray()

    def do_activate(self):
        windows = self.get_windows()
        if windows:
            windows[0].show_again()
            return
        win = TunerWindow(application=self)
        if self.start_hidden and self.runs_in_background():
            self.start_hidden = False
            log.log.info("Started in the background")
            win.go_to_background(announce=False)
        else:
            win.present()

    # -- background ----------------------------------------------------------
    @staticmethod
    def runs_in_background():
        return bool(config.get_setting("background"))

    def update_tray(self):
        """The tray icon is shown exactly while running in the background
        is switched on, so the user always sees that Understeer runs."""
        if self.runs_in_background():
            self.tray.start()
        else:
            self.tray.stop()

    def _tray_texts(self):
        return {"title": "Understeer",
                "tooltip": _("Applies the presets of your games"),
                "open": _("Open Understeer"), "quit": _("Quit")}

    def _tray_open(self, token):
        windows = self.get_windows()
        if windows:
            windows[0].show_again(token)
        else:
            self.activate()

    def _main_window(self):
        windows = [w for w in self.get_windows() if hasattr(w, "apply_from_tray")]
        return windows[0] if windows else None

    def _tray_presets(self):
        """The tray menu: (name, key, active) per preset, (folder,
        [presets]) per folder."""
        win = self._main_window()
        active = win.active_preset if win is not None else None
        # Checked only once applied as confirmed; else a note at its name,
        # e.g. "waiting for Apply"
        checked, note = win.tray_preset_mark() if active is not None else (False, "")
        entries = []
        for folder, group in config.list_presets_by_folder():
            presets = [(f"{name} ({note})" if note and path == active else name,
                        str(path), checked and path == active)
                       for name, path in group]
            if folder is None:
                entries.extend(presets)
            else:
                entries.append((folder, presets))
        return entries

    def _tray_bind_preset(self):
        """At a click in the tray menu itself: what applying the preset is
        bound to (TunerWindow.bind_from_tray()), None without a window."""
        win = self._main_window()
        return win.bind_from_tray() if win is not None else None

    def _tray_apply_preset(self, key, bound=None):
        """bound: as _tray_bind_preset() gave it at the click, unchanged."""
        win = self._main_window()
        if win is not None:
            win.apply_from_tray(pathlib.Path(key), bound)

    def _apply_offered(self, token):
        win = self._main_window()
        if win is not None:
            win.apply_offered(token)

    def quit_all(self, restart=None):
        """Quit for real, also when running in the background; first
        offers to save unsaved changes of the active preset. restart: an
        AppImage to start once this one has ended, after an update."""
        def quit_now():
            if restart:
                log.log.info("Restarting %s", restart)
                updates.restart(restart)
            self._quit_now()

        windows = [w for w in self.get_windows() if hasattr(w, "confirm_quit")]
        if windows:
            windows[0].confirm_quit(quit_now)
        else:
            quit_now()

    def _quit_now(self):
        for win in self.get_windows():
            if hasattr(win, "shut_down"):
                win.shut_down()
        self.tray.stop()
        self.quit()


def main():
    # Started as "python3 -m understeer", GLib would call the program
    # "__main__.py", and the desktop shows that in notifications.
    GLib.set_prgname(APP_ID)
    GLib.set_application_name("Understeer")
    log.setup()
    config.migrate_config()
    i18n.set_language(config.get_text("language"))
    versions = toolkit_versions()
    log.log.info("GTK %s, Libadwaita %s, language %s, layout %s",
                 versions["GTK"], versions["Libadwaita"],
                 config.get_text("language") or "system",
                 config.get_text("layout") or "full")
    return TunerApplication().run(sys.argv)
