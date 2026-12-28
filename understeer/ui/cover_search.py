"""Choosing a game's cover from SteamGridDB: game first, then the picture."""
import logging
import os
import pathlib
import secrets
import stat
import threading

from gi.repository import Adw, Gdk, GLib, Gtk

from .. import config, safe_files, steamgriddb
from ..i18n import _
from . import tasks
from .handlers import weakly, while_open
from .layout import margins, tile_grid
from .live import CoverView
from .names import cap_row, short

log = logging.getLogger("understeer.steamgriddb")

KEY_SETTING = "steamgriddb_key"
MAX_COVERS = 36         # more is hard to choose from
THUMB_THREADS = 4


def saved_key():
    """The user's SteamGridDB API key, "" if none is saved."""
    return config.get_text(KEY_SETTING) or ""


def in_thread(work, done):
    """Run a SteamGridDB request in a thread, see tasks.in_thread()."""
    tasks.in_thread(work, done, steamgriddb.Error)


def error_text(error):
    kind = getattr(error, "kind", "network")   # an unexpected error: like network
    if kind == "key":
        return _("SteamGridDB did not accept the API key.")
    if kind == "save":
        return _("Could not save the picture")
    return _("SteamGridDB could not be reached. Check your internet connection.")


def check_key(key, done):
    """Try key with a small search; done(error or None) on the main loop."""
    in_thread(lambda: steamgriddb.search("Portal", key),
              lambda _result, error: done(error))


def open_key_page(parent):
    Gtk.UriLauncher.new(steamgriddb.KEY_URL).launch(parent, None, None)


DOWNLOAD_TRIES = 10     # names tried for the file of one download


def _free(path):
    """Whether nothing is at path, not even a symlink (an error looking
    counts as taken)."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def download_path(suffix):
    """A path of its own in COVER_DIR for the file of one SteamGridDB
    download (suffix kept): 128 random bits in its name, nothing there
    yet under it. Names taken are never used; raises steamgriddb.Error
    ("save") if no free one is found. Checked only: a file put there
    right after isn't noticed."""
    for _attempt in range(DOWNLOAD_TRIES):
        path = config.COVER_DIR / f"steamgriddb-{secrets.token_hex(16)}{suffix}"
        if _free(path):
            return path
        log.warning("Name for a downloaded picture taken: %s", path.name)
    raise steamgriddb.Error("save", "no free name for a downloaded picture")


def own_file(path):
    """(path, what identifies it) of the file a download just made, in
    the thread that made it: safe_files.target_identity() (device, inode,
    size, mtime_ns, ctime_ns) of the regular file there now, not through
    a symlink; None if none is seen. is_own() tells whether it is still
    that file, remove_own() takes away only that one. Seen after the
    download, it doesn't prove where the file came from."""
    path = pathlib.Path(path)
    try:
        st = os.lstat(path)
    except OSError:
        return path, None
    return path, safe_files.target_identity(st) if stat.S_ISREG(st.st_mode) else None


def is_own(path, made):
    """Whether path is still the regular file own_file() saw (made), all
    of its identity alike, not through a symlink; False if made is None
    or it can't be told. Looks only, never raises."""
    if made is None:
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and safe_files.target_identity(st) == made


def remove_own(path, made):
    """Take away the file a download made (made: what own_file() saw of
    it), only if it is still that very file; any other file there under
    its name (e.g. one of another download) is kept, and why is logged,
    by its name only. Not safe from a race: a file put there right
    between the check and the removal isn't noticed."""
    path = pathlib.Path(path)
    if made is None:
        log.warning("Downloaded file %s kept: it wasn't seen as made", path.name)
        return
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as e:
        log.warning("Downloaded file %s kept: %s", path.name, e.strerror)
        return
    if not stat.S_ISREG(st.st_mode) or safe_files.target_identity(st) != made:
        log.warning("Downloaded file %s kept: it isn't the one this download "
                    "made", path.name)
        return
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("Downloaded file %s kept: %s", path.name, e.strerror)


# What KeyRow._save() did with what was typed
NOTHING = "nothing"     # nothing typed to save, or that very key is saved already
SAVED = "saved"
FAILED = "failed"       # not written (told by config), or refused before as typed
CONFLICT = "conflict"   # the saved key changed elsewhere: kept, shown again


class KeyRow:
    """Entry row for the SteamGridDB API key, without an apply button.

    What the user types counts at once: it is saved shortly after typing
    stops, on Enter, and when flush() is called (e.g. as its dialog
    closes). Then SteamGridDB is asked whether it takes the key; a refused
    key stays saved, but the row turns red and notify() says why.

    Only what the user typed is ever saved (_save()): a row showing the
    key as it was read (show_saved(), also typed back to it) saves
    nothing, even if the saved key changed since. Typed while the saved
    key changed elsewhere, nothing is saved over it: it is shown again
    and told (a conflict). A key that couldn't be saved isn't tried again
    by itself, only once typed again. A row that is replaced (settle())
    or whose owner no longer counts (live) saves nothing more, asks
    SteamGridDB nothing and tells nothing. No key is logged.
    """
    DELAY_MS = 800

    def __init__(self, notify, accepted=None, live=None):
        """notify(text) shows a message; accepted() runs after SteamGridDB
        took a newly saved key; live(), if given, whether the row still
        counts (e.g. not once the Games page of its dialog was replaced)."""
        self.notify = notify
        self.accepted = accepted
        self.live = live
        self.row = Adw.PasswordEntryRow(title=_("SteamGridDB API Key"))
        self._timer = 0
        self._check_id = 0          # ignores answers about an older key
        self._loading = False
        self._shown = ""            # the saved key as shown, what typing starts from
        self._edited = False        # the user typed something else than _shown
        self._unsaved = None        # a key that couldn't be saved, as typed
        self._retired = False       # replaced (settle()): nothing more of it
        self.show_saved()
        self.row.connect("changed", weakly(self, KeyRow._changed))
        self.row.connect("entry-activated", weakly(self, lambda self, r: self.flush()))

    def show_saved(self):
        """Show the saved key, read now, as what typing starts from: what
        was typed is dropped (its timer stopped, a refusal of it
        forgotten). Shown so, not typed: nothing is saved for it."""
        self._stop_timer()
        self._loading = True
        self._shown = saved_key()
        self.row.set_text(self._shown)
        self._loading = False
        self._edited = False
        self._unsaved = None
        self.row.remove_css_class("error")

    def saved_elsewhere(self):
        """The saved key changed elsewhere (e.g. the cover search saved
        one): shown, unless something typed here waits or wasn't saved;
        that stays, and saving it finds the change (a conflict)."""
        if not self._edited:
            self.show_saved()

    def _dead(self, what):
        """Whether the row no longer counts (settle(), or live() false):
        then what was asked isn't done, only logged."""
        dead = self._retired or (self.live is not None and not self.live())
        if dead:
            log.info("Not done from a SteamGridDB API key row replaced: %s", what)
        return dead

    def _stop_timer(self):
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0

    def _changed(self, _row):
        if self._loading or self._retired:
            return
        self._unsaved = None
        self.row.remove_css_class("error")
        self._stop_timer()
        # Typed back to what is shown: nothing to save (whatever is saved now)
        self._edited = self.row.get_text().strip() != self._shown
        if self._edited:
            self._timer = GLib.timeout_add(self.DELAY_MS, self._timeout)

    def _timeout(self):
        self._timer = 0
        self.flush()
        return False

    def _save(self, automatic, tell):
        """Save what the user typed, if anything (_edited); one of
        NOTHING, SAVED, FAILED, CONFLICT. Checked in this order: app.json
        that can't be used (config.settings_writable(), told by config as
        any refusal of such a write) is FAILED, never taken for a saved
        empty key; the very key saved already is NOTHING; a saved key
        other than the one shown when typing began is CONFLICT: nothing
        written, the saved key shown again (show_saved()), told if tell.
        Not written: FAILED, the row marked. A key refused before as typed
        is FAILED without trying again. No compare-and-swap: a change of
        app.json right between the check and the write isn't seen."""
        if not self._edited:
            return NOTHING
        key = self.row.get_text().strip()
        if key == self._unsaved:
            return FAILED           # refused as typed: not tried again by itself
        self._check_id += 1         # an answer about a key before is ignored
        if not config.settings_writable(automatic):
            return self._not_saved(key)
        saved = saved_key()
        if saved == key:
            self._saved(key)
            return NOTHING
        if saved != self._shown:
            log.warning("SteamGridDB API key not saved: %s changed meanwhile",
                        config.APP_SETTINGS_FILE.name)
            self.show_saved()
            if tell:
                self.notify(_("Not saved: {file} changed meanwhile and was read "
                              "again. Please make the change again.").format(
                                  file=config.APP_SETTINGS_FILE.name))
            return CONFLICT
        if not config.set_setting(KEY_SETTING, key or None, automatic=automatic):
            return self._not_saved(key)
        self._saved(key)
        return SAVED

    def _saved(self, key):
        self._shown, self._edited, self._unsaved = key, False, None
        self.row.remove_css_class("error")

    def _not_saved(self, key):
        self.row.add_css_class("error")
        self._unsaved = key
        return FAILED

    def flush(self):
        """Save what was typed now (_save()), then ask SteamGridDB whether
        it takes it. Not saved (FAILED, CONFLICT) or nothing typed:
        nothing is checked or said to be saved; typing again tries again."""
        self._stop_timer()
        if self._dead("save the key"):
            return
        if self._save(automatic=False, tell=True) != SAVED:
            return
        key = self._shown
        if not key:
            log.info("SteamGridDB API key removed")
            self.notify(_("SteamGridDB API key removed"))
            return
        log.info("SteamGridDB API key saved")
        check_id = self._check_id

        def done(error):
            if check_id != self._check_id:
                return                  # changed again in the meantime
            if self._dead("tell what SteamGridDB answered about the key"):
                return
            if error is None:
                self.notify(_("SteamGridDB API key saved"))
                if self.accepted:
                    self.accepted()
                return
            log.warning("SteamGridDB API key check failed: %s", error)
            if getattr(error, "kind", None) == "key":
                self.row.add_css_class("error")
            self.notify(error_text(error))
        check_key(key, done)

    def settle(self):
        """For a row that is replaced (its page made again): what was
        typed and still waits for its timer is saved now (_save(), with a
        refusal told by config and a conflict told as by flush()), but
        SteamGridDB isn't asked, accepted() isn't called and a saved key
        isn't told. Then the row no longer counts: nothing more of it
        (_dead()), also no answer about a key asked before. Nothing saved
        if no timer waits (e.g. it was stopped by save_for_import())."""
        if self._retired:
            return
        if self._timer:
            self._stop_timer()
            if self._save(automatic=False, tell=True) == SAVED:
                log.info("SteamGridDB API key %s as its row was replaced",
                         "saved" if self._shown else "removed")
        self._retired = True

    def save_for_import(self):
        """Before an import that must not begin without it: save what was
        typed and not saved yet, once (_save()), whether nothing typed is
        left unsaved. True if nothing was typed (the row is left as it
        is, also if the saved key changed since) or it is saved now. False,
        and the import isn't begun: a key that couldn't be saved before
        and is still as typed (not tried again), app.json that can't be
        used, writing failed, or a conflict (the saved key changed since,
        shown again). Unlike flush(), SteamGridDB isn't asked, accepted()
        isn't called and nothing is told: a refusal is only logged (as an
        automatic write: the import tells it)."""
        self._stop_timer()
        if self._dead("save the key before an import"):
            return True
        result = self._save(automatic=True, tell=False)
        if result == SAVED:
            log.info("SteamGridDB API key %s before an import",
                     "saved" if self._shown else "removed")
        return result in (NOTHING, SAVED)


class CoverSearch:
    """Dialog to search a game on SteamGridDB and pick one of its covers.

    With more games (`more`), it goes through them one after another; each
    can be skipped.
    """

    def __init__(self, games_page, game, more=()):
        self.page = games_page
        self.queue = [game, *more]
        self.index = 0
        self.game = game
        self._search_id = 0         # ignores answers of older searches
        self._searched = None       # the name asked for last
        self._closed = False
        self.key_row = None
        self.dialog = Adw.Dialog(title=_("Cover from SteamGridDB"))
        self.dialog.connect("closed", self._on_close)
        self.nav = Adw.NavigationView()
        self.dialog.set_child(self.nav)
        # replace, not add: added pages stay in the view for good, and the
        # next page with the same tag (e.g. after a refused key) clashes.
        if saved_key():
            self.nav.replace([self._search_page()])
        else:
            self.nav.replace([self._key_page()])
        games_page.window.fit_dialog(self.dialog)
        self.dialog.present(games_page.window)

    def _on_close(self, _dialog):
        self._closed = True
        if self.key_row is not None:
            self.key_row.flush()        # a key entered just before closing

    def _progress(self):
        """Subtitle: the game, and where we are when going through several."""
        if len(self.queue) < 2:
            return self.game["name"]
        return _("{game} · {i} of {n}").format(game=short(self.game["name"]),
                                               i=self.index + 1, n=len(self.queue))

    def _page(self, title, content, tag=None, subtitle=None):
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        if subtitle:
            header.set_title_widget(Adw.WindowTitle(title=title, subtitle=subtitle))
        if len(self.queue) > 1:
            skip = Gtk.Button(label=_("Skip"))
            skip.set_tooltip_text(_("Leave this game without a cover"))
            while_open(self.dialog, skip, "clicked", lambda b: self._next())
            header.pack_end(skip)
        view.add_top_bar(header)
        view.set_content(content)
        return Adw.NavigationPage(title=title, child=view, tag=tag or title)

    def _next(self):
        """Go on with the next game, or close after the last."""
        self.index += 1
        if self.index >= len(self.queue):
            self.dialog.close()
            return
        self.game = self.queue[self.index]
        # Back from the covers first: Libadwaita (1.9 at least) never frees
        # a page replaced while it lies on another one
        self.nav.pop()
        self.nav.replace([self._search_page()])

    # -- API key -------------------------------------------------------------
    def _key_page(self):
        status = Adw.StatusPage(
            icon_name="dialog-password-symbolic", title=_("API Key Needed"),
            description=_("SteamGridDB answers only with a personal API key. "
                          "It is free: sign in on SteamGridDB, open your "
                          "preferences and copy the key from the API "
                          "section."))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        get = Gtk.Button(label=_("Get API Key"), halign=Gtk.Align.CENTER)
        get.add_css_class("pill")
        while_open(self.dialog, get, "clicked",
                   lambda b: open_key_page(self.page.window))
        problem = Gtk.Label(wrap=True, visible=False)
        problem.add_css_class("error")

        def notify(text):
            if self._closed:
                self.page.window._notify(text)
            else:
                problem.set_label(text)
                problem.set_visible(True)

        def accepted():
            self.page.key_changed()
            if not self._closed:
                self.key_row = None
                self.nav.replace([self._search_page()])

        # Not once its Games page was replaced: nothing saved, checked or
        # told from the row of a dialog left open
        self.key_row = KeyRow(notify, accepted, live=lambda: not self.page.retired)
        while_open(self.dialog, self.key_row.row, "changed",
                   lambda r: problem.set_visible(False))
        group = Adw.PreferencesGroup()
        group.add(self.key_row.row)
        box.append(get)
        box.append(group)
        box.append(problem)
        clamp = Adw.Clamp(maximum_size=420, child=box)
        status.set_child(clamp)
        return self._page("SteamGridDB", status, "key")

    # -- games ---------------------------------------------------------------
    def _search_page(self):
        box = margins(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12), 12)
        entry = Gtk.SearchEntry(placeholder_text=_("Game name"), search_delay=500)
        entry.set_text(self.game["name"])
        self.results = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE,
                                   valign=Gtk.Align.START)
        self.results.add_css_class("boxed-list")
        while_open(self.dialog, self.results, "row-activated",
                   lambda lb, row: self.nav.push(self._covers_page(row.found)))
        self.search_stack = Gtk.Stack(vexpand=True)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroll.set_child(self.results)
        self.search_stack.add_named(scroll, "results")
        self.search_stack.add_named(Gtk.Spinner(spinning=True, halign=Gtk.Align.CENTER,
                                                valign=Gtk.Align.CENTER,
                                                width_request=32,
                                                height_request=32), "busy")
        self.search_status = Adw.StatusPage(icon_name="system-search-symbolic")
        self.search_status.add_css_class("compact")
        self.search_stack.add_named(self.search_status, "status")
        box.append(entry)
        box.append(self.search_stack)
        # It comes half a second after the last change, also after the name
        # set above or Enter: not to ask for the same name twice
        while_open(self.dialog, entry, "search-changed",
                   lambda e: e.get_text() != self._searched
                   and self._search(e.get_text()))
        while_open(self.dialog, entry, "activate",
                   lambda e: self._search(e.get_text()))
        GLib.idle_add(lambda: self._search(entry.get_text()) and False)
        return self._page(_("Choose the Game"), box, f"search-{self.index}",
                          self._progress())

    def _show_status(self, stack, status, title, description=""):
        status.set_title(title)
        status.set_description(description)
        stack.set_visible_child_name("status")

    def _search(self, term):
        self._searched = term
        self._search_id += 1
        search_id = self._search_id
        if not term.strip():
            self._show_status(self.search_stack, self.search_status,
                              _("Enter the name of the game"))
            return
        self.search_stack.set_visible_child_name("busy")
        key = saved_key()

        def done(found, error):
            if self._closed or search_id != self._search_id:
                return
            if error is not None:
                log.warning("SteamGridDB search failed: %s", error)
                self._show_status(self.search_stack, self.search_status,
                                  _("Search failed"), error_text(error))
                if getattr(error, "kind", None) == "key":
                    self.nav.replace([self._key_page()])
                return
            self.results.remove_all()
            for g in found:
                row = cap_row(Adw.ActionRow(
                    title=g["name"], activatable=True,
                    subtitle=str(g["year"]) if g["year"] else ""))
                row.set_use_markup(False)
                row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
                row.found = g
                self.results.append(row)
            if found:
                self.search_stack.set_visible_child_name("results")
            else:
                self._show_status(self.search_stack, self.search_status,
                                  _("No games found"),
                                  _("Try a shorter or different name."))

        in_thread(lambda: steamgriddb.search(term, key), done)

    # -- covers --------------------------------------------------------------
    def _covers_page(self, found):
        stack = Gtk.Stack()
        stack.add_named(Gtk.Spinner(spinning=True, halign=Gtk.Align.CENTER,
                                    valign=Gtk.Align.CENTER, width_request=32,
                                    height_request=32), "busy")
        status = Adw.StatusPage(icon_name="image-missing-symbolic")
        stack.add_named(status, "status")
        flow = margins(tile_grid(2, 4), 12)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroll.set_child(flow)
        stack.add_named(scroll, "covers")
        stack.set_visible_child_name("busy")
        title = found["name"] + (f" ({found['year']})" if found["year"] else "")
        page = self._page(title, stack, f"covers-{found['id']}", self._progress())
        key = saved_key()

        def done(covers, error):
            if self._closed:
                return
            if error is not None:
                log.warning("Loading SteamGridDB covers failed: %s", error)
                self._show_status(stack, status, _("Covers could not be loaded"),
                                  error_text(error))
                return
            if not covers:
                self._show_status(stack, status, _("No covers"),
                                  _("SteamGridDB has no portrait covers for "
                                    "this game yet."))
                return
            limit = threading.Semaphore(THUMB_THREADS)
            for cover in covers[:MAX_COVERS]:
                flow.append(self._cover_button(cover, stack, limit, found))
            stack.set_visible_child_name("covers")

        in_thread(lambda: steamgriddb.covers(found["id"], key), done)
        return page

    def _cover_button(self, cover, stack, limit, found):
        picture = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True)
        view = CoverView(picture, natural_width=150)
        view.add_css_class("game-cover")
        button = Gtk.Button(child=view)
        button.add_css_class("flat")
        if cover["author"]:
            button.set_tooltip_text(_("By {author}").format(author=cover["author"]))
        # The stack holds the button: it goes before the dialog is closed,
        # on to the next game
        while_open(self.dialog, button, "clicked", weakly(
            stack, lambda stack, b: self._choose(cover, stack, found)))

        def load():
            with limit:
                return steamgriddb.fetch(cover["thumb"])

        def shown(data, error):
            if self._closed or error is not None:
                return
            try:
                picture.set_paintable(Gdk.Texture.new_from_bytes(GLib.Bytes.new(data)))
            except GLib.Error:
                button.set_visible(False)       # not a picture GTK can show

        in_thread(load, shown)
        return button

    def _choose(self, cover, stack, found):
        if self.page.retired:   # no download for a Games page replaced
            log.info("Cover not downloaded: the Games page of the cover "
                     "search was replaced")
            self.dialog.close()
            return
        stack.set_visible_child_name("busy")
        suffix = pathlib.PurePosixPath(cover["url"]).suffix.lower() or ".img"
        game = self.game

        def done(result, error):
            if error is not None:
                if self._closed:
                    return
                log.warning("Downloading %s failed: %s", cover["url"], error)
                stack.set_visible_child_name("covers")
                self.page.window._notify(error_text(error))
                return
            # With its id it finds it again by itself; kept only if saved.
            # The file this download made goes in any case, also when the
            # dialog was closed meanwhile (never another one: remove_own())
            path, made = result
            try:
                if self._closed:
                    return
                if not is_own(path, made):
                    log.warning("Downloaded file %s not used: it isn't the one "
                                "this download made", path.name)
                    stack.set_visible_child_name("covers")
                    self.page.window._notify(_("Could not save the picture"))
                    return
                ok = self.page.set_cover(game, str(path), steamgriddb=found["id"])
                if ok:
                    log.info("SteamGridDB cover %s chosen for %s", cover["url"],
                             game["name"])
                    self.page.window._notify(_("Cover from SteamGridDB set"))
                    self._next()
                else:
                    stack.set_visible_child_name("covers")
            finally:
                remove_own(path, made)

        in_thread(lambda: own_file(steamgriddb.download(cover["url"],
                                                        download_path(suffix))), done)
