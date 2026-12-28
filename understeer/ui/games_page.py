"""The Games page: one tile per game with its cover and preset."""
import logging
import os
import pathlib

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .. import config, games, safe_files, steamgriddb, trash, updates
from ..i18n import _
from . import cover_search, files, layout, tasks
from . import look_prefs as prefs
from .handlers import weakly, while_open
from .live import CoverView
from .menus import menu_section
from .names import cap_row, full_name_tip, label_factory, name_label, short
from .selection import Selection

log = logging.getLogger("understeer.games")
START_SECONDS = 30      # how long to wait for a started game to be seen running


def _steam_appid(game):
    kind, _sep, appid = game["game"].partition(":")
    return appid if kind == "steam" else None


class GamesPage:
    """Builds and updates the Games page; `widget` is the page itself and
    `options` the cover settings shown in the preferences.

    Running games are reported by the window through set_running().
    """

    def __init__(self, window):
        self.window = window
        # With the state games.json was read in: what is read from a file
        # that can't be used is never saved (config.save_games())
        self.games, self.loaded = config.read_games()
        self.running = set()
        self.replaced = False       # the window made a new page (language, import)
        self.retired = False        # ... and nothing changes from this one (retire())
        self._downloading = set()   # ids of games whose cover is being fetched
        self._failed = set()        # ... or that had no cover online
        self._search = None         # counts of a search the user started
        self._starting = None       # id of the game just started (_launch())
        self._start_timer = 0       # ... until it runs or this ends
        self._start_buttons = {}    # {id: the button of its tile}
        self._shortcuts = []        # games.steam_shortcuts(), if of use here
        roots = games.steam_roots()
        log.info("Steam installations: %s", ", ".join(map(str, roots)) or "none")
        for root in roots:
            log.info("Steam libraries in %s: %s", root,
                     ", ".join(map(str, games.library_folders(root))))
        log.info("%d games set up, cover downloads %s", len(self.games),
                 "on" if config.get_setting("download_covers", False) else "off")

        scroll, column = layout.scroll_page()
        column.add_css_class("games")
        self.selection = Selection(
            _("Delete"), lambda: self.refresh(),
            lambda ids: self._remove_games(
                [g for g in self.games if g["game"] in set(ids)]))
        # Spaced as on the Presets page, so the buttons stay in place
        buttons = Gtk.Box(spacing=6)
        buttons.append(self.window._trash_button("game"))
        buttons.append(self.selection.button)
        layout.section(column, _("Games"),
                       _("Give each game a preset. While Understeer is open, it "
                         "applies the preset as soon as the game starts."), buttons)
        self.flow = layout.tile_grid(2, 8)
        column.append(self.flow)

        # Shown in the preferences, not on the page.
        options = self.options = Adw.PreferencesGroup(title=_("Covers"))
        self.download_row = layout.SwitchRow(
            title=_("Download Missing Covers"),
            subtitle=_("Steam games from Steam, other games from SteamGridDB "
                       "if an API key is entered below. When off, Understeer "
                       "uses only the pictures already on this computer."))
        self.download_row.set_active(bool(config.get_setting("download_covers", False)))
        self.search_btn = Gtk.Button(icon_name="view-refresh-symbolic",
                                     valign=Gtk.Align.CENTER)
        self.search_btn.add_css_class("flat")
        self.search_btn.set_tooltip_text(_("Search missing covers now"))
        self.search_btn.set_sensitive(self.download_row.get_active())
        self.search_btn.connect("clicked", weakly(self, lambda self, b: self.search_covers()))
        self.download_row.add_suffix(self.search_btn)
        self.download_row.connect("notify::active",
                                  weakly(self, GamesPage._on_download_toggled))
        options.add(self.download_row)

        self.key_entry = cover_search.KeyRow(self.window._notify,
                                             self._on_key_accepted)
        self.key_row = self.key_entry.row
        get_key = Gtk.Button(icon_name="web-browser-symbolic", valign=Gtk.Align.CENTER)
        get_key.add_css_class("flat")
        get_key.set_tooltip_text(_("Get a free API key on SteamGridDB"))
        get_key.connect("clicked", lambda b: cover_search.open_key_page(window))
        self.key_row.add_suffix(get_key)
        options.add(self.key_row)

        self.widget = self.selection.page(scroll)
        self.refresh()

    # -- state ---------------------------------------------------------------
    def set_running(self, running):
        """Ids of running games that are on this page."""
        if self._starting in running:
            self._end_start()
        if running != self.running:
            self.running = set(running)
            self.refresh()

    def reload(self):
        """Read games.json again, e.g. once renaming a preset wrote it.
        Never for a page retired (retire())."""
        if self._retired("read again"):
            return
        self.games, self.loaded = config.read_games()

    def retire(self):
        """The window made a new page (language, import): from this one
        nothing changes any more, whatever still calls it (the Undo of a
        message, a download finishing, a dialog left open, a callback
        late): no games saved, nothing put in or taken from the bin, no
        picture copied or deleted, no download started, no setting saved.
        Its games may be older than what is stored now; read again, they
        would be saved over what the new page holds: they never are, it
        isn't undone. A key typed and still waiting for its timer is
        saved now (KeyRow.settle(): a refusal or a conflict told, but
        SteamGridDB not asked, the key not told as saved, no covers
        searched with it); then nothing more of its key row, and the key
        row of a cover search left open saves, checks and tells nothing
        either, and downloads no cover. Once only."""
        if self.retired:
            return
        self.retired = self.replaced = True
        self.loaded = config.UNUSABLE
        self._search = None
        self.key_entry.settle()
        log.info("Games page replaced: nothing changes from the one before")

    def _retired(self, what):
        """Whether this page is retired (retire()): then what was asked
        isn't done, only logged."""
        if self.retired:
            log.info("Not done from a Games page replaced: %s", what)
        return self.retired

    def _write_games(self, automatic=False):
        """config.save_games() of the games here; never from a page
        retired (retire())."""
        if self._retired("save the games"):
            return False
        return config.save_games(self.games, self.loaded, automatic)

    def _copy(self):
        """The games as they are, to go back to if saving a change fails
        (_put_back()): each game with what it holds now."""
        return [(g, dict(g)) for g in self.games]

    def _put_back(self, before):
        """The games as they were (_copy()): the same game objects, so
        whoever holds one (a tile, a download, a cover search) still holds
        a listed game, with what it held then."""
        for game, held in before:
            game.clear()
            game.update(held)
        self.games = [game for game, _held in before]

    def _listed(self, game):
        """Whether game is one of the games here, this very object: one
        held from before the games were read again, or one deleted, is
        not, even if it holds the same."""
        return any(g is game for g in self.games)

    def _can_save(self, automatic=False):
        """Whether games.json can be saved now: checked before anything
        changes (the games, the bin, pictures). If not, told
        (_not_saved()), and nothing is to change. Never for a page retired
        (retire()): nothing told, nothing read again."""
        if self._retired("change the games"):
            return False
        if config.games_writable(self.loaded, automatic):
            return True
        self._not_saved(automatic=automatic)
        return False

    def _save(self, before=None, automatic=False, partly=None):
        """Save the games, changed from before (_copy()); whether they
        were written. If not: _not_saved(before, automatic, partly)."""
        if self._write_games(automatic):
            self.loaded = config.OK
            return True
        self._not_saved(before, automatic, partly)
        return False

    def _not_saved(self, before=None, automatic=False, partly=None):
        """games.json wasn't written. Read again when it was read while it
        couldn't be used or was missing and is otherwise now (repaired,
        removed or made meanwhile): the games are read again from it, the
        only way to go on; the change isn't made again. Not when it is as
        it was read (e.g. still missing, writing failed): then, as else,
        the games go back to before, if given (_put_back()). A file that
        can't be used now is held as such: once repaired, the games are
        read again before any change is saved. The tiles are built again;
        told unless automatic. partly: what was done all the same, told
        instead of the plain message; then nothing is read again now.
        Nothing for a page retired (retire()): it isn't read again."""
        if self._retired("read again after not saving"):
            return
        games, state = config.read_games()
        reread = self.loaded != config.OK \
            and state not in (config.UNUSABLE, self.loaded) and partly is None
        if reread:
            self.games, self.loaded = games, state
            log.info("Games read again from %s: %d", config.GAMES_FILE.name,
                     len(games))
        else:
            if before is not None:
                self._put_back(before)
            if state == config.UNUSABLE:
                self.loaded = config.UNUSABLE
        GLib.idle_add(lambda: self.refresh() and False)
        if automatic:
            return
        name = config.GAMES_FILE.name
        if reread:
            text = _("Not saved: {file} changed meanwhile and was read again. "
                     "Please make the change again.")
        else:
            text = partly or _("Not saved: {file} couldn't be written.")
        self.window._notify(text.format(file=name))

    def _on_download_toggled(self, row, _param):
        active = row.get_active()
        if prefs.restoring(row) or self._retired("save cover downloads"):
            return
        if not config.set_setting("download_covers", active or None):
            # Not saved: shown as it is stored, which is what counts
            prefs.show_stored(row, bool(config.get_setting("download_covers",
                                                           False)))
            return
        self.search_btn.set_sensitive(active)
        log.info("Cover downloads %s", "on" if active else "off")
        if active:
            self.search_covers()

    def _on_key_accepted(self):
        if self._retired("search covers with the key"):
            return
        self._failed.clear()                # may find more now
        if config.get_setting("download_covers", False):
            self.refresh()

    def key_changed(self):
        """The cover search saved a key: shown, unless a key typed here
        waits (KeyRow.saved_elsewhere())."""
        self.key_entry.saved_elsewhere()

    # -- tiles ---------------------------------------------------------------
    def _what_shows(self, presets):
        """What the tiles show of presets (config.read_presets()) and the
        games: the same games, as objects (a tile holds its game), with the
        same in them."""
        return ([(p.folder, p.name, p.path) for p in presets],
                [(id(g), self._relevant(g)) for g in self.games],
                set(self.running))

    def presets_changed(self, presets):
        """The presets are shown anew: the tiles here only if they would
        show something else, not e.g. once another preset is active."""
        if self._what_shows(presets) != self._shown:
            self.refresh(presets)

    def refresh(self, presets=None):
        """Build all tiles anew. presets: config.read_presets(), if just
        read; else the files are read here."""
        if presets is None:
            presets = config.read_presets()
        self._shown = self._what_shows(presets)
        self._shown_games = list(self.games)    # kept, so no id() is used again
        self.flow.remove_all()
        self._start_buttons = {}
        self._shortcuts = (games.steam_shortcuts() if any(
            _steam_appid(g) is None for g in self.games) else [])
        self.selection.available([g["game"] for g in self.games])
        add = layout.dashed_tile("list-add-symbolic", _("Add Game…"),
                                 clicked=weakly(self, GamesPage._ask_game))
        add.set_sensitive(not self.selection.active)
        self.flow.append(add)
        # In the order of the menus, a preset in a folder as "Folder – Name";
        # both cut on their own, so a long folder can't hide the name
        choices = [(_("{folder} – {name}").format(folder=short(folder, 20),
                                                  name=short(name, 28))
                    if folder else short(name, 48), path, name)
                   for folder, group in config.list_presets_by_folder(presets=presets)
                   for name, path in group]
        for game in self.games:
            self.flow.append(self.selection.wrap(
                self._game_tile(game, choices), game["game"]))
        self._update_start_buttons()

    def _cover_file(self, game):
        """The picture to show: chosen by the user, else Steam's cover."""
        path = config.game_cover_path(game)
        appid = _steam_appid(game)
        if path is None and appid:
            path = games.find_cover(appid, config.COVER_DIR)
        return path

    def _cover(self, game, path):
        """The picture at path (_cover_file()), or why there is none."""
        # Not by itself while the window holds them back (after an import
        # stopped partway, until the user asks for covers: search_covers())
        if path is None and not self.window._covers_held \
                and config.get_setting("download_covers", False) \
                and self._can_download(game):
            self._download(game)
        if path is not None:
            child = Gtk.Picture.new_for_filename(str(path))
            child.set_content_fit(Gtk.ContentFit.COVER)
            child.set_can_shrink(True)
        else:
            child = self._placeholder(game)
        cover = CoverView(child)                # portrait, like Steam's library
        cover.add_css_class("game-cover")
        return cover

    def _placeholder(self, game):
        """Empty cover that tells whether a cover is being searched."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.add_css_class("cover-placeholder")
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                        valign=Gtk.Align.CENTER, vexpand=True)
        if game["game"] in self._downloading:
            icon = Gtk.Spinner(spinning=True, width_request=32, height_request=32)
            text = _("Searching for a cover…")
        else:
            icon = Gtk.Image.new_from_icon_name("applications-games-symbolic")
            icon.set_pixel_size(48)
            text = (_("No cover found online") if game["game"] in self._failed
                    else _("No cover"))
        icon.set_halign(Gtk.Align.CENTER)
        label = Gtk.Label(label=text, wrap=True, justify=Gtk.Justification.CENTER,
                          max_width_chars=10)
        label.add_css_class("cover-status")
        inner.append(icon)
        inner.append(label)
        box.append(inner)
        return box

    def _game_menu(self, game, cover):
        """The ⋮ button on a cover (_cover_file()): picture and remove
        actions."""
        group = Gio.SimpleActionGroup()

        def add(name, callback):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", weakly(self, lambda self, a, p: callback(self)))
            group.add_action(action)

        add("choose-cover", lambda self: self._choose_cover(game))
        add("remove-cover", lambda self: self._remove_cover(game))
        add("find-cover", lambda self: self.search_covers([game]))
        add("steamgriddb", lambda self: cover_search.CoverSearch(self, game))
        add("program", lambda self: self._ask_program(game))
        add("shortcut", lambda self: self._ask_shortcut(game, games.steam_shortcuts()))
        add("remove", lambda self: self._remove_games([game]))

        button = Gtk.MenuButton(icon_name="view-more-symbolic",
                                halign=Gtk.Align.END, valign=Gtk.Align.START)
        menu = Gio.Menu()
        pictures = menu_section(button, "pictures")
        pictures.append(_("Choose Picture…"), "game.choose-cover")
        if config.game_cover_path(game) is not None:
            pictures.append(_("Use Steam Cover") if _steam_appid(game)
                            else _("Remove Picture"), "game.remove-cover")
        elif cover is None and self._can_download(game):
            pictures.append(_("Download Cover"), "game.find-cover")
        pictures.append(_("Search SteamGridDB…"), "game.steamgriddb")
        menu.append_section(None, pictures)
        if _steam_appid(game) is None:
            menu.append(_("Change Program…"), "game.program")
        if _steam_appid(game) is None and self._shortcuts:
            menu.append(_("Choose Steam Entry…"), "game.shortcut")
        menu.append(_("Delete Game"), "game.remove")

        button.set_menu_model(menu)
        # Only the button on the picture is dark: with the class on the
        # MenuButton its menu got it too, see-through and without the
        # colours of the theme
        button.get_first_child().add_css_class("osd")
        button.add_css_class("circular")
        button.set_margin_top(6)
        button.set_margin_end(6)
        button.set_tooltip_text(_("Picture and More"))
        button.insert_action_group("game", group)
        return button

    def _game_tile(self, game, presets):
        running = game["game"] in self.running
        tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                       css_classes=["card", "tile", "game-tile"])
        if running:
            tile.add_css_class("running")

        cover = self._cover_file(game)      # once: it looks through Steam's files
        overlay = Gtk.Overlay()
        overlay.set_child(self._cover(game, cover))
        if not self.selection.active:           # a check mark is there then
            overlay.add_overlay(self._game_menu(game, cover))
        can_start = (games.start_uri(game) is not None
                     or _steam_appid(game) is None and bool(self._shortcuts))
        if running and not can_start:           # else the start button says so
            badge = Gtk.Label(label=_("Running"), halign=Gtk.Align.START,
                              valign=Gtk.Align.START)
            badge.add_css_class("running-badge")
            overlay.add_overlay(badge)
        tile.append(overlay)

        name = name_label(Gtk.Label(label=game["name"], xalign=0, hexpand=True),
                          lines=2, chars=8)
        full_name_tip(name, game["name"], 16)
        name.add_css_class("heading")
        # A pencil next to the name, as at presets and folders
        rename = Gtk.Button(icon_name="document-edit-symbolic",
                            valign=Gtk.Align.CENTER,
                            tooltip_text=_("Change the name shown for this game"))
        rename.add_css_class("flat")
        rename.connect("clicked", weakly(self, lambda self, b: self._ask_rename(game)))
        head = Gtk.Box(spacing=4)
        head.append(name)
        if not self.selection.active:
            head.append(rename)
        tile.append(head)

        files = [path.name for _l, path, _n in presets]
        choose = Gtk.DropDown.new_from_strings(
            [_("No Preset")] + [label for label, _p, _n in presets])
        # The list shows "Folder – Name", the tile only the name, ending in
        # "…" if long: else the longest would make every tile as wide
        choose.set_factory(label_factory(
            [_("No Preset")] + [name for _l, _p, name in presets], chars=12))
        choose.set_list_factory(label_factory(in_list=True))
        choose.set_tooltip_text(_("Preset for this game"))
        if game["preset"] in files:
            choose.set_selected(files.index(game["preset"]) + 1)
        choose.connect("notify::selected", weakly(self, lambda self, d, _p:
                       self._set_preset(game, files[d.get_selected() - 1]
                                        if d.get_selected() else None)))
        tile.append(choose)

        auto = Gtk.CheckButton(label=_("Auto-apply"), active=game["auto"])
        auto.set_tooltip_text(_("Apply the preset as soon as the game starts"))
        auto.connect("toggled", weakly(
            self, lambda self, c: self._set_auto(game, c.get_active())))
        tile.append(auto)
        if can_start:
            # What it says and its colour: _update_start_buttons(). At the
            # bottom, so all line up also beside a name of two lines
            start = Gtk.Button(vexpand=True, valign=Gtk.Align.END)
            start.connect("clicked", weakly(self, lambda self, b: self._start(game)))
            self._start_buttons[game["game"]] = start
            tile.append(start)
        return tile

    # -- starting --------------------------------------------------------------
    def _start_blocked(self):
        """Why no game can be started now, None if one can: only one at a
        time, so not while a game here starts or runs."""
        for game in self.games:
            if game["game"] in self.running:
                return _("“{name}” is running. Close it before you start "
                         "a game.").format(name=short(game["name"]))
        for game in self.games:
            if game["game"] == self._starting:
                return _("“{name}” is being started").format(name=short(game["name"]))
        return None

    def _needs_entry(self, game):
        """Whether the entry of game in Steam has yet to be chosen, or is
        gone: only for a game not from Steam."""
        return _steam_appid(game) is None and game.get("shortcut") not in [
            s.appid for s in self._shortcuts]

    def _update_start_buttons(self):
        """Start, Starting… and Running, in this order, on the button of a
        game; those of the others are greyed out meanwhile. Set Up… as long
        as its entry in Steam isn't chosen: that is possible at any time."""
        blocked = self._start_blocked()
        set_up = {g["game"] for g in self.games if self._needs_entry(g)}
        for game_id, button in self._start_buttons.items():
            # Like Apply on a preset, or green like the frame of the tile
            label, css, tip = _("Start"), ["suggested-action"], blocked
            usable = blocked is None
            if game_id in self.running:
                label, css = _("Running"), ["game-running"]
            elif game_id == self._starting:
                label = _("Starting…")
            elif game_id in set_up:
                label, css, usable = _("Set Up…"), [], True
                tip = _("Choose which game in Steam this is, to start it from here")
            button.set_label(label)
            button.set_css_classes(css)
            button.set_tooltip_text(tip or _("Start this game with Steam"))
            button.set_sensitive(usable and not self.selection.active)

    def _end_start(self):
        """The game started runs, didn't start or wasn't seen in time."""
        if self._start_timer:
            GLib.source_remove(self._start_timer)
        self._starting, self._start_timer = None, 0
        self._update_start_buttons()

    def _start(self, game):
        """Start game with Steam. One not from Steam needs the entry it has
        there: until it is chosen, and once it is gone, this only asks for
        it. Its preset is applied when the game is seen running, as always."""
        if _steam_appid(game) is None:
            self._shortcuts = games.steam_shortcuts()   # maybe changed since
            self._update_start_buttons()
            if self._needs_entry(game):
                self._ask_shortcut(game, self._shortcuts)
                return
        if self._start_blocked() is None:
            self._launch(game)

    def _launch(self, game):
        """Hand the start over to Steam. Whether the game comes up isn't
        known here (e.g. a launcher of its own opens first): until it is
        seen running, for START_SECONDS at most, no game can be started."""
        game_id, uri = game["game"], games.start_uri(game)
        if uri is None:
            return
        log.info("Starting %s: %s", game["name"], uri)

        def not_seen():
            log.info("%s not seen running %d s after its start", game["name"],
                     START_SECONDS)
            self._start_timer = 0       # it ends by itself
            self._end_start()
            return GLib.SOURCE_REMOVE

        def done(_source, result):
            try:
                Gio.AppInfo.launch_default_for_uri_finish(result)
            except GLib.Error as e:
                log.warning("Could not start %s: %s", game["name"], e.message)
                if self._starting == game_id:
                    self._end_start()
                self.window._notify(_("Could not start “{name}”: Steam could "
                                      "not be opened.").format(name=short(game["name"])))

        self.window._game_watch.forget(game_id)     # its preset is applied again
        self._starting = game_id
        self._start_timer = GLib.timeout_add_seconds(START_SECONDS, not_seen)
        self._update_start_buttons()
        # Steam, if it isn't open yet, gets nothing of the AppImage's own
        context = self.window.get_display().get_app_launch_context()
        outside = updates.outside_environment()
        for name, value in os.environ.items():
            if name not in outside:
                context.unsetenv(name)
            elif outside[name] != value:
                context.setenv(name, outside[name])
        Gio.AppInfo.launch_default_for_uri_async(uri, context, None, done)

    def _ask_shortcut(self, game, found):
        """Let the user choose which of found (games.steam_shortcuts()) is
        game, those of the same name first. Starts nothing."""
        if not found:
            self.window._notify(_("Steam has no entry for “{name}”. Add it there "
                                  "as a non-Steam game first.").format(
                                      name=short(game["name"])))
            return
        same = game["name"].strip().casefold()
        found = sorted(found, key=lambda s: s.name.strip().casefold() != same)
        body = _("Which game in Steam is “{name}”? Understeer remembers "
                 "your choice.").format(name=short(game["name"]))
        if game.get("shortcut") and game["shortcut"] not in [s.appid for s in found]:
            body = _("The entry chosen before is no longer in Steam.") + " " + body
        listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listbox.add_css_class("boxed-list")
        for shortcut in found:
            row = cap_row(Adw.ActionRow(
                title=shortcut.name, activatable=True, use_markup=False,
                subtitle=_("Same name") if shortcut.name.strip().casefold() == same
                else ""))
            row.shortcut = shortcut
            listbox.append(row)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                    propagate_natural_height=True,
                                    max_content_height=320)
        scroll.set_child(listbox)
        dialog = Adw.AlertDialog(heading=_("Choose Steam Entry"), body=body)
        dialog.set_extra_child(scroll)
        dialog.add_response("cancel", _("Cancel"))

        def on_row(_listbox, row):
            dialog.close()
            self._set_shortcut(game, row.shortcut)

        while_open(dialog, listbox, "row-activated", on_row)
        dialog.present(self.window)

    def _set_shortcut(self, game, shortcut):
        """Remember the entry of game in Steam."""
        if not self._listed(game) or not self._can_save():
            return
        before = self._copy()
        log.info("Steam entry of %s set to %s (%d)", game["name"],
                 shortcut.name, shortcut.appid)
        game["shortcut"] = shortcut.appid
        if self._save(before):
            self.refresh()

    def _set_preset(self, game, preset):
        if not self._can_save():
            return
        before = self._copy()
        log.info("Preset of %s set to %s", game["name"], preset)
        game["preset"] = preset
        self._save(before)

    def _set_auto(self, game, auto):
        if not self._can_save():
            return
        before = self._copy()
        log.info("Auto-apply for %s %s", game["name"], "on" if auto else "off")
        game["auto"] = auto
        self._save(before)

    @staticmethod
    def _relevant(game):
        """What of a game counts when games.json is read back."""
        return (game["game"], game["name"], game["preset"], game["auto"],
                game.get("cover"), game.get("steamgriddb"), game.get("shortcut"))

    def _prepare_games(self, games):
        checked = [trash.check_game(game) for game in games]
        return config.prepare_games(checked), [self._relevant(game) for game in checked]

    def _confirm_trash_save(self, intended, expected):
        """Use the best readable games-list state, even after a write error."""
        listed, state = config.read_games()
        confirmed = (state == config.OK
                     and [self._relevant(game) for game in listed] == expected)
        if confirmed:
            self.games = intended
        elif state in (config.OK, config.MISSING):
            self.games = listed
        self.loaded = state
        return confirmed

    @staticmethod
    def _trash_paths(paths):
        return _("Copies may remain in the trash folder: {files}.").format(
            files=", ".join(path.name for path in paths))

    def _refresh_trash_change(self):
        GLib.idle_add(lambda: self.refresh() and False)
        self.window._trash_changed()

    def _remove_games(self, removed):
        """Prepare the exact remaining list, then publish and confirm its copies."""
        if self._retired("delete games"):
            return
        removed = [game for game in removed if self._listed(game)]
        if not removed or not self._can_save():
            return

        prepared = []
        reserved = set()
        for game in removed:
            try:
                plan = trash.prepare_game(game, reserved)
            except trash.CoverError as e:
                self.window._error(_("Could not delete game"), str(e))
                return
            except (trash.Error, OSError, ValueError, TypeError, RecursionError, MemoryError) as e:
                self.window._error(_("Could not delete game"), str(e))
                break
            prepared.append((game, plan))
            reserved.add(plan.item_id)
        if not prepared:
            return

        removed_objects = {id(game) for game, _plan in prepared}
        removed_ids = {game["game"] for game, _plan in prepared}
        remaining = [game for game in self.games if id(game) not in removed_objects]
        try:
            data, expected = self._prepare_games(remaining)
            if len(removed_ids) != len(prepared) or removed_ids.intersection(
                    game_id for game_id, *_fields in expected):
                raise trash.Error("a game ID is listed more than once")
            for _game, plan in prepared:
                plan.verify_source()
        except (trash.Error, OSError, ValueError, TypeError, RecursionError, MemoryError) as e:
            self.window._error(_("Could not delete game"), str(e))
            return

        copies = []
        paths = []
        for game, plan in prepared:
            result = trash.publish_game(plan)
            if result.state is not trash.GameState.COPIED:
                paths.extend(result.left)
                text = str(result.error) if result.error is not None else _(
                    "The game could not be put in the trash.")
                if paths:
                    text += " " + self._trash_paths(paths)
                self._refresh_trash_change()
                self.window._error(_("Could not delete game"), text)
                return
            copies.append((game, result))
            paths.extend(result.reference.seen)
        try:
            for _game, copy in copies:
                copy.verify()
                if copy.original is not None:
                    copy.original.verify()
        except (OSError, MemoryError) as e:
            self._refresh_trash_change()
            self.window._error(_("Deletion Not Confirmed"),
                               f"{e}. {self._trash_paths(paths)}")
            return

        saved = config.save_prepared_games(data, self.loaded)
        confirmed = self._confirm_trash_save(remaining, expected)
        if not saved or not confirmed:
            self._refresh_trash_change()
            self.window._notify(_("Deletion not confirmed in {file}. {copies}").format(
                file=config.GAMES_FILE.name, copies=self._trash_paths(paths)))
            return

        shared = {}
        try:
            for _game, copy in copies:
                copy.verify()
                if copy.original is not None:
                    copy.original.verify()
                if copy.cover is not None:
                    shared.setdefault(copy.cover, []).append(copy)
        except (OSError, MemoryError) as e:
            self._refresh_trash_change()
            self.window._error(_("Deletion Not Confirmed"), _(
                "The games are no longer listed. Their original pictures were "
                "left in place where available, and no Undo was offered: {why}").format(why=e))
            return

        used = {game.get("cover") for game in self.games}
        kept = []
        for path, dependent in shared.items():
            if path.name in used:
                kept.append(path.name)
                continue
            try:
                for copy in dependent:
                    copy.verify()
                if not self._confirm_trash_save(remaining, expected):
                    raise trash.Error("the saved games list changed before picture cleanup")
                dependent[0].original.remove()
            except (OSError, MemoryError) as e:
                self._refresh_trash_change()
                self.window._error(_("Deletion Not Confirmed"), _(
                    "Picture cleanup stopped at {file}: {why}").format(file=path.name, why=e))
                return

        self._refresh_trash_change()
        undo = [copy.reference for _game, copy in copies]
        text = (_("“{name}” deleted").format(name=short(copies[0][0]["name"]))
                if len(undo) == 1 else _("Games deleted: {n}").format(n=len(undo)))
        if kept:
            text += " " + _("Pictures still used by other games were kept: {files}.").format(
                files=", ".join(kept))

        def run_undo():
            pending = tuple(undo)
            undo.clear()
            for index, reference in enumerate(pending):
                if not self.restore(reference):
                    if index:
                        self.window._notify(_("Restored {n} of {total} games.").format(
                            n=index, total=len(pending)))
                    break

        self.window._notify(text, _("Undo"), run_undo)

    def restore(self, item):
        """Restore the concrete selection and clean up only after readback."""
        if self._retired("restore a game") or not self._can_save():
            return False
        back = None
        try:
            for current in self.games:
                trash.check_game(current)
            found = trash.read_game(item, self.games)
            game = found.game
            listed, state = config.read_games()
            if state == config.UNUSABLE:
                raise trash.Error("the stored games list could not be read")
            if any(other["game"] == game["game"] for other in listed):
                raise trash.Error("the game is there already")
            destination = trash.cover_restore_destination(found)
            if destination is not None:
                game["cover"] = destination.name
            intended = sorted([*self.games, game], key=lambda entry: entry["name"].lower())
            data, expected = self._prepare_games(intended)
            if destination is not None:
                back = trash.copy_cover_back(found, destination)
                back.verify()
            found.reference.verify()
        except trash.CoverUnconfirmed as e:
            self._refresh_trash_change()
            self.window._error(_("Could not restore game"), _(
                "{why} It may be at “{path}”, and stays there.").format(
                    why=e.strerror, path=e.path))
            return False
        except (trash.Error, OSError, ValueError, TypeError, RecursionError, MemoryError) as e:
            text = str(e)
            if back is not None:
                self._refresh_trash_change()
                text += " " + _("A copy of the picture may remain at “{path}”.").format(
                    path=back.path)
            self.window._error(_("Could not restore game"), text)
            return False

        saved = config.save_prepared_games(data, self.loaded)
        confirmed = self._confirm_trash_save(intended, expected)
        if not saved or not confirmed:
            self._refresh_trash_change()
            text = _("Restore not confirmed in {file}. The trash was left untouched.").format(
                file=config.GAMES_FILE.name)
            if back is not None:
                text += " " + _("A copy of the picture may remain at “{path}”.").format(
                    path=back.path)
            self.window._notify(text)
            return False

        try:
            if back is not None:
                back.verify()
            found.reference.verify()
            if not self._confirm_trash_save(intended, expected):
                raise trash.Error("the saved games list changed before trash cleanup")
        except (trash.Error, OSError, MemoryError) as e:
            self._refresh_trash_change()
            self.window._error(_("Restore Not Confirmed"), _(
                "The restored game or its copies could not be confirmed. "
                "The trash was left untouched: {why}").format(why=e))
            return False

        result = trash.drop_item(found)
        self._refresh_trash_change()
        text = None
        name = short(game["name"])
        if result is trash.Removal.KEPT:
            try:
                found.reference.verify()
            except (OSError, MemoryError):
                text = _("“{name}” is back. Trash cleanup could not be confirmed.").format(
                    name=name)
            else:
                text = _("“{name}” is back, and in the trash as well").format(name=name)
        elif result is trash.Removal.PARTIAL:
            text = _("“{name}” is back. The trash picture was removed, "
                     "but cleanup of the entry could not be confirmed.").format(name=name)
        if found.cover_missing:
            text = (f"{text} " + _("Its picture was missing in the trash.")
                    if text else _("“{name}” is back without its picture: it was "
                                   "missing in the trash").format(name=name))
        if text is not None:
            GLib.idle_add(lambda: self.window._notify(text) and False)
        return True

    def _ask_rename(self, game):
        entry = Adw.EntryRow(title=_("Name"), text=game["name"],
                             activates_default=True)
        self.window._name_dialog(
            _("Rename Game"), _("Only the name shown in Understeer changes; "
                                "the game is found as before."),
            [entry], _("Rename"), lambda: self._rename(game, entry.get_text()),
            entry, _("Enter a name for the game."))
        entry.select_region(0, -1)

    def _rename(self, game, name):
        name = " ".join(name.split())
        if not name or name == game["name"] or not self._can_save():
            return
        before = self._copy()
        log.info("Game %s renamed to %r", game["game"], name)
        game["name"] = name
        self.games.sort(key=lambda g: g["name"].lower())
        if self._save(before):
            self.refresh()

    def _add(self, game_id, name, steamgriddb_id=None):
        if any(g["game"] == game_id for g in self.games) or not self._can_save():
            return
        before = self._copy()
        log.info("Added game %s (%s)%s", name, game_id,
                 f", SteamGridDB {steamgriddb_id}" if steamgriddb_id else "")
        game = {"game": game_id, "name": name, "preset": None, "auto": True}
        if steamgriddb_id:
            game["steamgriddb"] = steamgriddb_id
        self.games.append(game)
        self.games.sort(key=lambda g: g["name"].lower())
        if self._save(before):
            self.refresh()

    def _change_program(self, game, game_id):
        """Recognise game (not from Steam) by another program from now on,
        e.g. by its launcher. One that runs already doesn't count as
        started: its preset isn't written while the user only sets this up."""
        old = game["game"]
        if game_id == old or not self._listed(game):
            return
        other = next((g for g in self.games if g["game"] == game_id), None)
        if other is not None:
            self.window._notify(_("“{name}” already uses this program").format(
                name=short(other["name"])))
            return
        if not self._can_save():
            return
        before = self._copy()
        game["game"] = game_id
        if not self._save(before):
            return
        log.info("Program of %s changed from %s to %s", game["name"], old, game_id)
        if self._starting == old:
            self._end_start()
        try:
            active = games.is_running(game_id, games.running_games())
        except OSError as e:
            log.warning("Could not look for running games: %s", e)
            active = False
        watch = self.window._game_watch
        watch.replace(old, game_id, active)
        self.running = watch.shown()
        self.refresh()

    # -- own pictures --------------------------------------------------------
    def _choose_cover(self, game):
        dialog = files.file_dialog(
            _("Picture for {game}").format(game=short(game["name"])),
            _("Pictures"), pictures=True)
        dialog.open(self.window, None,
                    lambda d, result: self._cover_chosen(game, d, result))

    def _cover_chosen(self, game, dialog, result):
        path = files.chosen_path(dialog.open_finish, result)
        if path is not None:                    # else cancelled
            self.set_cover(game, path)

    def set_cover(self, game, path, quiet=False, steamgriddb=None):
        """Use the picture at path for game; returns whether it worked.
        quiet: found by itself (a download), nothing told; also not that
        games.json can't be saved, which stops it before the picture is
        copied (_can_save()). steamgriddb: the game's SteamGridDB id,
        kept with the picture. Never from a page retired (retire())."""
        if self._retired("set a picture"):
            return False
        try:
            Gdk.Texture.new_from_filename(path)
        except GLib.Error as e:
            log.warning("Picture %s for %s can't be shown: %s", path,
                        game["name"], e.message)
            if not quiet:
                self.window._notify(_("This picture can't be opened"))
            return False
        if not self._listed(game):
            # Held from before the games were read again, or deleted: the
            # picture would go to no game (checked before any file changes)
            log.info("Picture for %s not set: that game isn't listed here "
                     "(any more)", game["name"])
            if not quiet:
                self.window._notify(_("Could not save the picture"))
            return False
        if not self._can_save(automatic=quiet):
            return False
        try:
            # Under a new name: the old picture stays until this is saved
            new, new_seen = config.copy_game_cover(game, path)
        except OSError as e:
            log.warning("Could not copy picture %s: %s", path, e)
            if not quiet:
                self.window._notify(_("Could not save the picture"))
            return False
        before = self._copy()
        old = config.game_cover_path(game)
        old_seen = safe_files.file_seen(old) if old is not None else None
        game["cover"] = new.name
        if steamgriddb is not None:
            game["steamgriddb"] = steamgriddb
        if not self._write_games(quiet):
            # The game as before, with its old picture; the copy made here
            # goes again if it is still the one made (else kept, and told)
            left = not config.delete_game_cover(
                new, [held for _g, held in before], new_seen)
            self._not_saved(before, quiet, partly=_(
                "Not saved: {file} couldn't be written. A copy of the picture "
                "was left in the folder of pictures.") if left else None)
            return False
        self.loaded = config.OK
        log.info("Picture for %s set from %s", game["name"], path)
        if old is not None and old != new:
            config.delete_game_cover(old, self.games, old_seen)
        self.refresh()
        return True

    def _remove_cover(self, game):
        """Forget the picture chosen for game. Its file goes only once
        games.json is saved without it; if not, both stay as they were."""
        if self._retired("remove a picture") or not self._listed(game) \
                or not self._can_save():
            return
        before = self._copy()
        old = config.game_cover_path(game)
        old_seen = safe_files.file_seen(old) if old is not None else None
        game.pop("cover", None)
        if not self._save(before):
            return
        log.info("Picture for %s removed", game["name"])
        if old is not None:     # unless it changed meanwhile
            config.delete_game_cover(old, self.games, old_seen)
        self.refresh()

    # -- downloaded covers ---------------------------------------------------
    @staticmethod
    def _can_download(game):
        """Steam games always; others only through SteamGridDB."""
        return bool(_steam_appid(game) or cover_search.saved_key())

    def search_covers(self, which=None):
        """Download missing covers and report the result.

        Started by the user (switch, refresh button or tile menu), so it
        always says what happens, also when there is nothing to search.
        Asked for, so covers are downloaded by themselves again too, if
        the window held them back (_covers_held). Never from a page
        retired (retire()).
        """
        if self._retired("search covers"):
            return
        if self.window._covers_held:
            self.window._covers_held = False
            log.info("Cover downloads asked for: they start by themselves again")
        which = self.games if which is None else which
        missing = [g for g in which if self._cover_file(g) is None]
        possible = [g for g in missing if self._can_download(g)]
        if not missing:
            self.window._notify(_("All games already have a cover"))
            return
        if not possible:
            self.window._notify(_("Covers of games not on Steam come from "
                                  "SteamGridDB. Enter an API key under "
                                  "Covers to search them."))
            return
        ids = {g["game"] for g in possible}
        self._failed.difference_update(ids)
        self._search = {"asked": ids, "found": 0, "missed": [],
                        "skipped": len(missing) - len(possible), "key_error": False}
        log.info("Searching covers of %s", ", ".join(sorted(ids)))
        self.window._notify(_("Searching covers for {n} games…").format(n=len(ids))
                            if len(ids) > 1 else _("Searching for a cover…"))
        for game in possible:
            self._download(game)
        self.refresh()                          # shows the spinners

    def _download(self, game):
        """Fetch a missing cover: Steam's own, else SteamGridDB's. Never
        from a page retired (retire())."""
        if self._retired("download a cover"):
            return
        game_id = game["game"]
        if game_id in self._downloading or game_id in self._failed:
            return
        self._downloading.add(game_id)
        appid = _steam_appid(game)
        key = cover_search.saved_key()

        def work():
            """(where from, path) of the cover, or None"""
            if appid:
                path = games.download_cover(appid, config.COVER_DIR)
                if path is not None:
                    return "steam", path, None
            if not key:
                return None
            url = steamgriddb.find_cover(game["name"], key, steam_appid=appid,
                                         game_id=game.get("steamgriddb"))
            if url is None:
                return None
            suffix = pathlib.PurePosixPath(url).suffix.lower() or ".img"
            # A file of its own for each download (never one of another)
            tmp = cover_search.download_path(suffix)
            return ("steamgriddb",
                    *cover_search.own_file(steamgriddb.download(url, tmp)))

        def done(result, error):
            source, path, made = result or (None, None, None)
            self._downloading.discard(game_id)
            try:
                self._downloaded(game, game_id, source, path, made, error)
            finally:
                # Only the file this download made, in any case (also on a
                # page replaced): one of another under its name is kept
                if source == "steamgriddb":
                    cover_search.remove_own(path, made)

        tasks.in_thread(work, done, steamgriddb.Error)

    def _downloaded(self, game, game_id, source, path, made, error):
        """What a cover download (_download()) found for game: (source,
        path, made) as its work gave them (made: what
        cover_search.own_file() saw of a SteamGridDB file, which is used
        only while it is still that file), or the error. Leaves the file
        to its caller."""
        if error is not None:
            log.warning("SteamGridDB cover for %s: %s", game["name"], error)
        shown = stale = changed = False
        if source == "steamgriddb":
            # Not from a page the window has replaced: its games are
            # old, saving them would undo what changed since. Not for
            # a game held from before the games were read again or
            # deleted (the same object only, set_cover()): nothing
            # changes then, and it isn't told as found
            if not self.replaced and not self._listed(game):
                stale = True
            elif not self.replaced and self._cover_file(game) is None:
                if cover_search.is_own(path, made):
                    shown = self.set_cover(game, str(path), quiet=True)
                else:
                    changed = True
                    log.warning("Downloaded file %s not used: it isn't the one "
                                "this download made", path.name)
        if self.replaced:
            return
        found = not stale and not changed and source is not None \
            and self._cover_file(game) is not None
        if found:
            log.info("Downloaded cover for %s from %s", game["name"], source)
        elif stale:
            log.info("Cover for %s not taken: the game changed meanwhile",
                     game["name"])
        elif changed:
            log.info("Cover for %s not taken: its downloaded file changed",
                     game["name"])
            self._failed.add(game_id)
        else:
            log.info("No cover online for %s", game["name"])
            self._failed.add(game_id)
        self._report_search(game_id, found, error)
        if not shown:                       # set_cover() showed it already
            self.refresh()

    def _report_search(self, game_id, found, error=None):
        search = self._search
        if search is None or game_id not in search["asked"]:
            return
        if found:
            search["found"] += 1
        else:
            search["missed"].append(game_id)
        if getattr(error, "kind", None) == "key":
            search["key_error"] = True
        if search["asked"] & self._downloading:
            return                              # still waiting for others
        self._search = None
        found_n, total = search["found"], len(search["asked"])
        missed = [g for g in self.games if g["game"] in search["missed"]]
        button = action = None
        if search["key_error"]:
            self.window._notify(cover_search.error_text(steamgriddb.Error("key", "")))
            return
        if found_n == total:
            parts = [_("Found all {n} covers").format(n=total) if total > 1
                     else _("Cover found")]
        else:
            parts = [_("No cover found") if total == 1 else
                     _("No covers found") if found_n == 0 else
                     _("Found {found} of {n} covers").format(found=found_n, n=total)]
        if search["skipped"]:
            parts.append(_("Cover search for non-Steam games needs a SteamGridDB API key."))
        if missed and cover_search.saved_key():
            # Names that didn't match exactly: let the user pick them
            parts.append(_("Choose the others on SteamGridDB?") if found_n
                         else _("Choose on SteamGridDB?"))
            button = _("Choose")
            action = lambda: self.choose_covers(missed)   # noqa: E731
        text = " ".join(p if p[-1] in ".?" else p + "." for p in parts)
        self.window._notify(text, button, action)

    def choose_covers(self, chosen):
        """Pick covers on SteamGridDB for these games, one after another.
        Never from a page retired (retire())."""
        if self._retired("choose covers"):
            return
        chosen = [g for g in chosen if self._listed(g)]
        if chosen:
            log.info("Choosing covers for %s", ", ".join(g["name"] for g in chosen))
            cover_search.CoverSearch(self, chosen[0], chosen[1:])

    # -- adding games --------------------------------------------------------
    def _ask_game(self):
        added = {g["game"] for g in self.games}
        installed = [(appid, name) for appid, name in games.installed_games()
                     if games.steam_id(appid) not in added]

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        if not self.window._narrow:
            box.set_size_request(420, -1)
        search = Gtk.SearchEntry(placeholder_text=_("Search games"))
        listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listbox.add_css_class("boxed-list")
        for appid, name in installed:
            # Names are plain text: "Command & Conquer" is no markup
            row = cap_row(Adw.ActionRow(title=name, subtitle=f"Steam · {appid}",
                                        activatable=True, use_markup=False))
            row.game = (games.steam_id(appid), name)
            listbox.append(row)
        if not installed:
            listbox.append(Adw.ActionRow(
                title=_("No installed Steam games found"),
                subtitle=_("Add other games by their program.")))

        def matches(row):
            text = search.get_text().strip().lower()
            return not hasattr(row, "game") or text in row.game[1].lower()
        listbox.set_filter_func(matches)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                    min_content_height=320)
        scroll.set_child(listbox)
        box.append(search)
        box.append(scroll)

        dialog = Adw.AlertDialog(heading=_("Add Game"))
        dialog.set_extra_child(box)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("other", _("Other Program…"))

        def on_row(lb, row):
            if hasattr(row, "game"):
                self._add(*row.game)
                dialog.close()

        while_open(dialog, search, "search-changed",
                   lambda e: listbox.invalidate_filter())
        while_open(dialog, listbox, "row-activated", on_row)
        dialog.connect("response", lambda d, r: r == "other" and self._ask_program())
        dialog.present(self.window)

    def _name_suggestions(self, dialog, name_row):
        """Names from SteamGridDB under the name field of dialog, while typing.

        Choosing one remembers the SteamGridDB game, so its cover is always
        found, also after renaming. Returns the box shown under the field;
        its `chosen` is the chosen game's id or None.
        """
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                      visible=False)
        box.chosen = None
        box.closed = False
        label = Gtk.Label(label=_("Suggestions from SteamGridDB"), xalign=0)
        label.add_css_class("dim-label")
        label.add_css_class("caption")
        listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listbox.add_css_class("boxed-list")
        box.append(label)
        box.append(listbox)
        linked = Gtk.Image.new_from_icon_name("emblem-ok-symbolic")
        linked.set_tooltip_text(_("Linked with SteamGridDB: its cover is found "
                                  "automatically"))
        linked.set_visible(False)
        name_row.add_suffix(linked)
        state = {"timer": 0, "search": 0, "setting": False}
        key = cover_search.saved_key()
        if not key:
            return box

        def choose(row):
            state["setting"] = True
            name_row.set_text(row.found["name"])
            state["setting"] = False
            box.chosen = row.found["id"]
            linked.set_visible(True)
            box.set_visible(False)

        def search():
            state["timer"] = 0
            if box.closed:                      # nobody sees the answer
                return False
            term = name_row.get_text().strip()
            state["search"] += 1
            search_id = state["search"]
            if len(term) < 2:
                box.set_visible(False)
                return False

            def done(found, error):
                if box.closed or search_id != state["search"]:
                    return
                if error is not None:
                    log.info("SteamGridDB suggestions: %s", error)
                    return
                listbox.remove_all()
                for g in found[:5]:
                    row = cap_row(Adw.ActionRow(
                        title=g["name"], activatable=True,
                        subtitle=str(g["year"]) if g["year"] else ""))
                    row.set_use_markup(False)
                    row.found = g
                    listbox.append(row)
                box.set_visible(bool(found))

            cover_search.in_thread(lambda: steamgriddb.search(term, key), done)
            return False

        def changed(_row):
            if state["setting"]:
                return
            box.chosen = None                   # typed by hand again
            linked.set_visible(False)
            if state["timer"]:
                GLib.source_remove(state["timer"])
            state["timer"] = GLib.timeout_add(500, search)

        while_open(dialog, name_row, "changed", changed)
        while_open(dialog, listbox, "row-activated", lambda lb, row: choose(row))
        return box

    def _ask_program(self, game=None):
        """Add a game not started by Steam, recognised by its program; or
        choose another program for game."""
        dialog = Adw.AlertDialog(
            heading=_("Change Program"),
            body=_("“{name}” counts as running while this program runs, and "
                   "its preset is applied when the program starts. That can "
                   "also be the launcher of the game.").format(
                       name=short(game["name"]))) if game else Adw.AlertDialog(
            heading=_("Add Other Program"),
            body=_("For games not started by Steam. Understeer recognises them "
                   "by their program file. For Windows games (Wine, Proton, "
                   "Lutris, Heroic) that is the game's .exe, not the launcher."))
        fields = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        fields.add_css_class("boxed-list")
        name = Adw.EntryRow(title=_("Name"))
        program = Adw.EntryRow(title=_("Program"))
        pick = Gtk.Button(icon_name="document-open-symbolic", valign=Gtk.Align.CENTER)
        pick.add_css_class("flat")
        pick.set_tooltip_text(_("Choose Program File…"))
        program.add_suffix(pick)
        if game is None:
            fields.append(name)
            suggestions = self._name_suggestions(dialog, name)
        else:
            program.set_text(game["game"].partition(":")[2])
        fields.append(program)

        hint = Gtk.Label(label=_("Is the game running? Then pick it here:")
                         if game is None else
                         _("Is the program running? Then pick it here:"),
                         xalign=0, wrap=True)
        hint.add_css_class("dim-label")
        hint.set_margin_top(10)
        search = Gtk.SearchEntry(placeholder_text=_("Search programs"),
                                 hexpand=True)
        reload_btn = Gtk.Button(icon_name="view-refresh-symbolic")
        reload_btn.set_tooltip_text(_("Update List"))
        search_box = Gtk.Box(spacing=6)
        search_box.append(search)
        search_box.append(reload_btn)
        listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listbox.add_css_class("boxed-list")
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                    min_content_height=200)
        scroll.set_child(listbox)

        def fill_list():
            listbox.remove_all()
            for prog, cmdline in games.running_programs():
                row = Adw.ActionRow(title=prog, subtitle=cmdline, activatable=True,
                                    title_lines=1, subtitle_lines=1)
                row.set_use_markup(False)
                row.set_tooltip_text(cmdline)
                row.program = prog
                listbox.append(row)

        def matches(row):
            text = search.get_text().strip().lower()
            return text in row.program.lower() or text in row.get_subtitle().lower()

        listbox.set_filter_func(matches)
        while_open(dialog, search, "search-changed",
                   lambda e: listbox.invalidate_filter())
        while_open(dialog, reload_btn, "clicked", lambda b: fill_list())
        fill_list()

        def use(file_name):
            program.set_text(file_name)
            if not name.get_text().strip():
                name.set_text(pathlib.Path(file_name).stem
                              if file_name.lower().endswith(".exe") else file_name)

        while_open(dialog, listbox, "row-activated",
                   lambda lb, row: use(row.program))

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        if not self.window._narrow:
            box.set_size_request(420, -1)
        for w in ((fields, suggestions, hint, search_box, scroll) if game is None
                  else (fields, hint, search_box, scroll)):
            box.append(w)
        dialog.set_extra_child(box)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("add", _("Add") if game is None else _("Change"))
        dialog.set_default_response("add")
        dialog.set_response_appearance("add", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_response_enabled("add", False)
        while_open(dialog, program, "changed",
                   lambda e: dialog.set_response_enabled(
                       "add", bool(games.program_key(e.get_text()))))

        def choose_file(_button):
            def done(d, result):
                try:
                    file = d.open_finish(result)
                except GLib.Error:
                    return
                if file is not None and file.get_basename():
                    use(file.get_basename())
            # The dialog is no window of its own; the file chooser belongs
            # to the main window.
            Gtk.FileDialog(title=_("Program File")).open(self.window, None, done)

        while_open(dialog, pick, "clicked", choose_file)

        def on_response(d, response):
            key = games.program_key(program.get_text())
            if game is not None:
                if response == "add" and key:
                    self._change_program(game, f"process:{key}")
                return
            suggestions.closed = True
            if response == "add" and key:
                self._add(f"process:{key}", name.get_text().strip() or key,
                          suggestions.chosen)

        dialog.connect("response", on_response)
        dialog.present(self.window)
